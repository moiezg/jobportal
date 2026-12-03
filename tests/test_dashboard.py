from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import _ago, _hue
from app.scoring import candidate_from_text, score, skills_in

from .conftest import MASTER, PASSWORD, token
from .test_app import post, seed


def test_skills_extraction_ignores_ordinary_words():
    assert skills_in("Go, Kafka, PostgreSQL; Spring Boot on k8s; REST + gRPC; C++ and C#") == \
        ["Go", "Kafka", "PostgreSQL", "Spring", "Kubernetes", "REST", "gRPC", "C++", "C#"]
    assert skills_in("the rest of the team will go react to spring events in html") == []
    assert skills_in("built payment APIs") == ["Payments"]


ME = candidate_from_text("""Asha Rao — Senior Backend Engineer | 13+ years | Fintech & Payments
Senior Software Engineer, PayCo: payment APIs in Java, Spring Boot, Kafka, PostgreSQL, AWS, Kubernetes.
Languages: English, Hindi""")
RECENT = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()


def J(**kw):
    base = {"title": "Senior Backend Engineer (Java)", "description": "Java, Spring Boot, Kafka, AWS, payments platform. "
            "5+ years of experience.", "match": 1, "countries": "IN", "work_mode": "hybrid", "remote_scope": "n/a",
            "posted_at": RECENT}
    base.update(kw)
    return base


def test_candidate_from_text():
    assert ME.years == 13 and ME.level == 4 and {"fintech", "payments"} <= ME.domains
    assert {"Java", "Kafka", "Spring"} <= ME.skills


def test_match_and_shortlist_scores():
    good = score(J(), ME)
    assert good["pct"] >= 80 and good["label"] == "High" and good["skills"][:3] == ["Java", "Spring", "Kafka"]
    assert set(good["parts"]) == {"Skills", "Title", "Domain", "Experience"}
    weak = score(J(description="Rust, Elixir, Haskell, OCaml. 5+ years."), ME)
    assert weak["pct"] < good["pct"] - 25
    outside = score(J(match=0), ME)
    assert outside["pct"] == good["pct"] and outside["shortlist"] < good["shortlist"] / 2   # rules hit shortlist only
    assert any("Outside your rules" in w for w in outside["why"])


def test_shortlist_factors():
    def why(**kw):
        return " | ".join(score(J(**kw), ME)["why"])
    assert "overqualified" in why(title="Junior Backend Engineer")
    assert "People-management" in why(title="Engineering Manager, Payments")
    assert "Asks for 15+ years" in why(description="Java and Kafka. 15+ years of experience required.")
    assert "Requires German" in why(description="Java, Kafka. Fluent German (C1) is required.")
    assert "German" not in why(description="Java, Kafka. German is a plus.")
    assert "applicant pool" in why(countries="", work_mode="remote", remote_scope="worldwide")
    assert "visa sponsorship" in why(countries="DE")
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    assert "over a month ago" in why(posted_at=old)
    assert "last 3 days" in why()
    assert score(J(), set())["pct"] is None and score(J(), set())["shortlist"] is None   # no skills: no numbers


def test_ago_and_hue_filters():
    now = datetime.now(timezone.utc)
    assert _ago((now - timedelta(days=3, hours=1)).isoformat()) == "3 days ago"
    assert _ago((now - timedelta(hours=1, minutes=5)).isoformat()) == "1 hour ago"
    assert _ago(now.isoformat()) == "just now" and _ago(None) == "" and _ago("garbage") == "garbage"
    assert _hue("Stripe") == _hue("stripe") and 0 <= _hue("") < 8


def test_login_lands_on_dashboard_with_matches_and_applications(client, settings):
    seed(settings)
    r = client.post("/login", data={"password": PASSWORD, "csrf_token": token(client)})
    assert r.status_code == 303 and r.headers["location"] == "/"
    page = client.get("/").text
    assert "Top job matches" in page and "Get set up" in page
    assert "Acme GmbH" in page and "Fits your rules" in page and "<small>match</small>" not in page
    assert "Nothing tracked yet" in page

    post(client, "/jobs/1/track", page="/jobs")
    post(client, "/tracker/1", {"status": "applied", "applied_on": "2026-12-01"}, page="/tracker")
    page = client.get("/").text
    assert '<span class="pill applied">Applied</span>' in page and "Senior Backend Engineer" in page
    assert "Not yet" in page                                  # no tailored resume for it
    assert "Nothing with status" in client.get("/?status=offer").text
    assert "Applied</span>" in client.get("/?status=applied").text
    assert client.get("/?status=bogus").status_code == 200


def test_sidebar_counts_and_refresh_returns_to_origin(authed, app, settings):
    seed(settings)
    page = authed.get("/jobs").text
    assert 'class="count">2<' in page                          # two jobs fit the default rules
    app.state.refresher.start = lambda force=False: True
    r = post(authed, "/refresh", {"next": "/"}, page="/")
    assert r.headers["location"] == "/"
    r = post(authed, "/refresh", {"next": "https://evil.example"}, page="/")
    assert r.headers["location"] == "/jobs"


def test_job_cards_show_your_skills_first(authed, settings):
    seed(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    page = authed.get("/jobs?show=all").text
    assert 'class="jcard"' in page and 'class="ring"' in page and 'stroke-dasharray="' in page
    assert "style=" not in page                               # CSP: no inline styles anywhere


def test_static_assets_are_versioned_and_icons_have_safe_sizes(authed):
    import re
    page = authed.get("/").text
    v = re.search(r'/static/style\.css\?v=([0-9a-f]{10})"', page)
    assert v and f'/static/app.js?v={v.group(1)}"' in page        # new CSS/JS always bypass a stale cache
    assert 'class="ic" viewBox="0 0 24 24" width="18" height="18" fill="none"' in page


def test_scores_use_the_unsaved_profile_draft(authed, settings):
    from app import candidate, db
    from .test_candidate import PROFILE_FORM
    seed(settings)
    assert "Fits your rules" in authed.get("/jobs").text
    with db.session(settings) as conn:
        db.set_setting(conn, candidate.DRAFT_KEY, {"profile": candidate.profile_from_form(PROFILE_FORM),
                                                   "model": "test", "warnings": [], "fallbacks": []})
    page = authed.get("/jobs").text
    assert "<small>match</small>" in page and "Shortlist" in page and "Fits your rules" not in page


def test_one_skill_posting_is_not_a_near_perfect_match():
    thin = score(J(title="Software Engineer", description="Observability matters to us."), ME)
    rich = score(J(), ME)
    assert thin["pct"] < 80 and rich["pct"] > thin["pct"]


def test_skills_marked_learning_do_not_count():
    me = candidate_from_text("Senior Backend Engineer, 13+ years. Skills: Java, Kafka, Python (learning fast), Rust (beginner)")
    assert {"Java", "Kafka"} <= me.skills and "Python" not in me.skills and "Rust" not in me.skills


def test_other_specialties_land_low_with_a_reason():
    for title, desc in [("Embedded Software Engineer", "C/C++, RTOS, AUTOSAR, microcontrollers, CAN bus. 5+ years experience."),
                        ("Senior Android Developer", "Kotlin, Android SDK, Jetpack Compose, mobile apps."),
                        ("Senior Frontend Engineer", "React, TypeScript, CSS, design systems."),
                        ("Software Engineer in Test", "Selenium, Cypress, test automation, Java.")]:
        s = score(J(title=title, description=desc), ME)
        assert s["label"] == "Low", (title, s)
        assert any(w.startswith("Different specialty") for w in s["why"]), (title, s["why"])
        assert s["pct"] < 50, (title, s["pct"])


def test_java_backend_fintech_posting_is_high():
    s = score(J(title="Senior Backend Engineer (Java), Payments",
                description="Java, Spring Boot, Kafka, PostgreSQL, AWS, microservices for our payments platform. "
                            "7+ years of experience."), ME)
    assert s["label"] == "High" and s["pct"] >= 80 and s["parts"]["Title"] == 100


def test_generic_title_with_java_description_stays_reasonably_high():
    s = score(J(title="Software Engineer", description="You'll build Java and Spring Boot services with Kafka "
                                                     "and PostgreSQL on AWS. Backend APIs at scale."), ME)
    assert s["pct"] >= 65 and s["label"] in ("High", "Medium")
    assert not any(w.startswith("Different specialty") for w in s["why"])


def test_posting_with_no_recognised_skills_gets_no_free_50_percent():
    s = score(J(title="Embedded Engineer", description="Join our brake systems team. BE in ECE preferred."), ME)
    assert s["parts"]["Skills"] < 20 and s["parts"]["Title"] < 20


def test_ai_trainer_gigs_and_ai_engineering_teams_are_told_apart():
    from app.scoring import job_family
    assert job_family("Java Coding Specialist - Freelance AI Trainer Project") == "gig"
    assert job_family("Backend Engineer (Python), AI Engineering: Agent Foundations") == "backend"
    assert job_family("Talkdesk Software Engineer", "Integrate with CRM systems. CRM data. CRM sync. CRM.") != "sap"


def test_best_fit_first_sorts_by_the_scores_shown(authed, settings):
    import re
    from app import candidate, db
    from app.models import Job, Profile
    from app.pipeline import classify
    from .test_candidate import PROFILE_FORM
    db.init_db(settings)
    jobs = [("1", "Embedded Software Engineer", "C/C++, RTOS, AUTOSAR, embedded C"),
            ("2", "Senior Backend Engineer (Java)", "Java, Spring Boot, Kafka, PostgreSQL, payments"),
            ("3", "Senior Android Developer", "Android, Kotlin, mobile apps")]
    with db.session(settings) as conn:
        for ext, title, desc in jobs:
            db.save_job(conn, classify(Job(source="ashby", external_id=ext, title=title, company=f"Co{ext}",
                                           url=f"https://x.test/{ext}", location="Bengaluru, India", countries="IN",
                                           work_mode="hybrid", description=desc), Profile(), None))
        db.set_setting(conn, candidate.PROFILE_KEY, candidate.profile_from_form(PROFILE_FORM))
    page = authed.get("/jobs?show=all&sort=fit&view=list").text
    order = [t for t in re.findall(r"<b>([^<]+)</b>", page) if t in {x[1] for x in jobs}]
    assert order[0] == "Senior Backend Engineer (Java)"
