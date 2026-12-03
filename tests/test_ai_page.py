from dataclasses import replace

from fastapi.testclient import TestClient

from app import db, llm
from app.main import create_app

from .conftest import MASTER, PASSWORD, TAILORED, FakeClient, token
from .test_app import post, seed


def login(app):
    c = TestClient(app, follow_redirects=False)
    r = c.post("/login", data={"password": PASSWORD, "csrf_token": token(c)})
    assert r.status_code == 303
    return c


def test_app_runs_with_no_ai_keys_and_keys_can_be_added_in_ui(settings):
    bare = replace(settings, anthropic_api_key="")
    app = create_app(bare)
    c = login(app)
    seed(bare)
    assert "including the free ones, needs a key" in c.get("/ai").text
    post(c, "/resume", {"resume_text": MASTER}, page="/resume")
    assert "aistudio.google.com/apikey" in c.get("/jobs/1").text

    r = post(c, "/ai", {"chain": "anthropic, groq, bogus",
                        "anthropic_keys": "sk-ant-aaaa1111, sk-ant-bbbb2222",
                        "groq_keys": "gsk-cccc3333", "groq_model": "free-model"}, page="/ai")
    assert r.status_code == 303
    page = c.get("/ai").text
    assert "Unknown providers ignored: bogus" in page
    assert "2 keys saved here (…1111, …2222)" in page and "1 key saved here (…3333)" in page
    assert "sk-ant-aaaa1111" not in page and "gsk-cccc3333" not in page
    assert "Claude key 1 (claude-sonnet-5-5) &rarr; Claude key 2 (claude-sonnet-5-5) &rarr; Groq (free-model)" in page

    with db.session(bare) as conn:
        raw = conn.execute("SELECT value FROM settings WHERE key=?", (llm.UI_SETTING,)).fetchone()["value"]
    assert "aaaa1111" not in raw and "cccc3333" not in raw          # encrypted at rest

    # the saved keys are what tailoring uses
    used = []
    fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: used.append(key) or fake
    r = post(c, "/jobs/1/tailor", {}, page="/jobs/1")
    assert r.headers["location"].startswith("/tailored/") and used == ["sk-ant-aaaa1111"]


def test_blank_keeps_keys_clear_removes_and_env_is_fallback(authed, settings):
    post(authed, "/ai", {"chain": "anthropic", "anthropic_keys": "sk-ant-zzzz9999"}, page="/ai")
    post(authed, "/ai", {"chain": "anthropic", "anthropic_keys": "", "anthropic_model": "claude-x"}, page="/ai")
    page = authed.get("/ai").text
    assert "1 key saved here (…9999)" in page and "Claude (claude-x)" in page

    post(authed, "/ai", {"chain": "anthropic", "anthropic_clear": "1"}, page="/ai")
    page = authed.get("/ai").text
    assert "saved here (" not in page and "from <code>.env</code>" in page   # falls back to ANTHROPIC_API_KEY


def test_changed_secret_key_makes_saved_keys_unreadable(settings):
    app = create_app(settings)
    c = login(app)
    post(c, "/ai", {"chain": "groq", "groq_keys": "gsk-old-key-1234", "groq_model": "m"}, page="/ai")

    rotated = replace(settings, secret_key="y" * 40)
    with db.session(rotated) as conn:
        assert llm.chain(llm.effective(rotated, conn)) == []
        rows = {r["name"]: r for r in llm.provider_rows(rotated, conn)}
    assert rows["groq"]["unreadable"] and rows["groq"]["hints"] == []


def test_ai_form_needs_csrf_and_valid_urls(authed):
    r = authed.post("/ai", data={"chain": "anthropic"})
    assert r.status_code == 403
    post(authed, "/ai", {"chain": "ollama_cloud", "ollama_cloud_base_url": "file:///etc/passwd"}, page="/ai")
    page = authed.get("/ai").text
    assert "base URL must start with http" in page and "file:///etc/passwd" not in page
