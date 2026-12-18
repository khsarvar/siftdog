import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .answer import AnswerGenerator
from .audit import AuditLog
from .config import Settings, get_settings
from .fetch import Fetcher, public_only_transport
from .mcp_server import build_mcp, transport_security
from .models import (
    ApiRequest,
    CrawlRequest,
    CrawlResponse,
    ExtractRequest,
    ExtractResponse,
    MapRequest,
    MapResponse,
    SearchRequest,
    SearchResponse,
)
from .operations import OperationError, run_crawl, run_extract, run_map, run_search
from .policy import Policy, PolicySet
from .providers import build_provider
from .search import SearchService
from .search_check import check_search

log = logging.getLogger(__name__)
bearer = HTTPBearer(auto_error=False)
UNAUTHORIZED = "Unauthorized: missing or invalid API key"
# A locked server (KEY_STORE set, no key made yet) says how to get one.
NO_KEYS_YET = (
    "Unauthorized: this server has no API keys yet. Its operator makes one for each agent "
    "with `siftdog keys create <agent-name>`; send it as 'Authorization: Bearer <key>'"
)


def unauthorized(policies: PolicySet) -> str:
    return UNAUTHORIZED if policies.has_keys else NO_KEYS_YET


@asynccontextmanager
async def service_context(settings: Settings) -> AsyncIterator[SearchService]:
    """The production SearchService, with its HTTP clients open for the context's lifetime.
    Used by the API server's lifespan and by `siftdog mcp` (stdio)."""
    # User-supplied URLs get their own client whose transport refuses non-public
    # addresses at connect time; SearXNG is often on a private network, so it can't share.
    fetch_transport = None if settings.allow_private_networks else public_only_transport()
    # Search APIs and SearXNG share one client: they're operator-configured endpoints, not
    # caller-supplied URLs, so they don't go through the public-only fetch transport.
    async with (
        httpx.AsyncClient() as client,
        httpx.AsyncClient(transport=fetch_transport) as fetch_client,
    ):
        yield SearchService(
            provider=build_provider(
                settings.search_providers, settings.provider_keys(), client, settings.searxng_url
            ),
            fetcher=Fetcher(fetch_client, settings),
            answerer=AnswerGenerator(settings) if settings.answer_enabled else None,
            audit=AuditLog.from_settings(settings),
        )


POLICY_STATE = "siftdog_policy"


class RequireApiKey:
    """ASGI wrapper enforcing API keys on the MCP endpoint, like `authorize` does for REST.
    Accepts `Authorization: Bearer <key>` or, for clients that can't set headers, `?api_key=`.
    Puts the caller's Policy in the request state, where the MCP tools read it."""

    def __init__(self, app: ASGIApp, policies: PolicySet, get_audit: Callable[[], AuditLog | None]):
        self.app = app
        self.policies = policies
        self.get_audit = get_audit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            policy = self.policies.resolve(self._key(scope))
            if policy is None:
                error = unauthorized(self.policies)
                if audit := self.get_audit():
                    audit.refusal("mcp", 401, error)
                response = JSONResponse({"detail": {"error": error}}, status_code=401)
                await response(scope, receive, send)
                return
            scope.setdefault("state", {})[POLICY_STATE] = policy
        await self.app(scope, receive, send)

    @staticmethod
    def _key(scope: Scope) -> str | None:
        auth = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
        if auth[:7].lower() == "bearer ":
            return auth[7:].strip()
        return parse_qs(scope.get("query_string", b"").decode()).get("api_key", [None])[0]


def create_app(
    settings: Settings | None = None,
    service: SearchService | None = None,
    policies: PolicySet | None = None,
) -> FastAPI:
    """Build the app. Tests inject `service` (with fake provider/fetcher) to stay offline;
    `siftdog` passes the `policies` it already loaded to check the listen address."""
    settings = settings or get_settings()
    # Loaded here so an invalid POLICY_FILE stops the server before it serves anything.
    if policies is None:
        policies = PolicySet.from_settings(settings)

    mcp = build_mcp(lambda: app.state.service, settings, policies)
    mcp_http = mcp.streamable_http_app(transport_security=transport_security(settings))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Mounted, the MCP app's own lifespan never runs, so its session manager starts here.
        async with mcp.session_manager.run():
            if service is not None:
                app.state.service = service
                yield
            else:
                async with service_context(settings) as app.state.service:
                    # In the background: SearXNG may still be starting, and serving mustn't wait.
                    check = asyncio.create_task(check_search(app.state.service.provider))
                    try:
                        yield
                    finally:
                        check.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await check

    app = FastAPI(title="siftdog", version=__version__, lifespan=lifespan)

    def current_audit() -> AuditLog | None:
        service = getattr(app.state, "service", None)
        return service.audit if service is not None else None

    app.router.routes.append(Route("/mcp", RequireApiKey(mcp_http, policies, current_audit)))

    def svc(request: Request) -> SearchService:
        return request.app.state.service

    def authorize(
        body: ApiRequest, creds: HTTPAuthorizationCredentials | None, event: str
    ) -> Policy:
        policy = policies.resolve(creds.credentials if creds else body.api_key)
        if policy is None:
            error = unauthorized(policies)
            if audit := current_audit():
                audit.refusal(event, 401, error)
            raise HTTPException(401, detail={"error": error})
        return policy

    def failed(e: OperationError) -> HTTPException:
        return HTTPException(e.status, detail={"error": e.message}, headers=e.headers)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post("/search", response_model=SearchResponse, response_model_exclude_none=False)
    async def search(
        req: SearchRequest,
        creds: HTTPAuthorizationCredentials | None = Depends(bearer),
        service: SearchService = Depends(svc),
    ) -> SearchResponse:
        policy = authorize(req, creds, "search")
        try:
            return await run_search(service, req, policy)
        except OperationError as e:
            raise failed(e) from e

    @app.post("/extract", response_model=ExtractResponse)
    async def extract_urls(
        req: ExtractRequest,
        creds: HTTPAuthorizationCredentials | None = Depends(bearer),
        service: SearchService = Depends(svc),
    ) -> ExtractResponse:
        policy = authorize(req, creds, "extract")
        try:
            return await run_extract(service, req, policy)
        except OperationError as e:
            raise failed(e) from e

    @app.post("/crawl", response_model=CrawlResponse)
    async def crawl(
        req: CrawlRequest,
        creds: HTTPAuthorizationCredentials | None = Depends(bearer),
        service: SearchService = Depends(svc),
    ) -> CrawlResponse:
        policy = authorize(req, creds, "crawl")
        try:
            return await run_crawl(service, settings, req, policy)
        except OperationError as e:
            raise failed(e) from e

    @app.post("/map", response_model=MapResponse)
    async def map_site(
        req: MapRequest,
        creds: HTTPAuthorizationCredentials | None = Depends(bearer),
        service: SearchService = Depends(svc),
    ) -> MapResponse:
        policy = authorize(req, creds, "map")
        try:
            return await run_map(service, settings, req, policy)
        except OperationError as e:
            raise failed(e) from e

    return app
