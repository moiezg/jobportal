from app import candidate, db, groups
from app.models import Job, Profile
from app.pipeline import classify
from app.scoring import candidate_from_text

from .conftest import MASTER, TAILORED, FakeClient
from .test_app import post

ME = candidate_from_text(MASTER)


def J(i, title, desc, location="Bengaluru, India", countries="IN", mode="hybrid", scope="n/a"):
    return Job(source="ashby", external_id=str(i), title=title, company=f"Co{i}", url=f"https://jobs.test/{i}",
               location=location, countries=countries, work_mode=mode, remote_scope=scope, description=desc)


def seed_jobs(settings):
    db.init_db(settings)
    jobs = [J(1, "Senior Backend Engineer (Java)", "Java, Spring Boot, Kafka, PostgreSQL, Kubernetes"),
            J(2, "Senior Java Developer", "Java, Spring Boot, Kafka, AWS"),
            J(3, "Backend Engineer, Payments", "Java, Kafka, Scala, PostgreSQL"),
            J(4, "Senior Python Backend Engineer", "Python, Django, PostgreSQL",
              location="Anywhere", countries="", mode="remote", scope="worldwide"),
            J(5, "Senior Backend Engineer (Python)", "Python, FastAPI, AWS",
              location="Anywhere", countries="", mode="remote", scope="worldwide")]
    with db.session(settings) as conn:
        for j in jobs:
            db.save_job(conn, classify(j, Profile(), None))


def test_build_groups_by_family_and_region(settings):
    seed_jobs(settings)
    with db.session(settings) as conn:
        rows = conn.execute("SELECT * FROM jobs").fetchall()
    gs = {g.key: g for g in groups.build_groups(rows, ME)}
    assert set(gs) == {"java-india", "python-remote"}
    java = gs["java-india"]
    assert java.size == 3 and "Java" in java.lead_with and "Kafka" in java.lead_with
    assert "Scala" not in java.lead_with                       # asked by 1 of 3: not common
    assert gs["python-remote"].gaps and "Python" in gs["python-remote"].gaps   # MASTER has no Python
    text = groups.group_posting(java)
    assert "3 similar roles" in text and "Co1" in text


def test_bulk_apply_page_tailor_and_track(authed, app, settings):
    seed_jobs(settings)
    page = authed.get("/groups").text
    assert "Java / JVM backend · India (Bangalore or remote)" in page and "Save <a href=\"/me\">My profile</a>" in page
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: fake
    r = post(authed, "/groups/java-india/tailor", page="/groups")
    assert r.status_code == 303 and r.headers["location"].startswith("/groups/resume/")
    sent = fake.calls[0]["messages"][0]["content"]
    assert "This single resume must suit all 3 roles" in sent and "Lead with: Java" in sent
    res = authed.get(r.headers["location"]).text
    assert "One resume for 3 jobs" in res and "Apply on their site" in res and "Asha Rao" in res
    dl = authed.get(r.headers["location"] + "/download.docx")
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    assert "Open the resume made" in authed.get("/groups").text

    post(authed, "/groups/java-india/track", {"status": "applied"}, page="/groups")
    with db.session(settings) as conn:
        statuses = [r["status"] for r in conn.execute("SELECT status FROM applications")]
    assert statuses == ["applied"] * 3
    assert "Java / JVM backend" not in authed.get("/groups").text          # applied jobs leave the groups
    assert authed.get("/groups/resume/999").status_code == 404
    assert post(authed, "/groups/nope/tailor", page="/groups").status_code == 404


def _apps(settings):
    with db.session(settings) as conn:
        return {r["job_id"]: r["status"] for r in conn.execute("SELECT job_id, status FROM applications")}


def test_selected_subset_is_tracked_and_others_untouched(authed, settings):
    seed_jobs(settings)
    r = post(authed, "/groups/java-india/track", {"status": "saved", "job_ids": [1, 2]}, page="/groups")
    assert r.headers["location"] == "/groups" and _apps(settings) == {1: "saved", 2: "saved"}
    assert "2 jobs saved to your tracker." in authed.get("/groups").text
    post(authed, "/groups/java-india/track", {"status": "applied", "job_ids": [3]}, page="/groups")
    assert _apps(settings) == {1: "saved", 2: "saved", 3: "applied"}
    assert "1 job marked as applied." in authed.get("/tracker").text


def test_ids_from_another_group_are_rejected(authed, settings):
    seed_jobs(settings)
    r = post(authed, "/groups/java-india/track", {"status": "applied", "job_ids": [4, 5]}, page="/groups")
    assert r.status_code == 303 and r.headers["location"] == "/groups"
    assert _apps(settings) == {}
    assert "None of the selected jobs are in that group" in authed.get("/groups").text
    post(authed, "/groups/java-india/track", {"status": "saved", "job_ids": [1, 4]}, page="/groups")
    assert _apps(settings) == {1: "saved"}                     # the foreign id is ignored, the valid one kept


def test_group_ai_tailor_with_a_subset(authed, app, settings):
    import json
    seed_jobs(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: fake
    r = post(authed, "/groups/java-india/tailor", {"job_ids": [1, 3]}, page="/groups")
    assert r.headers["location"].startswith("/groups/resume/")
    assert "This single resume must suit all 2 roles" in fake.calls[0]["messages"][0]["content"]
    with db.session(settings) as conn:
        stored = json.loads(conn.execute("SELECT job_ids_json FROM group_resumes").fetchone()["job_ids_json"])
    assert sorted(stored) == [1, 3]
    assert "One resume for 2 jobs" in authed.get(r.headers["location"]).text


def test_page_has_selection_controls(authed, settings):
    from .test_candidate import PROFILE_FORM
    seed_jobs(settings)
    page = authed.get("/groups").text
    assert 'name="job_ids" value="1" checked' in page and "data-pick-all" in page and "data-needs-pick" in page
    assert "3 of 3 selected" in page and "/groups/java-india/tailor-local" not in page   # no saved profile yet
    post(authed, "/me", PROFILE_FORM, page="/me")
    page = authed.get("/groups").text
    assert 'formaction="/groups/java-india/tailor-local"' in page and "Quick resume (free, no AI)" in page
    assert 'formaction="/groups/java-india/tailor"' in page                    # test settings have a Claude key
    assert "style=" not in page
