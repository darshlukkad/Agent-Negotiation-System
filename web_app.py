"""Small standard-library web server for the live negotiation demo."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from src.ai_negotiator import ai_configuration_status
from src.demo import run_demo


HOST = "127.0.0.1"
PORT = 8000
MAX_REQUEST_BYTES = 16_000
PAGE = Path(__file__).parent / "web" / "index.html"


class DemoHandler(BaseHTTPRequestHandler):
    server_version = "AgentNegotiationDemo/1.0"

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            content = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        elif path == "/api/health":
            configuration = ai_configuration_status()
            self._send_json(200, {"status": "ok", "engine": "groq-multi-agent", **configuration})
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/api/negotiate":
            self._send_json(404, {"error": "Not found"})
            return

        port = self.server.server_port
        allowed_origins = {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
        }
        if self.headers.get("Origin") not in allowed_origins:
            self._send_json(403, {"error": "Cross-origin requests are not allowed"})
            return
        if self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "Content-Type must be application/json"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Invalid request length"})
            return
        if length <= 0 or length > MAX_REQUEST_BYTES:
            self._send_json(400, {"error": "Prompt must be between 1 and 16,000 bytes"})
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"error": "Request must contain valid JSON"})
            return
        prompt = payload.get("prompt") if isinstance(payload, dict) else None
        if not isinstance(prompt, str) or not prompt.strip():
            self._send_json(400, {"error": "Enter a prompt before starting negotiation"})
            return
        if len(prompt) > 8_000:
            self._send_json(400, {"error": "Prompt must be 8,000 characters or fewer"})
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(event: dict) -> None:
            self.wfile.write((json.dumps(event, ensure_ascii=True) + "\n").encode("utf-8"))
            self.wfile.flush()

        try:
            run_demo(prompt.strip(), emit)
        except ValueError as error:
            emit({"type": "error", "message": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            return

    def _send_json(self, status: int, payload: dict) -> None:
        content = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: object) -> None:
        print(f"[demo] {self.address_string()} - {format % args}")


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), DemoHandler)
    print(f"Agent Negotiation System demo: http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping demo server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
