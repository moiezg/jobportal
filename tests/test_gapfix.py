import json

from app import db, gapfix
from app.diffview import role_diffs

from .conftest import TAILORED, FakeClient
from .test_app import post, seed
from .test_candidate import PROFILE_FORM

TITLE = "Senior Backend Engineer"
POSTING = ("Requirements: Java, Spring Boot and Kafka event streaming. Experience with Redis caching. "
           "Knowledge of Kubernetes. Go is a plus.")
PROFILE = {
    "name": "A", "summary": "Backend engineer with years in Java payment systems and distributed services.",
    "skills": [{"category": "Languages", "items": ["Java"]}],
    "experience": [
        {"title": "Senior Engineer", "company": "PayCo", "dates": "2021-2025", "bullets": [
            "Built payment APIs in Java handling 2M requests per day.",
            "Wrote internal runbooks for the on-call rotation.",
            "Cut p99 latency by 35% by tuning queries."],
         "extra": ["Ran Kafka consumers for the settlement ledger with exactly-once delivery."]},
        {"title": "Engineer", "company": "Hidden Ltd", "dates": "2015", "hide": True,
         "bullets": ["Used Kubernetes in production."]}]}
FACTS = ("Java Spring Boot Redis Kafka\nRan Kafka consumers for the settlement ledger with exactly-once delivery.\n"
         "Built payment APIs in Java handling 2M requests per day.")
TAILORED_RES = {
    "summary": "Backend engineer building Java payment systems.",
    "skills": [{"category": "Languages", "items": ["Java", "Spring Boot", "Redis"]}],
    "experience": [{"title": "Senior Engineer", "company": "PayCo", "dates": "2021-2025", "bullets": [
        "Cut p99 latency by 35% by tuning queries.",
        "Built Spring Boot payment APIs in Java handling 2M requests per day.",
        "Ran Kafka consumers for the settlement ledger with exactly-once delivery."]}]}


def _gap(notes=None):
    diffs = role_diffs(PROFILE, TAILORED_RES)
    return gapfix.gap_fix(PROFILE, "", TAILORED_RES, notes or {}, TITLE, POSTING, FACTS, diffs), diffs


def test_before_is_the_visible_profile_and_after_is_higher():
    g, _ = _gap()
    seg = g["seg"]
    assert "Java" in seg["shown"]
    assert {"Spring", "Kafka", "Redis"} <= set(seg["now_shown"])        # had them, now shown
    assert "Kubernetes" in seg["missing"]                                    # only in a hidden role: never counts
    assert "Go" in seg["missing"] and "Go" not in seg["now_shown"]
    total = sum(len(v) for v in seg.values())
    assert g["total"] == total
    assert g["before"] == round(100 * len(seg["shown"]) / total)
    assert g["after"] == round(100 * (len(seg["shown"]) + len(seg["now_shown"])) / total) > g["before"]
    assert sum(b["w"] for b in g["bar"]) == 100 and [b["kind"] for b in g["bar"]][0] == "shown"
    assert g["basis"] == "saved profile"


def test_master_resume_is_the_before_without_a_profile():
    res = gapfix.before_resume({}, "Java and Kafka engineer")
    assert res == {"summary": "Java and Kafka engineer"}
    vis = gapfix.before_resume(PROFILE, "ignored")
    assert [e["company"] for e in vis["experience"]] == ["PayCo"]


def test_keyword_rows_without_ai_requirements():
    g, _ = _gap()
    assert g["source"] == "keywords"
    rows = {r["label"]: r for r in g["rows"]}
    assert rows["Kafka"]["before"] == "none" and rows["Kafka"]["after"] == "full"
    assert rows["Kafka"]["verdict"] == "covered" and rows["Kafka"]["anchor"] == "b0-2"
    assert rows["Go"]["verdict"] == "gap" and rows["Go"]["anchor"] is None
    assert g["gaps"] == len(g["seg"]["missing"])


def test_ai_requirement_rows_states_verdicts_and_anchors():
    notes = {"requirements": [
        {"requirement": "Java / Spring Boot microservices",
         "evidence": "Built Spring Boot payment APIs in Java handling 2M requests per day.", "status": "covered"},
        {"requirement": "Kafka event streaming", "evidence": "none", "status": "covered"},
        {"requirement": "Kubernetes in production", "evidence": "none", "status": "partial"},
        {"requirement": "Go", "evidence": "none", "status": "gap"},
        {"requirement": "Redis caching", "evidence": "none", "status": "gap"}]}
    g, _ = _gap(notes)
    assert g["source"] == "ai"
    r = {x["label"]: x for x in g["rows"]}
    java = r["Java / Spring Boot microservices"]
    assert (java["before"], java["after"], java["verdict"], java["anchor"]) == ("partial", "full", "covered", "b0-1")
    kafka = r["Kafka event streaming"]
    assert kafka["before"] == "none" and kafka["after"] == "full" and kafka["anchor"] == "b0-2"
    assert r["Kubernetes in production"]["verdict"] == "partial"
    assert r["Go"]["after"] == "none" and r["Go"]["verdict"] == "gap" and r["Go"]["anchor"] is None
    assert r["Redis caching"]["verdict"] == "not shown"            # in your facts: not called "not in profile"
    assert g["gaps"] == 2


def test_change_counters():
    g, diffs = _gap()
    c = g["counts"]
    assert c["moved_up"] == 1                # the latency bullet now leads
    assert c["trimmed"] == 1                 # the runbooks bullet is gone
    assert c["from_extras"] == 1             # the Kafka bullet comes from the role's extra facts
    assert c["summary"] in ("rewritten", "shortened")
    assert c["rewritten"] == diffs[0]["counts"]["Rewritten"]
    assert gapfix.change_counts({"summary": ""}, {"summary": "New one."}, [])["summary"] == "new"


def test_mini_matches_the_card():
    g, _ = _gap()
    m = gapfix.mini(PROFILE, "", TAILORED_RES, {}, TITLE, POSTING, FACTS)
    assert m == {"before": g["before"], "after": g["after"], "gaps": g["gaps"], "total": g["total"],
                 "shared": g["shared"]}
    assert 0 < m["shared"] <= m["total"]


def test_card_renders_on_tailored_page_and_pill_on_job_lists(authed, app, settings):
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    out = dict(TAILORED, requirements=[
        {"requirement": "Java payments APIs", "evidence": "Built payment APIs in Java", "status": "covered"},
        {"requirement": "Kubernetes", "evidence": "none", "status": "gap"}])
    out["experience"] = [dict(out["experience"][0], company="PayCo",
                              bullets=["Built payment APIs handling 2M requests per day in Java and Spring Boot",
                                       "Cut p99 latency by 35% with Redis"])]
    app.state.llm_factory = lambda key: FakeClient(out)
    with db.session(settings) as conn:
        conn.execute("UPDATE jobs SET description=? WHERE id=1", (POSTING,))
    loc = post(authed, "/jobs/1/tailor", page="/jobs/1").headers["location"]
    page = authed.get(loc).text
    assert 'id="gapfix"' in page and "How this resume closes the gaps" in page
    assert "ATS keyword match" in page and "gap (not in profile)" in page and 'href="#b0-0"' in page
    assert 'id="b0-0"' in page and 'stroke-dasharray=' in page and "style=" not in page
    with db.session(settings) as conn:
        tid = conn.execute("SELECT id FROM tailored").fetchone()[0]
    for path in ("/jobs?show=all&min_match=0&view=cards", "/jobs?show=all&min_match=0&view=list"):
        jobs = authed.get(path).text
        assert f'href="/tailored/{tid}#gapfix"' in jobs and "ATS " in jobs and "style=" not in jobs


def test_minis_uses_one_query_for_the_page(settings):
    seed(settings)
    with db.session(settings) as conn:
        for jid in (1, 1, 2):
            conn.execute("INSERT INTO tailored(job_id, created_at, resume_json, notes_json, model, input_tokens, "
                         "output_tokens) VALUES(?,?,?,?,?,0,0)",
                         (jid, db.now_iso(), json.dumps(TAILORED_RES), "{}", "m"))
        jobs = conn.execute("SELECT * FROM jobs").fetchall()
        calls = []
        conn.set_trace_callback(calls.append)
        out = gapfix.minis(conn, jobs)
        conn.set_trace_callback(None)
    assert out == {}                                           # the seed postings name no keywords: no pill
    with db.session(settings) as conn:
        conn.execute("UPDATE jobs SET description=?", (POSTING,))
        jobs = conn.execute("SELECT * FROM jobs").fetchall()
        calls = []
        conn.set_trace_callback(calls.append)
        out = gapfix.minis(conn, jobs)
        conn.set_trace_callback(None)
    assert set(out) == {1, 2} and out[1]["tid"] == 2           # latest tailoring per job
    assert sum("FROM tailored" in c for c in calls) == 1
    assert gapfix.minis(conn, []) == {}


def test_card_renders_on_group_resume_page(authed, app, settings):
    from .test_groups import seed_jobs
    seed_jobs(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    app.state.llm_factory = lambda key: FakeClient(TAILORED)
    loc = post(authed, "/groups/java-india/tailor", page="/groups").headers["location"]
    page = authed.get(loc).text
    assert 'id="gapfix"' in page and "ATS keyword match" in page and "style=" not in page


EMBEDDED = ("MS/EHS: Embedded Software Engineer [CCS]_2026",
            "Requirements: microcontrollers and ASIC bring-up for Brake and Steering SystemsThis team builds SW in CA.")


def test_no_shared_keywords_pill_is_honest(authed, app, settings):
    m = gapfix.mini(PROFILE, "", TAILORED_RES, {}, *EMBEDDED, FACTS)
    assert m["shared"] == 0 and m["before"] == m["after"] == 0
    assert m["total"] == m["gaps"] == 2                  # Microcontrollers, ASIC: no glued words or place codes
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    with db.session(settings) as conn:
        conn.execute("UPDATE jobs SET title=?, description=? WHERE id=1", EMBEDDED)
        conn.execute("INSERT INTO tailored(job_id, created_at, resume_json, notes_json, model, input_tokens, "
                     "output_tokens) VALUES(1,?,?,?,?,0,0)", (db.now_iso(), json.dumps(TAILORED_RES), "{}", "m"))
    page = authed.get("/jobs?show=all&min_match=0&view=cards").text
    assert "No shared keywords (2 gaps)" in page and "ATS 0" not in page


def test_keywords_added_to_the_profile_after_tailoring_are_named():
    notes = {"gaps": ["Redis is asked for in the posting", "Go is asked for in the posting"]}
    res = dict(TAILORED_RES, skills=[{"category": "Languages", "items": ["Java", "Spring Boot"]}])
    diffs = role_diffs(PROFILE, res)
    g = gapfix.gap_fix(PROFILE, "", res, notes, TITLE, POSTING, FACTS, diffs)
    assert "Redis" in g["seg"]["hidden"] and g["added_since"] == ["Redis"]     # Go is still not in the profile
    assert gapfix.gap_fix(PROFILE, "", res, {}, TITLE, POSTING, FACTS, diffs)["added_since"] == []
