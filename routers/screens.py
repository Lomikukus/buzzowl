"""
routers/screens.py — Settings › Screens: turn top-level screens on and off.

  GET /api/org/screens         (member)  catalogue + workspace list + own list + effective
  PUT /api/org/screens         (admin)   {"hidden": [...]} for the whole workspace, or
                                         {"reset": true} to go back to the defaults
  PUT /api/org/screens/mine    (member)  {"hidden": [...]} just for the caller

The lists live in orgs.settings["ui"]["hidden_screens"] and
users.settings["hidden_screens"]; screens.py holds the catalogue and the rules.
Every read and write is keyed by the caller's own org_id (and user id).
"""

from fastapi import APIRouter, Depends, HTTPException

import screens
from context import DB_AVAILABLE, db_module
from routers.auth import current_user

router = APIRouter(prefix="/api/org")


def _require_db() -> None:
    if not DB_AVAILABLE or db_module is None:
        raise HTTPException(status_code=503, detail="Database unavailable")


def _hidden_from(body: dict) -> list[str]:
    raw = (body or {}).get("hidden")
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail="hidden must be a list of screen keys")
    bad = screens.unknown(raw)
    if bad:
        raise HTTPException(status_code=400, detail=f"cannot hide: {', '.join(sorted(set(bad)))}")
    return screens.clean(raw)


async def _state_for(user: dict) -> dict:
    org_settings = await db_module.get_org_settings(user["org_id"])
    user_settings = await db_module.get_user_settings(user["org_id"], user["id"])
    return screens.state(org_settings, user_settings, user.get("role", "member"))


@router.get("/screens")
async def get_screens(user: dict = Depends(current_user)):
    _require_db()
    return await _state_for(user)


@router.put("/screens")
async def set_workspace_screens(body: dict, user: dict = Depends(current_user)):
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    _require_db()
    org_id = user["org_id"]
    current = await db_module.get_org_settings(org_id)
    ui = dict(current.get("ui") or {}) if isinstance(current.get("ui"), dict) else {}
    if (body or {}).get("reset"):
        ui.pop("hidden_screens", None)
    else:
        ui["hidden_screens"] = _hidden_from(body)
    # update_org_settings merges top-level keys, so write the whole "ui" dict
    # to keep any other ui.* values.
    await db_module.update_org_settings(org_id, {"ui": ui})
    return await _state_for(user)


@router.put("/screens/mine")
async def set_my_screens(body: dict, user: dict = Depends(current_user)):
    _require_db()
    await db_module.update_user_settings(user["org_id"], user["id"],
                                         {"hidden_screens": _hidden_from(body)})
    return await _state_for(user)
