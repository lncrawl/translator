"""Standalone server entry point: ``uvicorn translator.main:app``.

Importing this module loads the config and builds the app; for a
side-effect-free factory use ``translator.create_app``.
"""

from .server import configure_logging, create_app
from .server.app import allowed_hosts_from_env, api_token_from_env

configure_logging()
app = create_app(
    api_token=api_token_from_env(),
    allowed_hosts=allowed_hosts_from_env(),
)
