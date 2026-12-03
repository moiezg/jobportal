import copy

from app.ats_score import ats_check, posting_keywords, title_words
from app.local_tailor import fit_pages, tailor_local

JOB_TITLE = "Senior Backend Engineer"
JOB_TEXT = """We build payments infrastructure.
Requirements:
- 5+ years with Java and Spring Boot
- Experience with Kafka, PostgreSQL and gRPC
- Knowledge of PCI DSS and SOC2 is a plus
- Hands-on with Rust"""

RESUME = {
    "name": "Asha Rao", "headline": "Senior Backend Engineer — Java · Kafka",
    "contact": ["asha@example.com", "+91 98765 43210"],
    "summary": "Backend engineer with 9 years in payments.",
    "skills": [{"category": "Languages", "items": ["Java", "SQL"]},
               {"category": "Data", "items": ["Kafka", "PostgreSQL"]}],
    "experience": [{"title": "Senior Software Engineer", "company": "PayCo", "dates": "2021-2025",
                    "bullets": ["Built payment APIs in Java and Spring Boot handling 2M requests per day."] * 1
                               + ["Ran Kafka consumers for settlement at scale across " + "many teams " * 30]}],
    "education": [{"degree": "B.Tech", "institution": "NIT"}],
}
PROFILE_TEXT = "Java, Spring Boot, Kafka, PostgreSQL, gRPC services, SOC2 audits"


def test_keywords_buckets_and_parts():
    keys = posting_keywords(JOB_TITLE, JOB_TEXT)
    assert {"Java", "Spring", "Kafka", "PostgreSQL", "gRPC", "Rust"} <= set(keys)
    assert "PCI" in keys and "SOC2" in keys and "API" not in keys
    r = ats_check(RESUME, JOB_TITLE, JOB_TEXT, PROFILE_TEXT)
    assert {"Java", "Kafka", "PostgreSQL", "Spring"} <= set(r["present"])
    assert set(r["not_shown"]) == {"gRPC", "SOC2"}                 # in the profile, not in this resume
    assert "Rust" in r["missing"] and "PCI" in r["missing"]       # never claim these
    assert set(r["parts"]) == {"Keywords", "Title", "Sections", "Contact", "Length"}
    assert r["parts"]["Sections"] == 10 and r["parts"]["Contact"] == 10 and r["parts"]["Title"] == 20
    assert 0 < r["score"] <= 100
    assert "Add 'gRPC': it's in your profile but not in this resume" in r["fixes"]


def test_missing_sections_contact_title_and_stuffing():
    bare = {"name": "X", "headline": "Developer", "contact": ["x"], "experience": [
        {"title": "Dev", "company": "Y", "bullets": ["Java " * 12]}]}
    r = ats_check(bare, "Platform Engineer, Payments", "Must know Java.")
    assert r["sections"]["Summary"] is False and r["parts"]["Contact"] == 0
    assert "Add a Skills section" in r["fixes"] and "Add your email to the contact line" in r["fixes"]
    assert any("title wording" in f for f in r["fixes"])
    assert r["stuffed"] == ["Java"] and r["penalty"] == 5 and any("keyword stuffing" in f for f in r["fixes"])
    assert title_words("Senior Back-end Engineer II (Remote)") == ["backend", "engineer"]


def _profile():
    return {
        "name": "Asha Rao", "headline": "Senior Backend Engineer", "contact": ["a@x.com", "+91 98765 43210"],
        "summary": "Backend engineer.",
        "skills": [{"category": "Languages", "items": ["Java", "Python (learning)"]},
                   {"category": "Data", "items": ["MySQL", "Kafka", "PostgreSQL"]}],
        "experience": [
            {"title": f"Engineer {i}", "company": f"Co{i}", "dates": "2020", "bullets": [
                "Built Java and Kafka services with PostgreSQL and Spring Boot for payments.",
                "Designed gRPC contracts between two services."]}
            for i in range(7)],
        "education": [{"degree": "B.Tech", "institution": "NIT"}],
    }


def test_local_engine_brings_back_a_bullet_that_alone_shows_a_wanted_keyword():
    profile = _profile()
    for e in profile["experience"][:6]:
        e["bullets"] = e["bullets"][:1]                 # only the oldest role (cap 1) mentions gRPC
    naive_kept = profile["experience"][6]["bullets"][:1]
    assert "gRPC" not in " ".join(naive_kept)
    r, changes, _ = tailor_local(profile, "Backend Engineer", "Requirements: Java, Kafka, gRPC, PostgreSQL")
    oldest = r["experience"][6]["bullets"]
    assert any("gRPC" in b for b in oldest) and any("shows gRPC" in c for c in changes)
    skills = r["skills"][0]["items"]
    assert r["skills"][0]["category"] == "Data" and skills[:2] == ["Kafka", "PostgreSQL"]   # asked-for skills lead
    assert ats_check(r, "Backend Engineer", "Requirements: Java, Kafka, gRPC, PostgreSQL")["not_shown"] == []


def test_fit_pages_keeps_the_only_bullet_showing_a_keyword():
    profile = _profile()
    for e in profile["experience"]:
        e["bullets"] = ["Built Java services for payments.", "Wrote internal docs."]
    profile["experience"][1]["bullets"] = ["Built Java services.", "Designed gRPC contracts between services."]
    r, _, _ = tailor_local(profile, "Backend Engineer", "Requirements: Java and gRPC")
    r["experience"][1]["_scores"] = [5.0, -50.0]       # the gRPC bullet looks weakest of all

    def render(res):
        bullets = sum(len(e["bullets"]) for e in res["experience"])
        return b"", 1 + bullets // 9

    fitted, pages, _ = fit_pages(copy.deepcopy(r), 1, render)
    assert pages == 1 and any("gRPC" in b for b in fitted["experience"][1]["bullets"])
    assert "_ats_keywords" not in fitted and all("_scores" not in e for e in fitted["experience"])


def test_tailored_page_shows_ats_card(authed, app, settings):
    from .conftest import MASTER, TAILORED, FakeClient
    from .test_app import post, seed
    seed(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    app.state.llm_factory = lambda key: FakeClient(TAILORED)
    loc = post(authed, "/jobs/1/tailor", {}, page="/jobs/1").headers["location"]
    page = authed.get(loc).text
    assert "ATS check:" in page and "not the employer's actual score" in page and "style=" not in page


def test_skills_list_variants_are_not_stuffing():
    r = dict(RESUME, skills=[{"category": "Frameworks", "items": ["Spring Boot", "Spring Cloud", "Spring Security",
                                                                  "Spring Integration", "Spring Data"] * 2}])
    assert ats_check(r, JOB_TITLE, JOB_TEXT)["stuffed"] == []
