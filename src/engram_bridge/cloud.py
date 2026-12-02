"""Read-only HTTPS probes of a target's Engram Cloud server (stdlib only, TLS verified).

Trust comes from the system store and `SSL_CERT_FILE`/`SSL_CERT_DIR` (OpenSSL defaults). Redirects are never
followed, so a bearer token cannot be forwarded to another host."""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

from . import __version__
from . import engram as eg

TIMEOUT = 10
MAX_BODY = 65536
SERVICE = "engram-cloud"


def _context():
    return ssl.create_default_context()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(url, token=None):
    """GET `url`; returns (status, body text). HTTP error statuses are returned; network errors raise OSError."""
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "engram-bridge/" + __version__)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=_context()))
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            return r.status, r.read(MAX_BODY).decode("utf-8", "replace")
    except urllib.error.HTTPError as ex:
        try:
            return ex.code, ex.read(MAX_BODY).decode("utf-8", "replace")
        finally:
            ex.close()


def health(server):
    """(ok, message): `GET {server}/health` answers 200 with JSON `service == "engram-cloud"`."""
    url = server.rstrip("/") + "/health"
    try:
        status, body = _get(url)
    except OSError as ex:
        return False, "cannot reach %s: %s" % (url, eg.redact(getattr(ex, "reason", ex)))
    if status != 200:
        return False, "GET %s returned HTTP %d" % (url, status)
    try:
        doc = json.loads(body)
    except ValueError:
        doc = None
    if not isinstance(doc, dict) or doc.get("service") != SERVICE:
        return False, "GET %s did not answer as %s (not an Engram Cloud server?)" % (url, SERVICE)
    return True, "%s answers as %s" % (server, SERVICE)


def probe_token(server, token, project):
    """(ok, message): the lightest authenticated read, `GET {server}/sync/pull?project=P`.

    200 or 404 mean the server accepted the token; 401/403 mean it rejected it. The token is never in a message."""
    url = "%s/sync/pull?project=%s" % (server.rstrip("/"), urllib.parse.quote(project, safe=""))
    try:
        status, _ = _get(url, token)
    except OSError as ex:
        return False, eg.redact("cannot reach %s: %s" % (server, getattr(ex, "reason", ex)), [token])
    except ValueError:
        return False, "token probe could not be sent (invalid request)"
    if status in (401, 403):
        return False, "token rejected by server (HTTP %d)" % status
    if 200 <= status < 300 or status == 404:
        return True, "token accepted by server"
    return False, "token probe got unexpected HTTP %d" % status
