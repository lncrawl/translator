"""Write-only handling of credentials stored in config.

Secrets can be *set* through the API and the web UI, but never read back:
every response that carries config replaces each stored secret with
``SECRET_PLACEHOLDER``. Writes may send the placeholder back to mean "keep the
stored value", so a redacted config round-trips safely through ``GET /config``
→ edit → ``PUT /config`` without ever exposing a token.

Write-only also means a stored secret stays with the destination it was given
for: an edit that changes a provider's kind or endpoint has to bring the
secret along itself (see :func:`refuse_carried_secrets`).

Which ``settings`` keys count as secret comes from the per-kind settings models
(fields declared with ``secret=True``). A key the kind does not declare is
treated as secret as well — validation normally rejects those, but redaction
must stay safe on any dict that reached us without it.

Note that a plaintext field holding opaque user data (``extra_body``) is
returned as-is; its *contents* are never scanned, so a token pasted in there is
readable through ``GET /config``.
"""

from __future__ import annotations

from typing import Any, TypeVar

from ..config import AppConfig, EngineConfig, EngineKind, ProviderConfig
from ..engines import (
    Settings,
    endpoint_keys,
    engine_settings_model,
    provider_settings_model,
    secret_keys,
)
from ..errors import ApiError

SECRET_PLACEHOLDER = "__secret__"

# The two config entries that carry a settings bag; both are handled alike here.
Entry = TypeVar("Entry", ProviderConfig, EngineConfig)


def _redact(entry: Entry, model: type[Settings]) -> Entry:
    """A copy of ``entry`` with every set secret in its settings replaced by
    the placeholder. Unset secrets stay as-is so clients can still tell
    "configured" from "missing"."""
    secrets = secret_keys(model)
    declared = set(model.model_fields)
    return entry.model_copy(
        update={
            "settings": {
                key: SECRET_PLACEHOLDER
                if value and (key in secrets or key not in declared)
                else value
                for key, value in entry.settings.items()
            }
        }
    )


def redact_provider(provider: ProviderConfig) -> ProviderConfig:
    return _redact(provider, provider_settings_model(provider.kind))


def redact_engine(engine: EngineConfig, kind: EngineKind) -> EngineConfig:
    """``kind`` is the *provider's* — an engine's settings model follows it."""
    return _redact(engine, engine_settings_model(kind))


def redact_config(config: AppConfig) -> AppConfig:
    """A copy of ``config`` safe to serialize into any response."""
    kinds = {p.id: p.kind for p in config.providers}
    return config.model_copy(
        update={
            "providers": [redact_provider(p) for p in config.providers],
            "engines": [
                redact_engine(e, kinds[e.provider]) if e.provider in kinds else e
                for e in config.engines
            ],
        }
    )


def resolve_entry_secrets(
    entry: dict[str, Any], stored: Entry | None
) -> dict[str, Any]:
    """Resolve placeholder values in an incoming entry against what is stored:
    placeholder means "keep what is stored". A placeholder with nothing behind
    it is dropped rather than saved literally, so the sentinel can never become
    a credential.

    Deliberately kind-blind — it only asks whether a value *is* the sentinel.
    A single ``PUT /config`` can change a provider's ``kind`` while carrying
    placeholders, and there would be no right answer to whose declarations
    apply.
    """
    resolved = dict(entry)
    settings = resolved.get("settings")
    if not isinstance(settings, dict):
        return resolved
    saved = stored.settings if stored else {}
    kept: dict[str, Any] = {}
    for key, value in settings.items():
        if value == SECRET_PLACEHOLDER:
            value = saved.get(key)
            if value is None:
                continue
        kept[key] = value
    resolved["settings"] = kept
    return resolved


def supplied_settings(entry: dict[str, Any]) -> set[str]:
    """Settings keys an incoming entry gives a value of its own for, as
    opposed to the placeholder that asks for the stored one."""
    settings = entry.get("settings")
    if not isinstance(settings, dict):
        return set()
    return {key for key, value in settings.items() if value != SECRET_PLACEHOLDER}


def refuse_carried_secrets(
    stored: ProviderConfig, entry: dict[str, Any], supplied: set[str]
) -> None:
    """Reject an edit that would send a stored secret somewhere new.

    Secrets are write-only, and that has to hold against whoever can edit the
    config: without this, pointing a provider at another host while keeping
    its key would hand the key to that host on the next request. So when the
    kind or an endpoint field changes, every secret that survives must come
    from the request itself: sent again, or cleared with a null.

    ``entry`` is the provider as it would be saved; ``supplied`` names the
    settings keys the request set itself (see :func:`supplied_settings`).
    """
    settings = entry.get("settings") or {}
    models = {
        provider_settings_model(stored.kind),
        provider_settings_model(entry["kind"]),
    }
    moved = ["kind"] if entry["kind"] != stored.kind else []
    endpoints = {key for model in models for key in endpoint_keys(model)}
    moved += sorted(
        key for key in endpoints if settings.get(key) != stored.settings.get(key)
    )
    if not moved:
        return
    secrets = {key for model in models for key in secret_keys(model)}
    carried = sorted(
        key
        for key in secrets - supplied
        if settings.get(key) and settings.get(key) == stored.settings.get(key)
    )
    if carried:
        raise ApiError(
            422,
            "secret_required",
            f"provider {stored.id!r}: changing {', '.join(moved)} needs"
            f" {', '.join(carried)} to be sent again (or cleared), because a"
            " stored secret is never sent to a different endpoint",
        )


def resolve_config_secrets(candidate: AppConfig, current: AppConfig) -> AppConfig:
    """Resolve placeholders throughout an incoming full config (matching
    entries by id against ``current``)."""
    providers = []
    for provider in candidate.providers:
        incoming = provider.model_dump()
        stored = current.provider(provider.id)
        entry = resolve_entry_secrets(incoming, stored)
        if stored is not None:
            refuse_carried_secrets(stored, entry, supplied_settings(incoming))
        providers.append(ProviderConfig.model_validate(entry))
    engines = [
        EngineConfig.model_validate(
            resolve_entry_secrets(e.model_dump(), current.engine(e.id))
        )
        for e in candidate.engines
    ]
    return candidate.model_copy(update={"providers": providers, "engines": engines})
