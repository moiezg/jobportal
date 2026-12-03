import json
import re

import httpx
import pytest

from app import bullet_tailor as bt
from app import candidate, db
from app.ats_score import ats_check
from app.llm import Provider
from app.local_tailor import JobLens, tailor_local
from app.tailor import TailorError, verify_against_master

from .test_app import post

PROFILE = {
    "name": "Asha Rao", "headline": "Senior Backend Engineer", "contact": ["asha@example.com", "+91 98765 43210"],
    "summary": "Backend engineer with 9+ years in payments. Builds Java services. Mentors engineers.",
    "skills": [{"category": "Data", "items": ["Kafka", "PostgreSQL", "Redis"]},
               {"category": "Languages", "items": ["Java", "SQL"]}],
    "experience": [
        {"title": "Senior Engineer", "company": "PayCo", "dates": "2024-2026",
         "bullets": ["Built payment APIs in Java handling 2M requests per day.",
                     "Ran Kafka consumers for settlement across 3 services."],
         "extra": ["Used Redis for idempotency keys on payment APIs."]},
        {"title": "Engineer", "company": "ShopFast", "dates": "2022-2024",
         "bullets": ["Developed order services in Java with PostgreSQL."]},
        {"title": "Engineer", "company": "LendCo", "dates": "2021-2022",
         "bullets": ["Designed loan ledger APIs with PostgreSQL."]},
        {"title": "Engineer", "company": "FinCo", "dates": "2019-2021",
         "bullets": ["Cut p99 latency by 35% with query tuning on PostgreSQL."]},
        {"title": "Developer", "company": "OldCorp", "dates": "2015-2019",
         "bullets": ["Maintained Java batch jobs."]},
    ],
    "education": [{"degree": "B.Tech", "institution": "Example University"}],
}
JOB_TITLE = "Senior Backend Engineer"
JOB_TEXT = "Requirements: Java, event streaming, caching, PostgreSQL. You will build payment services."


def prov(name, label=None):
    return Provider(name, label or name.title(), f"{name}-model", "k", f"https://{name}.test/v1", "")


def reply(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"text": text})}}],
                                     "usage": {"prompt_tokens": 50, "completion_tokens": 20}})


def original_of(req):
    user = json.loads(req.content)["messages"][1]["content"]
    m = re.search(r"^(?:ORIGINAL|SUMMARY): (.+)$", user, re.M)
    return m.group(1), user


def good_rewrite(original):
    return "Engineered " + original[0].lower() + original[1:]


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def run(handler, providers=None, **kw):
    return bt.tailor_bullets(PROFILE, providers or [prov("groq")], client(handler), JOB_TITLE, JOB_TEXT,
                             ["IN"], "", candidate.profile_text(PROFILE), **kw)


def test_selection_is_deterministic_and_model_free():
    a, _, _ = tailor_local(PROFILE, JOB_TITLE, JOB_TEXT, ["IN"])
    b, _, _ = tailor_local(PROFILE, JOB_TITLE, JOB_TEXT, ["IN"])
    assert a == b
    lens = JobLens(JOB_TITLE, JOB_TEXT)
    t1 = bt.plan_tasks(a, PROFILE, lens, JOB_TITLE, JOB_TEXT)
    t2 = bt.plan_tasks(b, PROFILE, lens, JOB_TITLE, JOB_TEXT)
    assert [(t.kind, t.role, t.idx, t.original) for t in t1] == [(t.kind, t.role, t.idx, t.original) for t in t2]
    assert {t.company for t in t1 if t.kind == "bullet"} == {"PayCo", "ShopFast", "LendCo", "FinCo"}   # 4 recent roles
    assert any(t.kind == "summary" for t in t1)


def test_each_request_carries_only_its_roles_facts():
    seen = []

    def handler(req):
        original, user = original_of(req)
        seen.append(user)
        return reply(good_rewrite(original))

    run(handler)
    for user in seen:
        if "ORIGINAL: Developed order services" in user:
            assert "payment APIs" not in user and "Kafka consumers" not in user and "ledger" not in user
        if "ORIGINAL: Built payment APIs" in user:
            assert "idempotency keys" in user                       # that role's own extra fact
            assert "order services" not in user and "loan ledger" not in user


def test_fabricated_rewrite_is_retried_then_reverted():
    calls = []

    def handler(req):
        original, user = original_of(req)
        calls.append(original)
        if original.startswith("Ran Kafka"):
            return reply("Ran Kafka consumers for settlement across 3 services at Globex, cutting costs 40%.")
        return reply(good_rewrite(original))

    result, _ = run(handler)
    payco = next(e for e in result.resume["experience"] if e["company"] == "PayCo")
    assert "Ran Kafka consumers for settlement across 3 services." in payco["bullets"]
    assert calls.count("Ran Kafka consumers for settlement across 3 services.") == 2     # first try + one retry
    assert any("kept the original after a fact check" in c for c in result.changes)


def test_dropped_number_is_rejected():
    t = bt.Task("bullet", 0, 0, "Built payment APIs handling 2M requests per day.", "Java", "Java", ["2M"], [])
    assert any("dropped the number 2M" in p for p in bt.check(t, "Built Java payment APIs at scale.", t.original))
    assert bt.check(t, "Built Java payment APIs handling 2M requests per day.", bt._source(t, "Java")) == []
    assert "much longer than the original" in bt.check(t, t.original + " word" * 60, t.original)


def test_429_on_one_provider_moves_work_to_another():
    def handler(req):
        if req.url.host == "gemini.test":
            return httpx.Response(429, json={"error": "quota"})
        original, _ = original_of(req)
        return reply(good_rewrite(original))

    result, problems = run(handler, [prov("gemini"), prov("groq")])
    assert result.rewritten >= 5 and "Groq" in result.model and "Gemini" not in result.model
    assert any(p.startswith("Gemini: HTTP 429") for p in problems)


def test_timeout_keeps_the_original_and_all_failures_raise():
    def handler(req):
        original, _ = original_of(req)
        if original.startswith("Designed loan"):
            raise httpx.ReadTimeout("slow")
        return reply(good_rewrite(original))

    result, _ = run(handler)
    lend = next(e for e in result.resume["experience"] if e["company"] == "LendCo")
    assert lend["bullets"] == ["Designed loan ledger APIs with PostgreSQL."]
    assert any("LendCo: kept the original (no provider answered)" in c for c in result.changes)

    with pytest.raises(TailorError, match="Every AI provider failed"):
        run(lambda req: httpx.Response(401, json={"error": "bad key"}))


def test_older_roles_keep_original_bullets():
    def handler(req):
        original, _ = original_of(req)
        return reply(good_rewrite(original))

    result, _ = run(handler)
    old = next(e for e in result.resume["experience"] if e["company"] == "OldCorp")
    assert old["bullets"] == ["Maintained Java batch jobs."]
    recent = next(e for e in result.resume["experience"] if e["company"] == "ShopFast")
    assert recent["bullets"][0].startswith("Engineered")
    assert result.model.startswith("Per-bullet: Groq") and result.requirements


def test_synonyms_scoring_ats_and_skill_label():
    lens = JobLens(JOB_TITLE, "We need event streaming and caching experience.")
    assert lens.score("Ran Kafka consumers for settlement.") > lens.score("Maintained batch jobs.")
    ats = ats_check({"skills": [{"category": "Data", "items": ["Redis"]}], "experience": []},
                    JOB_TITLE, "We need caching experience.", "Redis")
    assert "Caching" in ats["not_shown"] and any("Caching (Redis)" in f for f in ats["fixes"])
    r, changes, _ = tailor_local(PROFILE, JOB_TITLE, "We need caching experience with Java.")
    items = [i for g in r["skills"] for i in g["items"]]
    assert "Caching (Redis)" in items and "Caching" not in items
    assert any("Caching (Redis)" in c for c in changes)
    master = candidate.profile_text(PROFILE)
    assert verify_against_master(master, {"skills": [{"category": "Data", "items": ["Caching (Redis)"]}]}) == []
    assert verify_against_master(master, {"skills": [{"category": "Data", "items": ["Caching (Memcached)"]}]})


def test_tailor_job_uses_the_per_bullet_pipeline(authed, app, settings, monkeypatch):
    from app.models import Job, Profile
    from app.pipeline import classify
    monkeypatch.setattr("app.main.build_pdf", lambda resume, *a: (b"%PDF fake", 2))
    monkeypatch.setitem(settings.llm, "groq", {"key": "g", "model": "groq-model", "base_url": ""})
    db.init_db(settings)
    with db.session(settings) as conn:
        db.save_job(conn, classify(Job(source="ashby", external_id="1", title=JOB_TITLE, company="Acme",
                                       url="https://x.test/1", location="Bengaluru, India", countries="IN",
                                       work_mode="hybrid", description=JOB_TEXT), Profile(), None))
        db.set_setting(conn, candidate.PROFILE_KEY, candidate.normalize_profile(PROFILE))

    def handler(req):
        original, _ = original_of(req)
        return reply(good_rewrite(original))

    app.state.llm_http_factory = lambda: client(handler)
    loc = post(authed, "/jobs/1/tailor", page="/jobs/1").headers["location"]
    assert loc.startswith("/tailored/")
    with db.session(settings) as conn:
        row = conn.execute("SELECT * FROM tailored").fetchone()
    resume, notes = json.loads(row["resume_json"]), json.loads(row["notes_json"])
    assert row["model"].startswith("Per-bullet: Groq")
    by = {e["company"]: e["bullets"] for e in resume["experience"]}
    assert by["PayCo"][0].startswith("Engineered") and by["OldCorp"] == ["Maintained Java batch jobs."]
    assert any("rewritten to show" in c for c in notes["changes"]) and notes["requirements"]
    assert "_scores" not in json.dumps(resume) and "_ats_keywords" not in json.dumps(resume)

    monkeypatch.setenv("TAILOR_MODE", "whole")             # the whole-resume path is still available
    calls = []

    def whole(req):
        calls.append(json.loads(req.content))
        from .conftest import TAILORED
        call = {"type": "function", "function": {"name": "submit_tailored_resume", "arguments": json.dumps(TAILORED)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

    app.state.llm_http_factory = lambda: client(whole)
    monkeypatch.setattr("app.main.chain", lambda s: [Provider("groq", "Groq", "groq-model", "g",
                                                               "https://groq.test/v1", "")])
    post(authed, "/jobs/1/tailor", page="/jobs/1")
    assert calls and "tools" in calls[0]
