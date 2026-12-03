"""A provider that fails midway hands its finished, fact-checked parts to the next one (whole-resume mode)."""
import copy
import json
from types import SimpleNamespace

import httpx
import pytest

from app.llm import Provider
from app.tailor import TailorError, parse_partial, tailor_with_fallback, write_cover_letter

from .conftest import MASTER, TAILORED
from .test_app import post
from .test_llm_fallback import http_for, prov, tool_reply

SHOPFAST = TAILORED["experience"][1]
PAYCO = TAILORED["experience"][0]


def cut_reply(payload, marker, extra=12):
    """A tool call whose JSON arguments stop a little after `marker` (finish_reason=length)."""
    text = json.dumps(payload)
    raw = text[:text.index(marker) + extra]
    call = {"type": "function", "function": {"name": "submit_tailored_resume", "arguments": raw}}
    return {"choices": [{"finish_reason": "length", "message": {"role": "assistant", "tool_calls": [call]}}]}


def bodies_by_host():
    seen: dict[str, list[dict]] = {}

    def record(req):
        body = json.loads(req.content)
        seen.setdefault(req.url.host, []).append(body)
        return body
    return seen, record


def test_parse_partial_reports_where_it_stopped():
    raw = json.dumps(TAILORED)
    payload, path = parse_partial(raw[:raw.index("Developed order") + 5])
    assert path[:2] == ["experience", 1] and payload["summary"] == TAILORED["summary"]
    assert payload["experience"][0] == PAYCO
    assert parse_partial(raw) == (TAILORED, None)
    assert parse_partial('{"name": "Asha", "skil') == ({"name": "Asha"}, [])
    assert parse_partial("no json here") == (None, None)


def test_cut_off_provider_hands_only_missing_parts_to_the_next():
    seen, record = bodies_by_host()
    rest = {"summary": "Something else entirely.",            # not asked for: must not replace the finished one
            "experience": [PAYCO, SHOPFAST], "education": TAILORED["education"],
            "changes_made": ["Kept education short"], "gaps": []}

    def handler(req):
        record(req)
        if req.url.host == "gemini.test":
            return httpx.Response(200, json=cut_reply(TAILORED, "Developed order"))
        return httpx.Response(200, json=tool_reply(rest))

    res, failures = tailor_with_fallback([prov("gemini", "Gemini"), prov("groq", "Groq")], None,
                                         http_for(handler), MASTER, "Backend", "Acme", "Java")
    assert len(seen["gemini.test"]) == 2                      # a cut-off model gets one shorter follow-up
    assert "HANDOVER" in seen["gemini.test"][1]["messages"][1]["content"]
    second = seen["groq.test"][0]
    user = second["messages"][1]["content"]
    assert "HANDOVER" in user and "finished: Senior Software Engineer at PayCo" in user
    required = second["tool_choice"] and second["tools"][0]["function"]["parameters"]["required"]
    assert "experience" in required and "name" not in required and "summary" not in required

    assert [r["company"] for r in res.resume["experience"]] == ["PayCo", "ShopFast"]
    assert res.resume["summary"] == TAILORED["summary"] and res.resume["name"] == "Asha Rao"
    assert res.resume["education"][0]["institution"] == "NIT Surathkal" and not res.warnings
    assert res.changes[0] == "Written by Gemini (gemini-model): name, headline, contact, summary, skills, PayCo role"
    assert res.changes[1].startswith("Written by Groq (groq-model): ShopFast role, education")
    assert res.model == "Gemini (gemini-model) + Groq (groq-model)"
    assert failures[0].startswith("Gemini: ran out of space before finishing; kept name")


def test_salvaged_part_that_fails_the_fact_check_is_redone():
    seen, record = bodies_by_host()
    invented = copy.deepcopy(TAILORED)
    invented["experience"][0]["bullets"].append("Ran Kubernetes clusters for 40 teams.")

    def handler(req):
        record(req)
        if req.url.host == "gemini.test":
            return httpx.Response(200, json=cut_reply(invented, "NIT Surathkal", 3))
        return httpx.Response(200, json=tool_reply({"experience": [PAYCO], "education": TAILORED["education"],
                                                    "changes_made": [], "gaps": []}))

    res, failures = tailor_with_fallback([prov("gemini", "Gemini"), prov("groq", "Groq")], None,
                                         http_for(handler), MASTER, "Backend", "Acme", "Java")
    assert "redoing PayCo role (failed the fact check)" in failures[0]
    assert "finished: Software Engineer at ShopFast" in seen["groq.test"][0]["messages"][1]["content"]
    payco = next(r for r in res.resume["experience"] if r["company"] == "PayCo")
    assert payco["bullets"] == PAYCO["bullets"] and not res.warnings      # the clean rewrite replaced it
    assert "Written by Groq (groq-model): PayCo role, education" in res.changes


def test_quota_failure_with_nothing_usable_starts_fresh():
    seen, record = bodies_by_host()

    def handler(req):
        record(req)
        if req.url.host == "gemini.test":
            return httpx.Response(200, json=tool_reply({"name": "x", "experience": []}))   # junk, not salvaged
        if req.url.host == "openai.test":
            return httpx.Response(429, json={})
        return httpx.Response(200, json=tool_reply(TAILORED))

    res, failures = tailor_with_fallback([prov("gemini", "Gemini"), prov("openai", "ChatGPT"), prov("groq", "Groq")],
                                         None, http_for(handler), MASTER, "t", "c", "d")
    assert "HANDOVER" not in seen["groq.test"][0]["messages"][1]["content"]
    assert res.model == "Groq (groq-model)" and not any(c.startswith("Written by") for c in res.changes)


class CutClaude:
    """Fake Anthropic client: stops at max_tokens on the first call, then answers what it is given."""

    def __init__(self, first, then=None):
        self.calls, self.first, self.then = [], first, then
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1 or self.then is None:
            block = SimpleNamespace(type="tool_use", input=copy.deepcopy(self.first))
            return SimpleNamespace(content=[block], stop_reason="max_tokens", usage=None)
        block = SimpleNamespace(type="tool_use", input=copy.deepcopy(self.then))
        return SimpleNamespace(content=[block], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))


PARTIAL_CLAUDE = {k: TAILORED[k] for k in ("name", "headline", "contact", "summary", "skills")}
PARTIAL_CLAUDE["experience"] = [PAYCO, {"title": "Software Engineer", "company": "ShopFast", "dates": "2017"}]


def test_anthropic_only_chain_continues_with_the_same_key():
    fake = CutClaude(PARTIAL_CLAUDE, {"experience": [SHOPFAST], "education": TAILORED["education"],
                                      "changes_made": [], "gaps": []})
    providers = [Provider("anthropic", "Claude", "claude-sonnet-5-5", "k", "", "")]
    res, failures = tailor_with_fallback(providers, lambda key: fake, http_for(lambda r: None),
                                         MASTER, "t", "c", "d")
    assert len(fake.calls) == 2
    second = fake.calls[1]
    assert "HANDOVER" in second["messages"][0]["content"]
    assert "skills" not in second["tools"][0]["input_schema"]["required"]
    assert [r["company"] for r in res.resume["experience"]] == ["PayCo", "ShopFast"]   # unsure last role redone
    assert res.model == "Claude (claude-sonnet-5-5)"
    assert res.changes[0].startswith("Written by Claude (claude-sonnet-5-5): name, headline")
    assert len(failures) == 1 and "kept" in failures[0]


def test_all_providers_fail_after_a_cut_off_falls_back_to_the_local_engine(authed, app, settings, monkeypatch):
    from .test_local_tailor import save_profile, seed_job

    monkeypatch.setenv("TAILOR_MODE", "whole")
    monkeypatch.setattr("app.main.build_pdf", lambda r: (b"%PDF", 2))
    monkeypatch.setitem(settings.llm, "groq", {"key": "g", "model": "free-model", "base_url": ""})
    fake = CutClaude(PARTIAL_CLAUDE)                            # cut off twice
    app.state.llm_factory = lambda key: fake
    app.state.llm_http_factory = lambda: http_for(lambda req: httpx.Response(429, json={}))
    seed_job(settings)
    save_profile(authed)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    r = post(authed, "/jobs/1/tailor", {}, page="/jobs/1")
    assert r.status_code == 303 and r.headers["location"].startswith("/tailored/")
    assert len(fake.calls) == 2
    from app import db
    with db.session(settings) as conn:
        row = conn.execute("SELECT * FROM tailored ORDER BY id DESC").fetchone()
    notes = json.loads(row["notes_json"])
    assert row["model"] == "Local engine (no AI)"
    assert "Every AI provider failed" in notes["fallbacks"][0] and "Groq: HTTP 429" in notes["fallbacks"][0]


def test_all_fail_raises_like_before():
    def handler(req):
        if req.url.host == "gemini.test":
            return httpx.Response(200, json=cut_reply(TAILORED, "Developed order"))
        return httpx.Response(503, json={})

    with pytest.raises(TailorError, match="Every AI provider failed") as err:
        tailor_with_fallback([prov("gemini", "Gemini"), prov("groq", "Groq")], None, http_for(handler),
                             MASTER, "t", "c", "d")
    assert "kept" in str(err.value) and "Groq: HTTP 503" in str(err.value)


def test_cover_letter_continues_after_finished_paragraphs():
    letter = {"greeting": "Dear Hiring Team at Acme,",
              "paragraphs": ["I built payment APIs in Java and Spring Boot handling 2M requests per day.",
                             "I reduced p99 latency by 35% by introducing Redis caching.",
                             "I developed order services in Java with PostgreSQL and Kafka."],
              "closing": "Kind regards,"}
    text = json.dumps(letter)
    raw = text[:text.index("I developed") + 8]
    cut = {"choices": [{"finish_reason": "length", "message": {"tool_calls": [
        {"type": "function", "function": {"name": "submit_cover_letter", "arguments": raw}}]}}]}
    seen, record = bodies_by_host()

    def handler(req):
        record(req)
        if req.url.host == "gemini.test":
            return httpx.Response(200, json=cut)
        rest = {"paragraphs": [letter["paragraphs"][2]], "closing": "Kind regards,"}
        call = {"type": "function", "function": {"name": "submit_cover_letter", "arguments": json.dumps(rest)}}
        return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls",
                                                      "message": {"tool_calls": [call]}}]})

    res, failures = write_cover_letter([prov("gemini", "Gemini"), prov("groq", "Groq")], None, http_for(handler),
                                       MASTER, "Backend Engineer", "Acme", "Java")
    assert res.resume["paragraphs"] == letter["paragraphs"] and res.resume["greeting"] == letter["greeting"]
    assert "return only the paragraphs that follow" in seen["groq.test"][0]["messages"][1]["content"]
    assert res.changes[0] == "Written by Gemini (gemini-model): greeting, paragraph 1, paragraph 2"
    assert res.changes[1] == "Written by Groq (groq-model): paragraph 3, closing"
    assert "kept greeting, paragraph 1, paragraph 2" in failures[0]
