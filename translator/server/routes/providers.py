"""Provider accounts and their credentials.

Secrets are write-only: they can be set here, but every response is redacted
and the placeholder sent back means "keep the stored value" (see ``secrets``).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response
from pydantic import BaseModel, model_validator

from ...config import AppConfig, EngineKind, ProviderConfig
from ...config.legacy import hoist_provider_settings
from ...engines import engine_settings_model, provider_settings_model
from ...errors import ApiError
from ..deps import StoreDep
from ..editing import apply_edit, merge_patch
from ..secrets import (
    redact_provider,
    refuse_carried_secrets,
    resolve_entry_secrets,
    supplied_settings,
)

router = APIRouter(tags=["providers"])


class ProviderPatch(BaseModel):
    kind: EngineKind | None = None
    settings: dict[str, Any] | None = None

    _hoist = model_validator(mode="before")(hoist_provider_settings)


@router.post("/providers", status_code=201)
async def create_provider(payload: ProviderConfig, store: StoreDep) -> ProviderConfig:
    def edit(current: AppConfig, data: dict[str, Any]) -> None:
        if current.provider(payload.id) is not None:
            raise ApiError(409, "provider_exists", f"provider {payload.id!r} exists")
        # A new provider has no stored secrets, so placeholders are dropped.
        data["providers"].append(resolve_entry_secrets(payload.model_dump(), None))

    created = (await apply_edit(store, edit)).provider(payload.id)
    assert created is not None
    return redact_provider(created)


@router.patch("/providers/{provider_id:path}")
async def update_provider(
    provider_id: str, payload: ProviderPatch, store: StoreDep
) -> ProviderConfig:
    incoming = payload.model_dump(exclude_unset=True)

    def edit(current: AppConfig, data: dict[str, Any]) -> None:
        stored = current.provider(provider_id)
        if stored is None:
            raise ApiError(404, "not_found", f"unknown provider {provider_id!r}")
        # Placeholder values mean "keep the stored secret" (see secrets module).
        changes = resolve_entry_secrets(incoming, stored)
        # Switching kind swaps in a different settings model — for the account
        # and for every engine on it, since an engine's model comes from its
        # provider's kind. Only what the new models declare can survive; the
        # old kind's endpoint, credentials and model names go with it.
        new_kind: EngineKind | None = changes.get("kind")
        if new_kind == stored.kind:
            new_kind = None
        keep = set(provider_settings_model(new_kind).model_fields) if new_kind else None
        for entry in data["providers"]:
            if entry["id"] == provider_id:
                merge_patch(entry, changes, keep=keep)
                refuse_carried_secrets(stored, entry, supplied_settings(incoming))
        if new_kind is None:
            return
        engine_keep = set(engine_settings_model(new_kind).model_fields)
        for entry in data["engines"]:
            if entry["provider"] == provider_id:
                merge_patch(entry, {}, keep=engine_keep)

    updated = (await apply_edit(store, edit)).provider(provider_id)
    assert updated is not None
    return redact_provider(updated)


@router.delete("/providers/{provider_id:path}", status_code=204)
async def delete_provider(provider_id: str, store: StoreDep) -> Response:
    def edit(current: AppConfig, data: dict[str, Any]) -> None:
        if current.provider(provider_id) is None:
            raise ApiError(404, "not_found", f"unknown provider {provider_id!r}")
        used_by = [e.id for e in current.engines if e.provider == provider_id]
        if used_by:
            raise ApiError(
                409,
                "provider_in_use",
                f"provider {provider_id!r} is used by engines: {', '.join(used_by)}",
            )
        data["providers"] = [p for p in data["providers"] if p["id"] != provider_id]

    await apply_edit(store, edit)
    return Response(status_code=204)
