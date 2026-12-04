import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PASSWORD = "correct horse battery"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "x" * 40)
    monkeypatch.setenv("APP_PASSWORD", PASSWORD)
    monkeypatch.setenv("REQUIRE_LOGIN", "1")   # most tests exercise the hosted (login) mode
    monkeypatch.setenv("COOKIE_SECURE", "0")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("MAX_TAILORS_PER_DAY", "3")
    monkeypatch.setenv("LIVENESS_CHECKS", "0")   # no "is it still open?" network checks unless a test opts in
    from app.config import LLM_PROVIDERS, get_settings

    # never let a real key from the developer's shell reach a provider during tests
    monkeypatch.delenv("LLM_CHAIN", raising=False)
    for name in LLM_PROVIDERS[1:]:
        for suffix in ("API_KEY", "MODEL", "BASE_URL"):
            monkeypatch.delenv(f"{name.upper()}_{suffix}", raising=False)
    # nor real job-board keys: start.sh sources .env before pytest runs
    for name in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "REED_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    return get_settings()


@pytest.fixture
def app(settings):
    from app.main import create_app

    return create_app(settings)


@pytest.fixture
def client(app):
    return TestClient(app, follow_redirects=False)


def token(client, path="/login"):
    html = client.get(path, follow_redirects=True).text
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert m, f"no csrf token on {path}"
    return m.group(1)


@pytest.fixture
def authed(client):
    t = token(client)
    r = client.post("/login", data={"password": PASSWORD, "csrf_token": t})
    assert r.status_code == 303
    return client


class FakeMessages:
    def __init__(self, payload, calls):
        self.payload, self.calls = payload, calls

    def create(self, **kwargs):
        self.calls.append(kwargs)
        block = SimpleNamespace(type="tool_use", name="submit_tailored_resume", input=dict(self.payload))
        return SimpleNamespace(content=[block], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=1200, output_tokens=640))


class FakeClient:
    def __init__(self, payload):
        self.calls = []
        self.messages = FakeMessages(payload, self.calls)


MASTER = """Asha Rao
asha@example.com | Bengaluru, India
Senior Backend Engineer with 8 years of experience.

Experience
Senior Software Engineer, PayCo (2021-2025)
- Built payment APIs in Java and Spring Boot handling 2M requests per day.
- Reduced p99 latency by 35% by introducing Redis caching.
Software Engineer, ShopFast (2017-2021)
- Developed order services in Java with PostgreSQL and Kafka.

Education
B.Tech Computer Science, NIT Surathkal (2013-2017)
"""

TAILORED = {
    "name": "Asha Rao",
    "headline": "Senior Backend Engineer",
    "contact": ["asha@example.com", "Bengaluru, India"],
    "summary": "Backend engineer with 8 years building payment APIs in Java.",
    "skills": [{"category": "Backend", "items": ["Java", "Spring Boot", "PostgreSQL", "Kafka", "Redis"]}],
    "experience": [
        {"title": "Senior Software Engineer", "company": "PayCo", "dates": "2021-2025",
         "bullets": ["Built payment APIs in Java and Spring Boot handling 2M requests per day.",
                     "Reduced p99 latency by 35% by introducing Redis caching."]},
        {"title": "Software Engineer", "company": "ShopFast", "dates": "2017-2021",
         "bullets": ["Developed order services in Java with PostgreSQL and Kafka."]},
    ],
    "education": [{"degree": "B.Tech Computer Science", "institution": "NIT Surathkal", "dates": "2013-2017"}],
    "changes_made": ["Moved payments experience first"],
    "gaps": ["Kubernetes is requested but not in the resume"],
}


@pytest.fixture(autouse=True)
def _no_scout_files(monkeypatch):
    # never read a real free-ai-kit scout file (../free-ai-kit/scout/) during tests
    monkeypatch.setenv("SCOUT_RESULTS", "off")
    monkeypatch.setenv("SCOUT_CATALOG", "off")
