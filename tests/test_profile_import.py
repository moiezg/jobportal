import json

import httpx

from app import candidate, db
from app.tailor import PROFILE_TOOL, import_profile, import_prompt
from app.llm import Provider

from .conftest import MASTER, TAILORED, FakeClient
from .test_app import post

PROFILE = {k: v for k, v in TAILORED.items() if k not in ("changes_made", "gaps")}


def test_import_prompt_has_tool_and_plain_json_forms():
    p = import_prompt("Asha Rao\nSenior Engineer, PayCo")
    assert p.tool is PROFILE_TOOL and "<resume>\nAsha Rao" in p.user
    assert "submit_profile tool" in p.system and "submit_profile tool" not in p.json_system
    assert '"experience"' in p.json_system and "changes_made" not in p.json_system


def test_import_works_through_openai_compatible_json_fallback():
    def handler(req):
        body = json.loads(req.content)
        if "tools" in body:
            return httpx.Response(400, json={"error": {"message": "tools not supported"}})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": json.dumps(PROFILE)}}]})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    res, failures = import_profile([Provider("groq", "Groq", "m", "k", "https://groq.test/v1", "")],
                                   None, http, MASTER)
    assert res.resume["name"] == "Asha Rao" and res.model == "Groq (m)" and failures == []


def test_fill_from_resume_creates_draft_then_save_or_discard(authed, app, settings):
    page = authed.get("/me").text
    assert "paste your resume on the" in page and "/me/import" not in page

    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    invented = json.loads(json.dumps(PROFILE))
    invented["experience"][0]["bullets"].append("Led a team of 40 engineers at Globex")
    fake = FakeClient(invented)
    app.state.llm_factory = lambda key: fake

    assert "Fill from my master resume" in authed.get("/me").text
    r = post(authed, "/me/import", {}, page="/me")
    assert r.status_code == 303
    call = fake.calls[0]
    assert call["tool_choice"]["name"] == "submit_profile" and "<resume>" in call["messages"][0]["content"]

    page = authed.get("/me").text
    assert "Review the imported draft" in page and 'value="PayCo"' in page
    assert "Globex" in page                       # flagged in the warnings box
    with db.session(settings) as conn:
        assert candidate.load_profile(conn) == {}            # nothing saved yet
        assert candidate.tailoring_inputs(conn)[2] == "resume"

    post(authed, "/me/draft/discard", {}, page="/me")
    page = authed.get("/me").text
    assert "Review the imported draft" not in page and 'value="PayCo"' not in page

    post(authed, "/me/import", {}, page="/me")
    form = candidate.profile_to_form(candidate.normalize_profile(invented))
    post(authed, "/me", form, page="/me")
    with db.session(settings) as conn:
        assert candidate.load_profile(conn)["experience"][0]["company"] == "PayCo"
        assert db.get_setting(conn, candidate.DRAFT_KEY) is None
        assert candidate.tailoring_inputs(conn)[2] == "profile"


def test_import_daily_limit_and_failures(authed, app, settings):
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")

    class Down(Exception):
        status_code = 503

    def factory(key):
        raise Down()

    app.state.llm_factory = factory
    post(authed, "/me/import", {}, page="/me")
    page = authed.get("/me").text
    assert "Every AI provider failed" in page and "Claude: HTTP 503" in page
    for _ in range(candidate.IMPORTS_PER_DAY - 1):
        post(authed, "/me/import", {}, page="/me")
    post(authed, "/me/import", {}, page="/me")
    assert f"{candidate.IMPORTS_PER_DAY} times a day" in authed.get("/me").text
    assert authed.post("/me/import", data={}).status_code == 403          # CSRF
