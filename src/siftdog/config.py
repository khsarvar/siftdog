from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration, read from environment variables (or a .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Comma-separated list of accepted API keys. Empty = auth disabled (local dev only).
    api_keys: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # TOML file of per-key policies (domains, endpoints, rate limits); see policy.py.
    policy_file: str = ""
    # Audit log of every operation (JSON lines): a file path, "-" (stdout), "stderr", or off.
    audit_log: str = ""
    audit_log_queries: bool = True  # false = leave search query text out of audit records

    # Search backends in fallback order: searxng (no key), brave, exa, parallel, tavily.
    # Keyed backends use the operator's own API key below.
    search_providers: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["searxng"])
    searxng_url: str = "http://localhost:8080"
    brave_api_key: str = ""
    exa_api_key: str = ""
    parallel_api_key: str = ""
    tavily_api_key: str = ""

    # Answer generation (include_answer). Credentials come from the standard
    # ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / `ant auth login` resolution.
    answer_enabled: bool = True
    answer_model: str = "claude-opus-5"
    answer_effort: str = "low"

    fetch_timeout: float = 15.0
    fetch_max_bytes: int = 5_000_000
    fetch_concurrency: int = 10
    user_agent: str = "siftdog/0.3"
    # Allow fetching private/loopback addresses. Keep off for any public deployment (SSRF).
    allow_private_networks: bool = False

    crawl_max_limit: int = 200

    # Remove hidden elements and invisible characters from page text and search snippets
    # before they reach the caller (prompt-injection defence); see sanitize.py.
    sanitize_content: bool = True

    # Extra Host headers the MCP endpoint (/mcp) accepts besides localhost, e.g.
    # "search.example.com,search.example.com:*". Others get 421 (DNS-rebinding protection).
    mcp_allowed_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator("api_keys", "mcp_allowed_hosts", "search_providers", mode="before")
    @classmethod
    def _split_keys(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    @field_validator("search_providers", mode="after")
    @classmethod
    def _lower(cls, value: list[str]) -> list[str]:
        return [v.lower() for v in value]

    def provider_keys(self) -> dict[str, str]:
        return {
            "brave": self.brave_api_key,
            "exa": self.exa_api_key,
            "parallel": self.parallel_api_key,
            "tavily": self.tavily_api_key,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
