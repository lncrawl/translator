"""FastAPI application factory.

Importable without side effects — config is only loaded when ``create_app``
runs. The standalone server entry point lives in ``translator.main``.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Security
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.security import HTTPBasic, HTTPBearer

from .. import __version__
from ..config import AppConfig, load_config, resolve_config_path
from ..core import Router, build_router
from ..core.store import ConfigStore
from . import routes
from .handlers import install_error_handlers
from .middleware import (
    BearerTokenMiddleware,
    BodyLimitMiddleware,
    HostGuardMiddleware,
)

logger = logging.getLogger(__name__)

LOG_LEVEL_ENV = "LOG_LEVEL"
API_TOKEN_ENV = "TRANSLATOR_API_TOKEN"
ALLOWED_HOSTS_ENV = "TRANSLATOR_ALLOWED_HOSTS"

OPENAPI_TAGS = [
    {"name": "translation", "description": "Translate and detect language"},
    {"name": "engines", "description": "Engine status and management"},
    {
        "name": "providers",
        "description": "Provider accounts and API keys (secrets are"
        " write-only: set here, redacted in every response)",
    },
    {"name": "config", "description": "Whole-config, routing, and policy"},
    {"name": "service", "description": "Liveness and readiness"},
]


def configure_logging() -> None:
    """Attach a formatted handler to the app's loggers ($LOG_LEVEL, default
    INFO). No-op when the root logger already has handlers (e.g. pytest)."""
    logging.basicConfig(
        level=os.environ.get(LOG_LEVEL_ENV, "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _build_store(
    config: AppConfig | None,
    engine_router: Router | None,
    config_path: str | Path | None,
) -> ConfigStore:
    if config is not None:
        resolved_config = config
        persist_path = Path(config_path) if config_path is not None else None
    else:
        persist_path = resolve_config_path(config_path)
        resolved_config = load_config(persist_path)
    return ConfigStore(
        resolved_config,
        engine_router or build_router(resolved_config),
        persist_path,
    )


def api_token_from_env() -> str | None:
    """$TRANSLATOR_API_TOKEN, or ``None`` when it is unset or blank."""
    return os.environ.get(API_TOKEN_ENV, "").strip() or None


def allowed_hosts_from_env() -> list[str]:
    """Extra host names from $TRANSLATOR_ALLOWED_HOSTS (comma-separated;
    ``*`` accepts any). Empty still turns the host check on: it then accepts
    only the names no outsider can claim."""
    return [h.strip() for h in os.environ.get(ALLOWED_HOSTS_ENV, "").split(",")]


def create_app(
    config: AppConfig | None = None,
    engine_router: Router | None = None,
    config_path: str | Path | None = None,
    store: ConfigStore | None = None,
    auth: bool = False,
    api_token: str | None = None,
    allowed_hosts: Iterable[str] | None = None,
) -> FastAPI:
    """Build the app. When ``config`` is given explicitly (tests), runtime
    config changes are not persisted unless ``config_path`` is also given.

    When ``store`` is given (embedded mode: a host application mounts this
    app next to a ``TranslatorService`` sharing the same store), the caller
    owns the store's lifecycle — the app will not close it. Mounted sub-app
    lifespans never run under Starlette, so nothing here may depend on one.

    The app has no user model. Two ways to keep strangers out:

    - ``api_token`` makes the app itself require that Bearer token on every
      route but the dashboard shell, its assets, the docs and ``/health``.
      This is what the standalone server uses.
    - ``auth`` only declares the Bearer scheme, so the docs show an Authorize
      button and clients send a token; a mounting host is expected to verify
      it before the request gets here.

    ``allowed_hosts`` turns on the ``Host`` check against DNS rebinding and
    names the extra hosts to accept (see ``HostGuardMiddleware``). ``None``
    leaves it off, for a mounting host that does its own.

    The app never reads a forwarded prefix from request headers: a client
    could use one to make the router see a different path than the one an
    auth gate in front of it approved. Behind a prefix-stripping proxy, set
    the prefix with uvicorn's ``--root-path`` instead.
    """
    caller_store = store
    active_store = caller_store or _build_store(config, engine_router, config_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if caller_store is None:  # we built it, so we own closing it
            await active_store.close()

    # Declared for the docs; enforcement is the middleware's or the host's.
    dependencies = []
    if auth or api_token:
        dependencies += [
            Security(HTTPBasic(auto_error=False)),
            Security(HTTPBearer(auto_error=False)),
        ]

    app = FastAPI(
        title="translator",
        version=__version__,
        lifespan=lifespan,
        dependencies=dependencies,
        openapi_tags=OPENAPI_TAGS,
    )
    # Outermost last: host, then token, then body size, then compression.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(BodyLimitMiddleware)
    if api_token:
        app.add_middleware(BearerTokenMiddleware, token=api_token)
    if allowed_hosts is not None:
        app.add_middleware(HostGuardMiddleware, allowed=list(allowed_hosts))

    app.state.store = active_store
    routes.mount_static(app)
    app.include_router(routes.router)
    install_error_handlers(app)
    return app
