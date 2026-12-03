from app import candidate

from .conftest import TAILORED, FakeClient
from .test_app import post, seed

PROFILE_FORM = {
    "name": "Asha Rao", "headline": "Senior Backend Engineer",
    "contact": "asha@example.com\nBengaluru, India",
    "summary": "Backend engineer with 8 years in payments.",
    "skills": "Languages: Java, Kotlin\nKafka, PostgreSQL",
    "exp-0-title": "Senior Software Engineer", "exp-0-company": "PayCo", "exp-0-dates": "2021-2025",
    "exp-0-bullets": "- Built payment APIs handling 2M requests per day\n\n• Cut p99 latency by 35% with Redis",
    "exp-1-title": "", "exp-1-company": "",                      # blank slot is dropped
    "edu-0-degree": "B.Tech", "edu-0-institution": "NIT Trichy",
    "certifications": "AWS Solutions Architect",
}


def test_profile_form_parsing_and_text():
    p = candidate.profile_from_form(PROFILE_FORM)
    assert p["skills"] == [{"category": "Languages", "items": ["Java", "Kotlin"]},
                           {"category": "Skills", "items": ["Kafka", "PostgreSQL"]}]
    assert len(p["experience"]) == 1
    assert p["experience"][0]["bullets"] == ["Built payment APIs handling 2M requests per day",
                                             "Cut p99 latency by 35% with Redis"]
    text = candidate.profile_text(p)
    assert "Senior Software Engineer, PayCo (2021-2025)" in text and "- Cut p99 latency by 35% with Redis" in text
    assert "B.Tech, NIT Trichy" in text and "AWS Solutions Architect" in text
    assert candidate.profile_text({"name": "No jobs yet"}) == ""      # not usable without experience


def test_prefs_text_and_validation():
    prefs = candidate.prefs_from_form({"pref_headline": "Staff Engineer", "emphasise": "payments",
                                       "avoid": "date of birth", "length": "1", "english": "UK",
                                       "facts": "Notice period: 60 days"})
    text = candidate.prefs_text(prefs)
    assert "Use this headline: Staff Engineer" in text and "Never include: date of birth" in text
    assert "one page" in text and "UK English" in text and "Notice period" not in text   # facts go to the source
    assert candidate.prefs_from_form({"length": "9", "english": "Klingon"}) == \
        {"headline": "", "emphasise": "", "avoid": "", "length": "", "english": "", "facts": "", "dates": ""}


def test_my_profile_page_drives_tailoring(authed, app, settings):
    seed(settings)
    page = authed.get("/me").text
    assert "Fill in this profile" in page and 'name="exp-1-title"' in page   # two blank job slots

    post(authed, "/resume", {"resume_text": "Old resume text, Acme Corp"}, page="/resume")
    assert "Tailoring currently uses your" in authed.get("/me").text

    post(authed, "/me", PROFILE_FORM, page="/me")
    post(authed, "/me/preferences", {"pref_headline": "Staff Backend Engineer", "length": "1",
                                     "facts": "Notice period: 60 days"}, page="/me")
    page = authed.get("/me").text
    assert "uses this profile as the only source" in page and 'value="PayCo"' in page
    assert 'name="exp-2-title"' in page and "Staff Backend Engineer" in page
    assert "Tailoring is using" in authed.get("/resume").text

    fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: fake
    r = post(authed, "/jobs/1/tailor", {"instructions": "Lead with Kafka"}, page="/jobs/1")
    assert r.headers["location"].startswith("/tailored/")
    sent = fake.calls[0]["messages"][0]["content"]
    assert "Built payment APIs handling 2M requests per day" in sent and "Acme Corp" not in sent
    assert "Notice period: 60 days" in sent                       # extra facts are part of the source
    assert "Use this headline: Staff Backend Engineer" in sent and "Keep it to one page." in sent
    assert "For this job: Lead with Kafka" in sent


def test_profile_forms_need_csrf(authed):
    assert authed.post("/me", data={"name": "x"}).status_code == 403
    assert authed.post("/me/preferences", data={"length": "1"}).status_code == 403


def test_preferences_are_prefilled_from_known_facts(authed, settings):
    from app.models import Profile
    p = candidate.profile_from_form(PROFILE_FORM)
    s = candidate.suggest_prefs(p, Profile())
    assert s["headline"] == "Senior Backend Engineer" and "payments" in s["emphasise"]
    assert s["facts"].splitlines() == ["Based in Bengaluru, India",
                                       "Open to relocation to the EU, the UK, Australia or New Zealand",
                                       "Requires visa sponsorship to work outside India"]
    assert "notice" not in s["facts"].lower() and s["english"] == "UK"
    page = authed.get("/me").text
    assert "Pre-filled from your resumes" in page and "Requires visa sponsorship to work outside India</textarea>" in page
    post(authed, "/me/preferences", {"facts": "Notice period: 30 days"}, page="/me")
    page = authed.get("/me").text
    assert "Pre-filled from your resumes" not in page and "Notice period: 30 days" in page
