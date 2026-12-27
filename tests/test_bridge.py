"""Exercise an ephemeral loopback server. No browser, account or remote services."""
from http.client import HTTPConnection, HTTPResponse
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from cutforge.bridge import _Server, _Handler, _MAX_BYTES


_ORIGIN = "chrome-extension://" + "ab"*16


class _Wire:
    """In-process byte stream for HTTP parsing on hosts with TCP listeners disabled."""

    def __init__(self, body=b""):
        self.body = body
        self.sent = BytesIO()

    def sendall(self, data):
        self.sent.write(data)

    def makefile(self, *args):
        return BytesIO(self.body)

    def settimeout(self, timeout):
        pass

    def close(self):
        pass


def _unbound(root):
    with patch.object(ThreadingHTTPServer, "server_bind"), patch.object(ThreadingHTTPServer, "server_activate"):
        server = _Server(root, 7189)
        server.server_port = 7189
        return server


class TestBridge(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.server = _unbound(self.root)
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.addCleanup(self.server.server_close)

    def request(self, method="POST", path="/v1/command", body=b'{"command":"health"}',
                headers=None, authenticated=True):
        h = {"Content-Type": "application/json"}
        if authenticated:
            h["Authorization"] = "Bearer " + self.server.token
        h.update(headers or {})
        client = HTTPConnection(*self.server.server_address, timeout=4)
        try:
            wire = client.sock = _Wire()
            client.request(method, path, body, h)
            stream = _Wire(wire.sent.getvalue())
            _Handler(stream, ("127.0.0.1", 50000), self.server)
            response = HTTPResponse(_Wire(stream.sent.getvalue()))
            response.begin()
            raw = response.read()
            self.assertNotIn(self.server.token.encode(), raw)
            return response.status, response.headers, json.loads(raw) if raw else {}
        finally:
            client.close()

    def test_local_and_extension_call_and_preflight(self):
        with patch("cutforge.commands.execute", return_value={"name": "ok"}) as execute:
            status, headers, data = self.request(headers={"Origin": _ORIGIN})
            self.assertEqual(status, 200)
            self.assertEqual(data, {"ok": True, "result": {"name": "ok"}})
            self.assertEqual(headers["Access-Control-Allow-Origin"], _ORIGIN)
            self.assertIsNone(headers["Set-Cookie"])
            execute.assert_called_once_with(self.root, {"command": "health"})
        status, headers, data = self.request()
        self.assertEqual(status, 200)
        self.assertIn("version", data["result"])
        self.assertIsNone(headers["Access-Control-Allow-Origin"])
        preflight = {"Origin": _ORIGIN, "Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "content-type, authorization"}
        status, headers, _ = self.request("OPTIONS", headers=preflight, authenticated=False)
        self.assertEqual(status, 204)
        self.assertEqual(headers["Access-Control-Allow-Methods"], "POST")
        for override in ({"Access-Control-Request-Headers": "x-invalid"},
                         {"Origin": "https://example.invalid"}, {"Access-Control-Request-Method": "PUT"}):
            self.assertEqual(self.request("OPTIONS", headers={**preflight, **override})[0], 403)

    def test_rejects_untrusted_or_oversized_requests_before_execution(self):
        with patch("cutforge.commands.execute") as mock:
            for options, expected in [
                ({"authenticated": False}, 401),
                ({"headers": {"Authorization": "Bearer invalid"}}, 401),
                ({"headers": {"Origin": "https://example.invalid"}}, 403),
                ({"headers": {"Origin": "null"}}, 403),
                ({"headers": {"Origin": _ORIGIN + ".invalid"}}, 403),
                ({"headers": {"Cookie": "not=allowed"}}, 403),
                ({"headers": {"Host": "localhost:7189"}}, 403),
                ({"headers": {"Content-Length": str(_MAX_BYTES + 1)}}, 413),
                ({"headers": {"Content-Type": "text/plain"}}, 415),
                ({"headers": {"Transfer-Encoding": "chunked"}}, 400),
                ({"path": "/v1/command?token=ignored"}, 404),
                ({"body": b'{"command":"x","command":"y"}'}, 400),
                ({"body": b'{"n":NaN}'}, 400),
                ({"body": b'[]'}, 400),
                ({"body": json.dumps({"value": self.server.token}).encode()}, 400),
            ]:
                with self.subTest(expected=expected, values=list(options)):
                    status, headers, data = self.request(**options)
                    self.assertEqual(status, expected)
                    self.assertFalse(data["ok"])
                    self.assertIsNone(headers["Access-Control-Allow-Origin"])
            mock.assert_not_called()

    def test_releases_lock_and_redacts_errors(self):
        with patch("cutforge.commands.execute", side_effect=ValueError("bad " + self.server.token)):
            status, _, data = self.request()
            self.assertEqual(status, 400)
            self.assertEqual(data["error"], "bad [redacted]")
        with self.server.job:
            self.assertEqual(self.request()[0], 429)
        self.assertEqual(self.request()[0], 200)

    def test_token_changes_when_restarting(self):
        with _unbound(self.root) as other:
            self.assertNotEqual(self.server.token, other.token)
            self.assertGreaterEqual(len(other.token), 40)
            self.assertEqual(list(self.root.iterdir()), [])

    def test_live_loopback_when_permitted(self):
        try:
            server = _Server(self.root, 0)
        except PermissionError:
            self.skipTest("Local TCP bind denied by this execution environment")
        with server:
            thread = Thread(target=server.serve_forever, args=(.01,), daemon=True)
            thread.start()
            client = HTTPConnection(*server.server_address, timeout=4)
            try:
                client.request("POST", "/v1/command", b'{"command":"health"}',
                               {"Content-Type": "application/json", "Authorization": "Bearer " + server.token})
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertTrue(json.loads(response.read())["ok"])
            finally:
                client.close()
                server.shutdown()
                thread.join(2)
