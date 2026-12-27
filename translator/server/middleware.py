"""HTTP middleware: who may call, under which host name, and how much they
may send.

All three are plain ASGI classes, not ``BaseHTTPMiddleware``: they have to
answer before the body is read, and the body limit has to watch it arrive.
"""

from __future__ import annotations

import hmac
import ipaddress
from collections.abc import Iterable

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .dto import ErrorDetail, ErrorResponse

# Reject request bodies larger than this before parsing them. Generous
# headroom over the largest valid payload (1M chars of HTML + glossary).
MAX_BODY_BYTES = 10 * 1024 * 1024

# Reachable without a token: the dashboard shell and its assets, which a
# browser loads before any script can attach a header, the docs, and the
# liveness probe.
PUBLIC_PATHS = frozenset(
    {"/", "/health", "/docs", "/redoc", "/docs/oauth2-redirect", "/openapi.json"}
)
PUBLIC_PREFIX = "/static/"

ANY_HOST = "*"


def _error(
    status: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(
        status_code=status, content=body.model_dump(exclude_none=True), headers=headers
    )


def _route_path(scope: Scope) -> str:
    """The path as the router will match it: without the mount prefix."""
    path: str = scope.get("path") or "/"
    root: str = scope.get("root_path") or ""
    if root and path.startswith(root):
        return path[len(root) :] or "/"
    return path


class BodyLimitMiddleware:
    """Refuse a request body over ``MAX_BODY_BYTES``.

    ``Content-Length`` is checked up front, and the bytes are counted as they
    arrive as well: a chunked request declares no length at all.
    """

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    def _too_large(self) -> JSONResponse:
        return _error(
            413, "payload_too_large", f"request body exceeds {self.max_bytes} bytes"
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            declared = int(Headers(scope=scope).get("content-length", "0"))
        except ValueError:
            declared = 0  # malformed header; the server rejects it downstream
        if declared > self.max_bytes:
            await self._too_large()(scope, receive, send)
            return

        received = 0
        started = False
        rejected = False

        async def counting_receive() -> Message:
            nonlocal received, rejected
            message = await receive()
            if message["type"] != "http.request" or rejected:
                return message
            received += len(message.get("body", b""))
            if received <= self.max_bytes:
                return message
            rejected = True
            if not started:
                await self._too_large()(scope, receive, send)
            # The app sees a client that went away and stops reading.
            return {"type": "http.disconnect"}

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if rejected:
                return  # the 413 is the response; drop whatever the app adds
            started = True
            await send(message)

        await self.app(scope, counting_receive, guarded_send)


class BearerTokenMiddleware:
    """Require ``Authorization: Bearer <token>`` on everything but the public
    paths. For the standalone server; a host that mounts the app verifies its
    own users instead."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._expected = f"Bearer {token}".encode()

    def _is_public(self, scope: Scope) -> bool:
        if scope["method"] not in ("GET", "HEAD"):
            return False
        path = _route_path(scope)
        return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIX)

    def _is_authorized(self, scope: Scope) -> bool:
        supplied = Headers(scope=scope).get("authorization", "")
        return hmac.compare_digest(supplied.encode(), self._expected)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or self._is_public(scope)
            or self._is_authorized(scope)
        ):
            await self.app(scope, receive, send)
            return
        response = _error(
            401,
            "unauthorized",
            "a valid API token is required",
            {"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)


class HostGuardMiddleware:
    """Refuse requests whose ``Host`` could be a name someone else controls.

    A page on any site can make its own domain resolve to this machine and
    then call the API as if it were same-origin (DNS rebinding). That needs a
    public domain name in ``Host``, so an IP address, ``localhost`` and
    single-label names (a Docker service, a machine on the LAN) are always
    accepted; any other name has to be listed.
    """

    def __init__(self, app: ASGIApp, allowed: Iterable[str]) -> None:
        self.app = app
        names = {name.strip().lower().rstrip(".") for name in allowed}
        self._any = ANY_HOST in names
        self._allowed = names - {"", ANY_HOST}

    @staticmethod
    def _hostname(header: str) -> str:
        host = header.strip().lower()
        if host.startswith("["):  # [ipv6]:port
            return host[1:].partition("]")[0]
        return host.partition(":")[0].rstrip(".")

    def _is_allowed(self, host: str) -> bool:
        if not host:
            return False
        if host in self._allowed or "." not in host:
            return True
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return False
        return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._any:
            await self.app(scope, receive, send)
            return
        host = self._hostname(Headers(scope=scope).get("host", ""))
        if self._is_allowed(host):
            await self.app(scope, receive, send)
            return
        response = _error(
            400,
            "host_not_allowed",
            f"host {host!r} is not allowed; list it in TRANSLATOR_ALLOWED_HOSTS",
        )
        await response(scope, receive, send)
