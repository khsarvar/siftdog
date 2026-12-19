"""The sandbox's way to the model, and nothing else: passes POST /v1/messages on to the Claude API
with the API key, which therefore never enters the sandbox."""

import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.environ.get("MODEL_UPSTREAM") or "https://api.anthropic.com"
PASSED_ON = ("content-type", "anthropic-version", "anthropic-beta")


class Relay(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.partition("?")[0] != "/v1/messages":
            self.reply(403, b'{"error": "only /v1/messages"}')
            return
        body = self.rfile.read(int(self.headers["content-length"]))
        headers = {h: self.headers[h] for h in PASSED_ON if h in self.headers}
        headers["x-api-key"] = os.environ["ANTHROPIC_API_KEY"]
        request = urllib.request.Request(UPSTREAM + self.path, body, headers)
        try:
            with urllib.request.urlopen(request, timeout=600) as response:
                self.reply(response.status, response.read())
        except urllib.error.HTTPError as e:
            self.reply(e.code, e.read())

    def reply(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("", 8080), Relay).serve_forever()
