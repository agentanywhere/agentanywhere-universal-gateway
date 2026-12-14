"""The path a backend is asked for, written from the path the gateway reads."""
from urllib.parse import quote

# What httpx keeps as written in a path (WHATWG's path percent-encode set): printable ASCII but for
# space, `"`, `#`, `<`, `>`, `?`, `` ` ``, `{` and `}`. Letters and digits are always kept.
_KEPT = "!$&'()*+,-./:;=@[\\]^_|~"


def backend_path(path: str) -> str:
    """A decoded request path written as the path of a URL.

    The server decodes a request's path once, and every check (the key's allowed paths, policies,
    routes, the agent edge) reads it decoded. A ``%`` still in it is a percent sign, so it is
    written ``%25``. Written bare, the backend, or httpx itself, would decode the path a second
    time, and a caller's ``%252e%252e`` that the gateway read as ``%2e%2e`` would arrive as ``..``.
    Everything else is escaped as httpx escapes it, so the result is ASCII that no client writes
    again.
    """
    return quote(path, safe=_KEPT)
