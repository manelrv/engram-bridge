import json
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

from engram_bridge import __version__, cloud


class Handler(BaseHTTPRequestHandler):
    seen = []
    agents = []

    def do_GET(self):
        Handler.agents.append(self.headers.get("User-Agent"))
        Handler.seen.append((self.path, self.headers.get("Authorization")))
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", "/health")
            self.end_headers()
            return
        code, body = {"/health": (200, b'{"service": "engram-cloud"}'),
                      "/sync/pull?project=p": (200, b'{"chunks": []}'),
                      "/sync/pull?project=bad": (401, b"unauthorized: unknown token")}.get(self.path, (404, b"nope"))
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class Get(unittest.TestCase):
    """The real HTTP layer, against a local server (plain http: the tool never sends a token over it)."""

    def setUp(self):
        Handler.seen = []
        Handler.agents = []
        self.srv = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = "http://127.0.0.1:%d" % self.srv.server_port

    def test_status_and_body_for_2xx_and_http_errors(self):
        self.assertEqual(cloud._get(self.base + "/health")[0], 200)
        self.assertEqual(json.loads(cloud._get(self.base + "/health")[1])["service"], "engram-cloud")
        self.assertEqual(cloud._get(self.base + "/sync/pull?project=bad", "t")[0], 401)
        self.assertEqual(cloud._get(self.base + "/missing")[0], 404)

    def test_bearer_header_only_when_token_given(self):
        cloud._get(self.base + "/health")
        cloud._get(self.base + "/sync/pull?project=p", "tok")
        self.assertEqual(Handler.seen, [("/health", None), ("/sync/pull?project=p", "Bearer tok")])

    def test_user_agent_names_the_tool_not_python_urllib(self):
        cloud._get(self.base + "/health")
        cloud._get(self.base + "/sync/pull?project=p", "tok")
        self.assertEqual(Handler.agents, ["engram-bridge/" + __version__] * 2)

    def test_redirects_are_not_followed(self):
        self.assertEqual(cloud._get(self.base + "/redir", "tok")[0], 302)
        self.assertEqual(Handler.seen, [("/redir", "Bearer tok")])

    def test_unreachable_raises_urlerror(self):
        self.srv.shutdown()
        self.srv.server_close()
        with self.assertRaises(OSError):
            cloud._get(self.base + "/health")

    def test_health_and_probe_results(self):
        self.assertEqual(cloud.health(self.base)[0], True)
        self.assertEqual(cloud.health(self.base + "/")[0], True)
        self.assertEqual(cloud.probe_token(self.base, "tok", "p")[0], True)
        ok, msg = cloud.probe_token(self.base, "sekret", "bad")
        self.assertFalse(ok)
        self.assertIn("token rejected by server", msg)
        self.assertNotIn("sekret", msg)
        self.assertEqual(cloud.probe_token(self.base, "tok", "other")[0], True)  # 404

    def test_timeout_is_ten_seconds_and_tls_verified(self):
        self.assertEqual(cloud.TIMEOUT, 10)
        ctx = cloud._context()
        import ssl
        self.assertEqual((ctx.verify_mode, ctx.check_hostname), (ssl.CERT_REQUIRED, True))


if __name__ == "__main__":
    unittest.main()
