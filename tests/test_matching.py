"""The match is written from what is on file (retrieval), the client profile
comes from the reports, people sign in with an email, and the Telegram bot
token is set in Settings."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

import matching
import notifications
import routers.agents as agents
import routers.auth as auth
import routers.knowledge as knowledge

TURBONOMIC = {
    "name": "IBM Turbonomic", "category": "SaaS",
    "description": "Application resource management that cuts cloud cost and automates Kubernetes scaling.",
    "key_features": ["FinOps cost optimisation", "Kubernetes rightsizing"],
    "target_customer": "Enterprises with large hybrid cloud estates",
}


# -- retrieval ---------------------------------------------------------------

def test_product_terms_describe_the_product_not_the_seller():
    terms = matching.product_terms(TURBONOMIC, seller_words=("ibm",))
    assert "turbonomic" in terms and "kubernetes" in terms and "cost" in terms
    assert "ibm" not in terms                   # the seller's brand is in no client document
    assert "the" not in terms and "that" not in terms
    assert len(terms) == len(set(terms)) <= 28


def test_or_tsquery_is_built_from_plain_words_only():
    assert matching.or_tsquery(["cloud", "cost", "cloud"]) == "cloud | cost"
    # nothing a product description contains can become a tsquery operator
    assert matching.or_tsquery(["a&b", "x:*", "!not", "(paren)", "ok"]) == "not | paren"
    assert matching.or_tsquery([]) == ""


def _doc(i, kind="finding", url="https://example.com/a"):
    return {"id": i, "type": kind, "title": f"Doc {i}", "content": f"Body of document {i}. " * 5,
            "source_url": url, "metadata": {}, "created_at": "2026-11-20T10:00:00+00:00"}


def test_evidence_lists_each_document_once_and_says_what_was_found_per_product():
    products = [{"name": "Turbonomic"}, {"name": "Instana"}, {"name": "Concert"}]
    per_product = {"Turbonomic": [_doc(1), _doc(2)], "Instana": [_doc(2), _doc(3)], "Concert": []}
    reports = [dict(_doc(90, "research"), content="## Summary\nACME makes anvils."),
               dict(_doc(91, "osint"), content="## Newest news\n- 2026-11-28 ACME bought a forge.")]
    out = matching.format_evidence("ACME", products, reports, per_product, recent=[_doc(3), _doc(4, "signal")])

    text = out["text"]
    assert out["evidence_count"] == 4 and out["report_count"] == 2
    assert text.count("Doc 2\n") == 1                      # shared by two products, printed once
    assert "GENERAL SUMMARY of ACME" in text and "NEWEST NEWS of ACME" in text
    assert "- Turbonomic: E1, E2" in text and "- Instana: E2, E3" in text   # E2 is cited by both
    assert "- Concert: nothing on file matched this product" in text
    assert "Source: https://example.com/a" in text
    assert set(out["doc_ids"]) == {1, 2, 3, 4, 90, 91}


def test_evidence_is_capped_and_no_product_is_starved():
    products = [{"name": f"P{i}"} for i in range(12)]
    per_product = {p["name"]: [_doc(100 * i + k) for k in range(5)] for i, p in enumerate(products)}
    out = matching.format_evidence("ACME", products, [], per_product, recent=[])
    assert out["evidence_count"] == matching.MAX_EVIDENCE
    for p in products:                                      # every product got its best hit in
        assert f"- {p['name']}: E" in out["text"]


def test_build_match_evidence_searches_per_product_inside_one_client():
    db = AsyncMock()
    db.latest_client_docs.return_value = [dict(_doc(90, "research"), content="summary")]
    db.embed_text.return_value = []                         # install without an embeddings key
    db.search_client_evidence.return_value = [_doc(1)]
    db.recent_client_docs.return_value = []
    out = asyncio.run(matching.build_match_evidence(
        db, 7, {"id": 5, "name": "ACME"}, [TURBONOMIC], seller_words=("ibm",)))

    args = db.search_client_evidence.await_args.args
    assert args[0] == 7 and args[1] == 5                   # org AND client: never another tenant or client
    assert "kubernetes" in args[2] and "ibm" not in args[2]
    assert args[3] is None                                  # full-text only without embeddings
    assert out["evidence_count"] == 1 and out["report_count"] == 1


def test_match_task_uses_todays_date_in_the_title_and_forbids_research():
    task = agents._MATCH_SYNTHESIS_TEMPLATE.format(
        client_name="ACME", product_list="- X", evidence="[E1] …", hiring_signals="", today_date="2026-12-01")
    assert "title='Match: ACME — 2026-12-01'" in task
    assert "{today_date}" not in task                       # the old template left this for the model to guess
    assert "no web access" in task and "search_kb(query, client='ACME')" in task


def test_auto_match_no_longer_starts_web_research():
    # the name older callers import still exists, and is the retrieval-based match
    assert agents._maybe_trigger_pain_point_research is agents._maybe_match_from_knowledge


def test_fire_match_returns_none_when_nothing_is_on_file():
    empty = {"text": "", "evidence_count": 0, "report_count": 0, "doc_ids": []}
    with (
        patch.object(agents.db_module, "get_client", AsyncMock(return_value={"id": 5, "name": "ACME"})),
        patch.object(agents, "build_match_task", AsyncMock(return_value=("task", empty))),
        patch.object(agents.db_module, "create_agent_run", AsyncMock()) as create_run,
    ):
        assert asyncio.run(agents.fire_match_from_knowledge(1, "ACME")) is None
    create_run.assert_not_awaited()


# -- client profile from the reports -------------------------------------------

REPORT = ("## Summary\nACME GmbH is an industrial manufacturer based in Stuttgart, Germany. "
          "CEO Anna Weber leads the company; Tobias Brandt is CIO and owns technology purchasing.")


def test_profile_keeps_only_people_the_text_names():
    raw = ('```json\n{"industry": "Manufacturing", "website": "https://acme.example", "hq": "Stuttgart, Germany", '
           '"employees": null, "people": [{"name": "Anna Weber", "role": "CEO"}, '
           '{"name": "Tobias  Brandt", "role": "CIO"}, {"name": "Max Erfunden", "role": "CFO"}, '
           '{"name": "CEO", "role": ""}]}\n```')
    profile = agents.parse_client_profile(raw, REPORT)
    assert profile["industry"] == "Manufacturing" and profile["hq"] == "Stuttgart, Germany"
    assert "employees" not in profile
    assert [p["name"] for p in profile["people"]] == ["Anna Weber", "Tobias Brandt"]   # the invented CFO is dropped


def test_profile_survives_a_reply_that_is_not_json():
    assert agents.parse_client_profile("I could not find anything.", REPORT) == {"people": []}
    assert agents.parse_client_profile('{"website": "acme.example"}', REPORT) == {"people": []}


def test_profile_fills_empty_fields_and_adds_unknown_people_without_a_meeting():
    client = {"id": 5, "name": "ACME GmbH", "metadata": {"industry": "Steel"}}   # industry set by the user
    raw = ('{"industry": "Manufacturing", "hq": "Stuttgart, Germany", '
           '"people": [{"name": "Anna Weber", "role": "CEO"}, {"name": "Tobias Brandt", "role": "CIO"}]}')
    known = {"anna weber": {"id": 1}}
    with (
        patch("routers.pipeline._call_pipeline_brain", return_value=raw),
        patch.object(agents.llm, "ensure_org_overlay", AsyncMock()),
        patch.object(agents.db_module, "update_client_metadata", AsyncMock()) as update,
        patch.object(agents.db_module, "get_contact", AsyncMock(side_effect=lambda org, n: known.get(n.lower()))),
        patch.object(agents.db_module, "upsert_contact", AsyncMock(return_value=2)) as upsert,
    ):
        result = asyncio.run(agents._fill_client_profile(
            1, client, [{"id": 90, "type": "research", "content": REPORT}]))

    assert update.await_args.args == (1, "ACME GmbH", {"hq": "Stuttgart, Germany"})   # the user's industry stays
    upsert.assert_awaited_once()
    kwargs = upsert.await_args.kwargs
    assert kwargs["name"] == "Tobias Brandt" and kwargs["client_id"] == 5 and kwargs["meeting"] is False
    assert kwargs["metadata"]["role"] == "CIO" and kwargs["metadata"]["source"] == "research"
    assert result == {"fields": ["hq"], "contacts_added": 1}


# -- mail drafts name the seller's company ---------------------------------------

def test_mail_draft_names_the_sellers_company_instead_of_a_placeholder():
    rule = knowledge._mail_sender_rule("IBM")
    assert "works for IBM" in rule and 'Never write "[Company]"' in rule
    assert knowledge._fill_sender_company("Ich bin von [Company] und betreue…", "IBM") == "Ich bin von IBM und betreue…"
    # no seller company on file: the placeholder goes, together with its preposition
    assert knowledge._fill_sender_company("I work at [Company] and help teams.", "") == "I work and help teams."
    assert "without naming a company" in knowledge._mail_sender_rule("")


# -- sign in with an email -------------------------------------------------------

def test_clean_email_lowercases_and_rejects_non_addresses():
    assert auth.clean_email("  Anna.Weber@IBM.com ") == "anna.weber@ibm.com"
    assert auth.clean_email("") is None and auth.clean_email(None) is None
    for bad in ("anna", "anna@", "@ibm.com", "anna weber@ibm.com", "anna@ibm"):
        with pytest.raises(HTTPException) as exc:
            auth.clean_email(bad)
        assert exc.value.status_code == 400


@pytest.mark.parametrize("email,expected", [
    ("anna@ibm.com", True), ("anna@de.ibm.com", True), ("ANNA@IBM.COM", True),
    ("anna@notibm.com", False), ("anna@ibm.com.evil.example", False),
    ("ibm.com@gmail.com", False), ("", False), (None, False),
])
def test_only_ibm_addresses_get_the_thanks_bar(email, expected):
    assert auth.is_ibm_email(email) is expected


def test_login_finds_the_account_by_email_or_username():
    by_email = {"id": 1, "username": "anna", "password_hash": "h1"}
    by_name = {"id": 2, "username": "anna@ibm.com", "password_hash": "h2"}
    with (
        patch.object(auth.db_module, "get_users_by_email", AsyncMock(return_value=[by_email])),
        patch.object(auth.db_module, "get_user_by_username", AsyncMock(return_value=by_name)),
    ):
        found = asyncio.run(auth._login_candidates(1, "anna@ibm.com"))
    # both stay candidates: taking a colleague's username as your email locks nobody out
    assert [u["id"] for u in found] == [1, 2]


def test_an_email_shared_by_two_accounts_signs_in_to_neither():
    with (
        patch.object(auth.db_module, "get_users_by_email", AsyncMock(return_value=[{"id": 1}, {"id": 2}])),
        patch.object(auth.db_module, "get_user_by_username", AsyncMock(return_value=None)),
    ):
        assert asyncio.run(auth._login_candidates(1, "shared@ibm.com")) == []


def test_username_is_derived_from_the_email_and_made_unique():
    taken = {"anna-weber", "anna-weber-2"}
    with patch.object(auth.db_module, "get_user_by_username",
                      AsyncMock(side_effect=lambda org, name: {"id": 1} if name in taken else None)):
        assert asyncio.run(auth._username_for(1, "Anna.Weber@ibm.com")) == "anna-weber-3"


# -- Telegram bot token in Settings ----------------------------------------------

def test_bot_token_shape():
    assert notifications.looks_like_bot_token("123456789:AAHk3-abcdefghijklmnopqrstuvwxyz_0123")
    for bad in ("", "abc", "123456789:short", "123456789 AAHk3abcdefghijklmnopqrstuvwxyz0123", "sk-or-v1-abcdef"):
        assert not notifications.looks_like_bot_token(bad)


def test_env_token_wins_over_the_one_saved_in_settings(monkeypatch):
    monkeypatch.setitem(notifications._stored, "token", "111111:stored")
    monkeypatch.delenv("TELEGRAMBOT", raising=False)
    assert notifications._token() == "111111:stored" and notifications.token_source() == "settings"
    monkeypatch.setenv("TELEGRAMBOT", "222222:env")
    assert notifications._token() == "222222:env" and notifications.token_source() == "env"


def test_stored_token_counts_only_on_a_single_workspace_install(monkeypatch):
    import plans
    monkeypatch.delenv("TELEGRAMBOT", raising=False)
    monkeypatch.setenv("BUZZOWL_SECRET_KEY", "test-secret-key")
    enc = plans.encrypt_secret("123456789:AAHk3-abcdefghijklmnopqrstuvwxyz_0123")
    assert enc.startswith("enc:") and "AAHk3" not in enc     # never stored in the clear
    db = AsyncMock()
    db.get_org_settings.return_value = {"telegram": {"bot_token": enc}}
    monkeypatch.setattr(notifications, "_db", lambda: db)
    monkeypatch.setitem(notifications._stored, "token", "")

    db.list_orgs.return_value = [{"id": 1}]
    asyncio.run(notifications.refresh_stored_token())
    assert notifications._token().startswith("123456789:")

    db.list_orgs.return_value = [{"id": 1}, {"id": 2}]       # a second workspace: one bot cannot serve both
    asyncio.run(notifications.refresh_stored_token())
    assert notifications._token() == ""
