import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def local_app(settings, monkeypatch):
    monkeypatch.setenv("REQUIRE_LOGIN", "0")
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    from app.config import get_settings
    from app.main import create_app

    return create_app(get_settings())


def test_local_request_needs_no_login(local_app):
    c = TestClient(local_app, client=("127.0.0.1", 5000))
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 200
    assert "Sign out" not in r.text
    assert c.get("/login", follow_redirects=False).headers["location"] == "/"


def test_local_post_still_needs_csrf(local_app):
    c = TestClient(local_app, client=("127.0.0.1", 5000))
    assert c.post("/refresh", data={}).status_code == 403


def test_other_machines_are_refused(local_app):
    r = TestClient(local_app, client=("192.168.1.20", 5000)).get("/", follow_redirects=False)
    assert r.status_code == 403
    assert "REQUIRE_LOGIN" in r.text


def test_proxied_requests_are_refused(local_app):
    c = TestClient(local_app, client=("127.0.0.1", 5000))
    assert c.get("/", headers={"X-Forwarded-For": "203.0.113.9"}, follow_redirects=False).status_code == 403


def test_starts_without_password_only_when_login_off(monkeypatch, settings):
    from app.config import get_settings, validate_for_serving

    monkeypatch.delenv("APP_PASSWORD", raising=False)
    monkeypatch.setenv("REQUIRE_LOGIN", "0")
    validate_for_serving(get_settings())
    monkeypatch.setenv("REQUIRE_LOGIN", "1")
    with pytest.raises(RuntimeError):
        validate_for_serving(get_settings())


def test_login_mode_still_redirects(app):
    assert TestClient(app).get("/", follow_redirects=False).headers["location"] == "/login"
