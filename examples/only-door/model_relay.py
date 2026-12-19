"""The sandbox's way to the model, and nothing else: passes POST /v1/messages on to the Claude API
with the API key, which therefore never enters the sandbox.

The Messages API can open addresses itself: web search, web fetch and code execution run on
Anthropic's servers, `mcp_servers` connects to any URL, and images and documents can be given as
links. Each would be a way around Siftdog, so a request may hold only what claude_agent.py sends."""

import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.environ.get("MODEL_UPSTREAM") or "https://api.anthropic.com"
FIELDS = {"model", "max_tokens", "messages", "tools", "output_config", "fallbacks"}
# Tools that the agent runs itself. The others with a `type` run on Anthropic's servers.
TOOL_TYPES = {None, "custom", "bash_20250124"}
BLOCKS = {"text", "tool_use", "tool_result", "thinking", "redacted_thinking", "fallback"}


def refusal(body: object) -> str | None:
    """Why this request may not be passed on, or None."""
    if not isinstance(body, dict):
        return "the body isn't an object"
    if extra := body.keys() - FIELDS:
        return f"not allowed: {', '.join(sorted(extra))}"
    if body.get("fallbacks", "default") != "default":
        return "fallbacks may only be 'default'"
    for tool in body.get("tools", []):
        if tool.get("type") not in TOOL_TYPES:
            return f"not allowed: the tool {tool.get('type')}"
    for message in body.get("messages", []):
        if reason := content_refusal(message.get("content")):
            return reason
    return None


def content_refusal(content: object) -> str | None:
    if isinstance(content, str):
        return None
    for block in content or []:
        if block.get("type") not in BLOCKS:
            return f"not allowed: {block.get('type')} content"
        if block["type"] == "tool_result" and (reason := content_refusal(block.get("content"))):
            return reason
    return None


class Relay(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.partition("?")[0] != "/v1/messages":
            self.refuse("only /v1/messages")
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            reason = refusal(body)
        except (ValueError, TypeError, AttributeError):
            reason = "not a Messages API request"
        if reason:
            self.refuse(reason)
            return
        request = urllib.request.Request(
            f"{UPSTREAM}/v1/messages?beta=true",
            json.dumps(body).encode(),  # what was checked, not what was sent
            {
                "content-type": "application/json",
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "server-side-fallback-2026-07-01",
                "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=600) as response:
                self.reply(response.status, response.read())
        except urllib.error.HTTPError as e:
            self.reply(e.code, e.read())

    def refuse(self, reason: str):
        print(f"refused: {reason}")
        error = {"type": "permission_error", "message": f"refused by the relay: {reason}"}
        self.reply(403, json.dumps({"type": "error", "error": error}).encode())

    def reply(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8080), Relay).serve_forever()
