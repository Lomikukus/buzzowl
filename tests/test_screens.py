"""Settings › Screens: workspace and personal lists of hidden screens."""

import pytest
from fastapi import HTTPException

import routers.auth as auth
import routers.screens as router
import screens

ADMIN_A = {"id": 1, "org_id": 1, "role": "admin"}
MEMBER_A = {"id": 2, "org_id": 1, "role": "member"}
ADMIN_B = {"id": 3, "org_id": 2, "role": "admin"}


@pytest.fixture()
def store(monkeypatch):
    """Two orgs and their users, kept in dicts keyed the way the SQL is."""
    data = {"orgs": {1: {"autonomy_level": 1}, 2: {}}, "users": {}}

    async def get_org_settings(org_id):
        return dict(data["orgs"].get(org_id, {}))

    async def update_org_settings(org_id, patch):
        data["orgs"][org_id] = {**data["orgs"].get(org_id, {}), **patch}
        return data["orgs"][org_id]

    async def get_user_settings(org_id, user_id):
        return dict(data["users"].get((org_id, user_id), {}))

    async def update_user_settings(org_id, user_id, patch):
        key = (org_id, user_id)
        data["users"][key] = {**data["users"].get(key, {}), **patch}
        return data["users"][key]

    for mod in (router, auth):
        monkeypatch.setattr(mod, "DB_AVAILABLE", True)
    db = router.db_module
    monkeypatch.setattr(db, "get_org_settings", get_org_settings)
    monkeypatch.setattr(db, "update_org_settings", update_org_settings)
    monkeypatch.setattr(db, "get_user_settings", get_user_settings)
    monkeypatch.setattr(db, "update_user_settings", update_user_settings)
    return data


# -- rules ------------------------------------------------------------------

def test_fresh_workspace_gets_defaults():
    assert screens.workspace_hidden({}) == list(screens.DEFAULT_HIDDEN)
    assert screens.workspace_hidden({"ui": {}}) == list(screens.DEFAULT_HIDDEN)


def test_saved_empty_list_shows_everything():
    assert screens.workspace_hidden({"ui": {"hidden_screens": []}}) == []


def test_effective_is_union_of_workspace_and_user():
    org = {"ui": {"hidden_screens": ["ranking"]}}
    me = {"hidden_screens": ["news"]}
    assert screens.effective_hidden(org, me) == ["news", "ranking"]


def test_settings_and_clients_can_never_be_hidden():
    assert screens.clean(["settings", "clients", "news", "nope"]) == ["news"]
    assert set(screens.unknown(["settings", "clients", "nope", "news"])) == {"settings", "clients", "nope"}


def test_catalogue_keys_are_unique_and_grouped():
    keys = [s["key"] for s in screens.SCREENS]
    assert len(keys) == len(set(keys))
    assert all(s["group"] in screens.GROUPS for s in screens.SCREENS)
    assert set(screens.DEFAULT_HIDDEN) <= set(keys)


# -- endpoints --------------------------------------------------------------

async def test_member_cannot_change_workspace_list(store):
    with pytest.raises(HTTPException) as e:
        await router.set_workspace_screens({"hidden": ["news"]}, user=MEMBER_A)
    assert e.value.status_code == 403
    assert "ui" not in store["orgs"][1]


async def test_admin_saves_workspace_list_and_keeps_other_settings(store):
    store["orgs"][1]["ui"] = {"other": 1}
    out = await router.set_workspace_screens({"hidden": ["news", "ranking"]}, user=ADMIN_A)
    assert out["workspace_hidden"] == ["news", "ranking"]
    assert store["orgs"][1]["ui"] == {"other": 1, "hidden_screens": ["news", "ranking"]}
    assert store["orgs"][1]["autonomy_level"] == 1


async def test_workspace_list_is_org_scoped(store):
    await router.set_workspace_screens({"hidden": ["news"]}, user=ADMIN_A)
    assert "ui" not in store["orgs"][2]
    other = await router.get_screens(user=ADMIN_B)
    assert other["workspace_hidden"] == list(screens.DEFAULT_HIDDEN)
    assert "news" not in other["hidden"]


async def test_unknown_or_locked_keys_are_rejected(store):
    for bad in (["settings"], ["clients"], ["no-such-screen"]):
        with pytest.raises(HTTPException) as e:
            await router.set_workspace_screens({"hidden": bad}, user=ADMIN_A)
        assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        await router.set_workspace_screens({"hidden": "news"}, user=ADMIN_A)
    assert e.value.status_code == 400


async def test_reset_returns_to_defaults(store):
    await router.set_workspace_screens({"hidden": []}, user=ADMIN_A)
    assert (await router.get_screens(user=ADMIN_A))["hidden"] == []
    out = await router.set_workspace_screens({"reset": True}, user=ADMIN_A)
    assert out["workspace_hidden"] == list(screens.DEFAULT_HIDDEN)
    assert out["workspace_customised"] is False


async def test_member_hides_screens_only_for_themselves(store):
    await router.set_workspace_screens({"hidden": []}, user=ADMIN_A)
    out = await router.set_my_screens({"hidden": ["news"]}, user=MEMBER_A)
    assert out["hidden"] == ["news"] and out["can_edit_workspace"] is False
    assert store["users"] == {(1, 2): {"hidden_screens": ["news"]}}
    assert (await router.get_screens(user=ADMIN_A))["hidden"] == []


async def test_member_cannot_bring_back_a_workspace_hidden_screen(store):
    await router.set_workspace_screens({"hidden": ["ranking"]}, user=ADMIN_A)
    out = await router.set_my_screens({"hidden": []}, user=MEMBER_A)
    assert "ranking" in out["hidden"]


async def test_me_reports_effective_hidden_screens(store, monkeypatch):
    async def flags(org_id):
        return {}
    monkeypatch.setattr(auth, "_org_flags", flags)
    await router.set_workspace_screens({"hidden": ["ranking"]}, user=ADMIN_A)
    await router.set_my_screens({"hidden": ["news"]}, user=MEMBER_A)
    user = {**MEMBER_A, "username": "m", "display_name": "M", "org_name": "A", "org_slug": "a"}
    out = await auth.me(user=user)
    assert out["screens"] == {"hidden": ["news", "ranking"], "mine": ["news"]}
