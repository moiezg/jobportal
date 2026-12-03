import json

from app import candidate, db
from app.local_tailor import JobLens, fit_pages, headline_for, tailor_local
from app.models import Job, Profile
from app.pipeline import classify

from .test_app import post
from .test_candidate import PROFILE_FORM

JAVA_JOB = ("Senior Backend Engineer (Java)",
            "We build payments with Java, Spring Boot and Kafka on PostgreSQL. Visa sponsorship available.")
PROFILE_TEXT = "M.Tech, Example University · Anabin H+ · EU Blue Card"
FACTS = "Open to relocation to the EU, the UK, Australia or New Zealand"


def profile():
    p = candidate.profile_from_form(PROFILE_FORM)
    p["summary"] = ("Backend engineer with 8 years in payments. I like hiking. I enjoy board games. "
                    "I built Kafka payment pipelines in Java. I also paint.")
    p["experience"][0]["bullets"] = ["Organised the office party", "Built payment APIs in Java and Spring Boot",
                                     "Moved Kafka consumers to PostgreSQL-backed outbox", "Ran a book club"]
    return p


def test_lens_ranks_job_relevant_bullets_first():
    lens = JobLens(*JAVA_JOB)
    bullets = ["Organised the office party", "Built payment APIs in Java and Spring Boot"]
    assert sorted(bullets, key=lambda b: -lens.score(b))[0].startswith("Built payment APIs")
    resume, changes, gaps = tailor_local(profile(), *JAVA_JOB, countries=["IN"])
    assert resume["experience"][0]["bullets"][0] in ("Built payment APIs in Java and Spring Boot",
                                                     "Moved Kafka consumers to PostgreSQL-backed outbox")
    assert "Organised the office party" not in resume["experience"][0]["bullets"][:2]


def test_summary_is_shortened_keeping_the_first_sentence():
    resume, changes, _ = tailor_local(profile(), *JAVA_JOB, countries=["IN"])
    sents = resume["summary"].split(". ")
    assert len(sents) == 3 and resume["summary"].startswith("Backend engineer with 8 years")
    assert "Kafka payment pipelines" in resume["summary"] and any("summary" in c for c in changes)


def test_headline_relocation_facts():
    base = "Senior Backend Engineer"
    de = headline_for(base, ["DE"], FACTS, PROFILE_TEXT)
    assert de == "Senior Backend Engineer | Relocation\u2011ready | Anabin H+ · EU Blue Card"
    gb = headline_for(base, ["GB"], FACTS, PROFILE_TEXT)
    assert gb == "Senior Backend Engineer | Relocation\u2011ready" and "Blue Card" not in gb
    assert headline_for(base, ["IN"], FACTS, PROFILE_TEXT) == base
    assert headline_for(base, ["DE"], "", "nothing relevant") == base          # nothing stated: nothing added


def test_fit_pages_trims_until_it_fits_and_keeps_each_roles_last_bullet():
    resume, _, _ = tailor_local(profile(), *JAVA_JOB, countries=["IN"])
    resume["experience"] = [dict(resume["experience"][0], bullets=[f"Java bullet {i}" for i in range(5)]),
                            {"title": "Engineer", "company": "Old Co", "dates": "2010", "bullets": ["a", "b", "c"]},
                            {"title": "Intern", "company": "Older Co", "dates": "2008", "bullets": ["only one"]}]

    def render(r):
        n = sum(len(e["bullets"]) for e in r["experience"])
        return b"%PDF", 1 + n // 6

    fitted, pages, notes = fit_pages(resume, 1, render)
    assert pages == 1 and all(e["bullets"] for e in fitted["experience"])
    assert fitted["experience"][2]["bullets"] == ["only one"] and notes
    assert not any("_scores" in e for e in fitted["experience"])
    assert fit_pages(fitted, 2, render)[2] == []                               # already fits: no notes


def save_profile(authed):
    post(authed, "/me", PROFILE_FORM, page="/me")


def seed_job(settings, countries="IN", title=JAVA_JOB[0], ext="1"):
    db.init_db(settings)
    job = Job(source="ashby", external_id=ext, title=title, company="Acme", url=f"https://jobs.test/{ext}",
              location="Bengaluru, India" if countries == "IN" else "Berlin", countries=countries,
              work_mode="hybrid", description=JAVA_JOB[1])
    with db.session(settings) as conn:
        db.save_job(conn, classify(job, Profile(), None))


def test_quick_tailor_route_needs_no_ai_and_is_not_capped(authed, app, settings, monkeypatch):
    monkeypatch.setattr("app.main.build_pdf", lambda r: (b"%PDF", 2))
    monkeypatch.setitem(settings.__dict__, "anthropic_api_key", "")
    seed_job(settings)
    assert authed.post("/jobs/1/tailor-local", data={}).status_code == 403                      # CSRF
    r = post(authed, "/jobs/1/tailor-local", page="/jobs/1")
    assert r.headers["location"] == "/me"                                     # no saved profile yet
    save_profile(authed)
    assert "Quick tailor (free, no AI)" in authed.get("/jobs/1").text
    for _ in range(5):                                                        # cap is 3 in tests
        r = post(authed, "/jobs/1/tailor-local", page="/jobs/1")
        assert r.headers["location"].startswith("/tailored/")
    page = authed.get(r.headers["location"]).text
    assert "Local engine (no AI)" in page and "Asha Rao" in page
    with db.session(settings) as conn:
        row = conn.execute("SELECT * FROM tailored ORDER BY id DESC").fetchone()
    notes = json.loads(row["notes_json"])
    assert row["model"] == "Local engine (no AI)" and row["input_tokens"] == 0 and notes["warnings"] == []


def test_group_quick_tailor_with_subset(authed, app, settings, monkeypatch):
    monkeypatch.setattr("app.main.build_pdf", lambda r: (b"%PDF", 2))
    for i in range(1, 4):
        seed_job(settings, title=f"Senior Java Developer {i}", ext=str(i))
    save_profile(authed)
    r = post(authed, "/groups/java-india/tailor-local", {"job_ids": ["1", "3", "999"]}, page="/groups")
    assert r.status_code == 303 and r.headers["location"].startswith("/groups/resume/")
    with db.session(settings) as conn:
        row = conn.execute("SELECT * FROM group_resumes").fetchone()
    assert sorted(json.loads(row["job_ids_json"])) == [1, 3]                   # 999 isn't in the group
    assert row["model"] == "Local engine (no AI)"
    r = post(authed, "/groups/java-india/tailor-local", page="/groups")
    with db.session(settings) as conn:
        ids = json.loads(conn.execute("SELECT job_ids_json FROM group_resumes ORDER BY id DESC").fetchone()[0])
    assert sorted(ids) == [1, 2, 3]


def test_long_headline_is_trimmed_when_relocation_facts_are_added():
    base = "Senior Backend Engineer — Java · Spring Boot | 13+ Years | Fintech & Payments"
    assert headline_for(base, ["NL"], FACTS, PROFILE_TEXT) == \
        "Senior Backend Engineer — Java · Spring Boot | 13+ Years | Relocation\u2011ready | Anabin H+ · EU Blue Card"
    assert headline_for(base, ["IN"], FACTS, PROFILE_TEXT) == base


def test_learning_skills_never_lead():
    p = profile()
    p["skills"] = [{"category": "Languages", "items": ["Java", "Python (learning)", "SQL"]}]
    resume, _, _ = tailor_local(p, "Python Backend Engineer", "Python, Django, Python everywhere", countries=["IN"])
    assert resume["skills"][0]["items"][-1] == "Python (learning)"


def test_group_tailor_local_rejects_only_foreign_ids(authed, settings):
    from .test_groups import seed_jobs
    from .test_candidate import PROFILE_FORM
    from .test_app import post
    seed_jobs(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    r = post(authed, "/groups/java-india/tailor-local", {"job_ids": ["9999"]}, page="/groups")
    assert r.headers["location"] == "/groups" and "None of the selected jobs" in authed.get("/groups").text


def test_no_chrome_leaves_no_internal_keys(authed, app, settings, monkeypatch):
    import json
    from app import db
    from app.pdfgen import PdfError
    from .test_app import post, seed
    from .test_candidate import PROFILE_FORM

    def no_chrome(resume):
        raise PdfError("PDF export needs Google Chrome")
    monkeypatch.setattr("app.main.build_pdf", no_chrome)
    seed(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    post(authed, "/jobs/1/tailor-local", page="/jobs/1")
    with db.session(settings) as conn:
        resume = json.loads(conn.execute("SELECT resume_json FROM tailored").fetchone()[0])
    assert "_ats_keywords" not in resume and all("_scores" not in e for e in resume["experience"])


def test_any_ai_provider_gets_the_relocation_headline(authed, app, settings):
    from app import db
    from app.models import Job, Profile
    from app.pipeline import classify
    from .conftest import TAILORED, FakeClient
    from .test_app import post
    from .test_candidate import PROFILE_FORM
    db.init_db(settings)
    with db.session(settings) as conn:
        db.save_job(conn, classify(Job(source="ashby", external_id="de1", title="Senior Backend Engineer", company="Acme",
                                       url="https://x.test/1", location="Berlin", countries="DE",
                                       description="Java, Kafka. We offer visa sponsorship and relocation."),
                                   Profile(), None))
    form = dict(PROFILE_FORM, **{"edu-0-details": "CGPA 9.1 · Anabin H+ · EU Blue Card"})
    post(authed, "/me", form, page="/me")
    post(authed, "/me/preferences", {"facts": "Open to relocation to the EU"}, page="/me")
    fake = FakeClient(TAILORED)                      # an AI that ignores the headline instruction
    app.state.llm_factory = lambda key: fake
    loc = post(authed, "/jobs/1/tailor", page="/jobs/1").headers["location"]
    page = authed.get(loc).text
    assert "Relocation‑ready" in page and "Anabin H+ · EU Blue Card" in page
    assert headline_for("X | Relocation-ready | Anabin H+", ["DE"], "Open to relocation", "Anabin H+") == \
        "X | Relocation-ready | Anabin H+"          # never duplicated


from app.local_tailor import headline_for  # noqa: E402
