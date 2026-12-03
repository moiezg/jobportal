import json

from app import candidate, db
from app.diffview import role_diffs
from app.tailor import (SYSTEM_PROMPT, TOOL, TailorError, clean_requirements, tailoring_prompt,
                        tailor_resume)

from .conftest import MASTER, TAILORED, FakeClient
from .test_app import post, seed
from .test_candidate import PROFILE_FORM

TOOL_LINE = "Return the result by calling the submit_tailored_resume tool. Do not write anything else."


def test_prompt_has_the_adaptation_procedure_and_keeps_the_tool_line():
    for phrase in ("5-8 most important requirements", "For the 4 most recent roles",
                   "leads with the requirement it evidences", "keeps every real number",
                   "Add a new bullet ONLY from facts present elsewhere in the material for THAT SAME role",
                   "Never move work between employers", "Never use facts from a different employer"):
        assert phrase in SYSTEM_PROMPT
    assert SYSTEM_PROMPT.endswith(TOOL_LINE)
    p = tailoring_prompt(MASTER, "Backend Engineer", "Acme", "Java")
    assert TOOL_LINE not in p.json_system and '"requirements"' in p.json_system


def test_schema_and_results_with_and_without_requirements():
    assert "requirements" in TOOL["input_schema"]["properties"]
    assert "requirements" not in TOOL["input_schema"]["required"]
    res = tailor_resume(FakeClient(TAILORED), "m", MASTER, "t", "c", "d")
    assert res.requirements == [] and "requirements" not in res.resume
    with_req = dict(TAILORED, requirements=[
        {"requirement": "Java microservices", "evidence": "payment APIs in Java", "status": "covered"},
        {"requirement": "Kubernetes", "status": "GAP!"}, {"status": "covered"}, "junk"])
    res = tailor_resume(FakeClient(with_req), "m", MASTER, "t", "c", "d")
    assert res.requirements == [
        {"requirement": "Java microservices", "evidence": "payment APIs in Java", "status": "covered"},
        {"requirement": "Kubernetes", "evidence": "none", "status": "partial"}]
    assert "requirements" not in res.resume
    assert clean_requirements(None) == []


PROFILE = {"experience": [
    {"title": "SDE 3", "company": "FinCo", "dates": "2020 – 2025", "bullets": [
        "Moved synchronous order flows onto decoupled Apache Kafka async pipelines, reducing database "
        "lock contention by 40% at peak traffic.",
        "Applied the Saga pattern to manage distributed transactions across service and domain boundaries.",
        "Drove peer code reviews and mentored engineers on service design and testing standards."]},
    {"title": "Systems Engineer", "company": "Initech", "dates": "2010 – 2013", "bullets": [
        "Delivered internal Java tooling for the billing team."]}]}


def test_role_diffs_classifies_every_bullet():
    tailored = {"experience": [
        {"title": "SDE 3", "company": "FinCo", "dates": "2020 – 2025", "bullets": [
            "Built event-driven order processing on Apache Kafka, replacing synchronous flows and reducing "
            "database lock contention by 40% at peak traffic.",
            "Applied the Saga pattern to manage distributed transactions across service and domain boundaries.",
            "Owned on-call for the payments platform."]},
        {"title": "Systems Engineer", "company": "Initech", "dates": "2010 – 2013", "bullets": [
            "Delivered internal Java tooling for the billing team."]},
        {"title": "Engineer", "company": "Globex", "dates": "2009", "bullets": ["Did things."]}]}
    d = role_diffs(PROFILE, tailored)
    tide = d[0]
    assert [r["status"] for r in tide["rows"]] == ["Rewritten", "Kept", "New"]
    assert tide["rows"][0]["before"].startswith("Moved synchronous order flows")
    assert tide["removed"] == ["Drove peer code reviews and mentored engineers on service design and testing standards."]
    assert tide["counts"] == {"Kept": 1, "Rewritten": 1, "New": 1} and tide["open"]
    assert d[1]["rows"][0]["status"] == "Kept" and d[1]["removed"] == []
    assert d[2]["matched_role"] is False and d[2]["rows"][0]["status"] == "New"


def test_tailored_page_shows_coverage_and_before_after(authed, app, settings):
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    out = dict(TAILORED, requirements=[
        {"requirement": "Java payments APIs", "evidence": "Built payment APIs in Java", "status": "covered"},
        {"requirement": "Kubernetes", "evidence": "none", "status": "gap"}])
    out["experience"] = [dict(out["experience"][0], company="PayCo",
                              bullets=["Built payment APIs handling 2M requests per day in Java and Spring Boot",
                                       "Cut p99 latency by 35% with Redis"])]
    fake = FakeClient(out)
    app.state.llm_factory = lambda key: fake
    loc = post(authed, "/jobs/1/tailor", page="/jobs/1").headers["location"]
    with db.session(settings) as conn:
        notes = json.loads(conn.execute("SELECT notes_json FROM tailored").fetchone()[0])
    assert notes["requirements"][1] == {"requirement": "Kubernetes", "evidence": "none", "status": "gap"}
    page = authed.get(loc).text
    assert "Requirement coverage" in page and "cov-gap" in page and "Java payments APIs" in page
    assert "Before &rarr; after, role by role" in page and "diff-rewritten" in page and "diff-kept" in page
    assert "style=" not in page
