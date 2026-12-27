"""A single-user CutForge bridge bound to IPv4 loopback for one terminal session."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import sys
from threading import Lock


_MAX_BYTES = 2 * 1024 * 1024
_PATH = "/v1/command"
_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")


def _unique_keys(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate JSON field")
    return obj


class _Handler(BaseHTTPRequestHandler):
    # A fresh connection per request. Neither request lines nor headers go to logs.
    timeout = 15
    origin = None

    def log_message(self, *args):
        pass

    def send_error(self, code, *args, **kwargs):
        self._error(code, "Invalid or unsupported HTTP request")

    def _send(self, status, payload=None):
        body = b""
        if payload is not None:
            body = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
            body = body.replace(self.server.token.encode(), b"[redacted]")
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json")
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Vary", "Origin")
        if self.origin:
            self.send_header("Access-Control-Allow-Origin", self.origin)
        if status == 204:
            self.send_header("Access-Control-Allow-Methods", "POST")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, message, detail=None):
        self._send(status, {"ok": False, "error": message, "failure":detail or {"code":"HTTP_"+str(status),"message":message,"operation":"bridge"}})

    def _allowed(self):
        if self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]:
            self._error(403, "Invalid host")
            return False
        if self.path != _PATH or self.requestline.split()[1] != _PATH:
            self._error(404, "Unknown endpoint")
            return False
        origins = self.headers.get_all("Origin", [])
        if origins:
            if len(origins) != 1 or not _ORIGIN.fullmatch(origins[0]):
                self._error(403, "Origin denied")
                return False
            self.origin = origins[0]
        if "Cookie" in self.headers or "Cookie2" in self.headers:
            self._error(403, "Cookies are not accepted")
            return False
        if "Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers:
            self._error(400, "Unsupported encoding")
            return False
        return True

    def do_OPTIONS(self):
        if not self._allowed():
            return
        headers = self.headers.get_all("Access-Control-Request-Headers", [])
        requested = {h.strip().lower() for h in ",".join(headers).split(",")}
        if (not self.origin or self.headers.get_all("Access-Control-Request-Method") != ["POST"]
                or not requested <= {"authorization", "content-type"}):
            self._error(403, "Preflight denied")
            return
        self._send(204)

    def do_POST(self):
        if not self._allowed():
            return
        auth = self.headers.get_all("Authorization", [])
        expected = f"Bearer {self.server.token}".encode()
        if len(auth) != 1 or not secrets.compare_digest(auth[0].encode(), expected):
            self._error(401, "Invalid session token")
            return
        if (len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"
                or self.headers.get_content_charset("utf-8") != "utf-8"):
            self._error(415, "Expected UTF-8 application/json")
            return
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch("[0-9]+", lengths[0]):
            self._error(411, "Expected one Content-Length")
            return
        if len(lengths[0]) > 10 or int(lengths[0]) > _MAX_BYTES:
            self._error(413, "Maximum request size is 2 MiB")
            return
        size = int(lengths[0])
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
            if not isinstance(data, dict) or self.server.token in json.dumps(data, allow_nan=False):
                raise ValueError
        except (ValueError, RecursionError, TimeoutError):
            self._error(400, "Expected one JSON command object")
            return
        if not self.server.job.acquire(blocking=False):
            self._error(429, "Another command is running")
            return
        try:
            from .commands import execute
            result = execute(self.server.root, data)
        except Exception as exc:
            from .trust import fault
            self._error(400,str(exc),fault(exc,data.get("command","bridge")).detail)
            return
        finally:
            self.server.job.release()
        try:
            self._send(200, {"ok": True, "result": result})
        except (TypeError, ValueError, RecursionError) as exc:
            from .trust import fault
            self._error(400,str(exc),fault(exc,data.get("command","bridge")).detail)


class _Server(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, root, port):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Bridge root must be a directory")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("Invalid TCP port")
        self.job = Lock()
        self.token = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), _Handler)

    def handle_error(self, request, client_address):
        # Do not log request data from malformed or disconnected clients.
        pass


def serve(root: Path, port: int = 7189) -> None:
    """Show the ephemeral token once in the local terminal, then run until Ctrl+C."""
    if not sys.stderr.isatty():
        raise ValueError("Start the local bridge in an interactive terminal without stderr redirection")
    with _Server(root, port) as server:
        print(f"CutForge · http://127.0.0.1:{server.server_port}{_PATH}\n"
              f"Session token: {server.token}\nCtrl+C to stop.", file=sys.stderr, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
