from dataclasses import replace

from fastapi.testclient import TestClient

from app.main import create_app

from .conftest import MASTER, PASSWORD, token
from .test_app import post, seed


def test_list_view_rows_actions_and_posted(authed, settings):
    seed(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    page = authed.get("/jobs?view=list&show=all").text
    assert 'class="table joblist"' in page and 'class="grid"' not in page
    assert 'action="/jobs/1/tailor-local"' in page and 'action="/jobs/1/tailor"' in page    # key set in tests
    assert 'action="/jobs/1/track"' in page and 'target="_blank"' in page
    assert ">Unknown<" in page                       # seeded jobs have no posted date
    assert "style=" not in page


def test_view_preference_persists(authed, settings):
    seed(settings)
    authed.get("/jobs?view=list")
    assert 'class="table joblist"' in authed.get("/jobs?show=all").text
    authed.get("/jobs?view=cards")
    page = authed.get("/jobs?show=all").text
    assert 'class="grid"' in page and 'class="table joblist"' not in page
    assert "Posted" in page and "style=" not in page


def test_ai_button_hidden_without_key_and_tracked_status_shown(settings):
    bare = replace(settings, anthropic_api_key="")
    app = create_app(bare)
    c = TestClient(app, follow_redirects=False)
    c.post("/login", data={"password": PASSWORD, "csrf_token": token(c)})
    seed(bare)
    post(c, "/resume", {"resume_text": MASTER}, page="/resume")
    post(c, "/jobs/1/track", page="/jobs")
    page = c.get("/jobs?view=list&show=all").text
    assert 'action="/jobs/1/tailor-local"' in page and 'action="/jobs/1/tailor"' not in page
    assert 'action="/jobs/1/track"' not in page and ">Saved<" in page


def test_card_posted_text(authed, settings):
    from app import db
    seed(settings)
    with db.session(settings) as conn:
        conn.execute("UPDATE jobs SET posted_at = datetime('now', '-3 days') WHERE id = 1")
    page = authed.get("/jobs?view=cards&show=all").text
    assert "Posted 3 days ago" in page and "Posted date unknown" in page


def test_dashboard_more_matches_list(authed, settings):
    from app import db
    from app.models import Job, Profile
    from app.pipeline import classify
    db.init_db(settings)
    with db.session(settings) as conn:
        for i in range(8):
            j = Job(source="ashby", external_id=f"x{i}", title="Senior Backend Engineer", company=f"Co{i}",
                    url=f"https://jobs.test/{i}", location="Bengaluru, India", countries="IN", work_mode="hybrid",
                    description="Java, Kafka")
            db.save_job(conn, classify(j, Profile(), None))
    page = authed.get("/").text
    assert "More matches" in page and 'class="table joblist"' in page and "style=" not in page
