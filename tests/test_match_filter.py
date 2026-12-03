import re

from app import candidate, db
from app.models import Job, Profile
from app.pipeline import classify
from app.scoring import candidate_from_text, score

from .test_candidate import PROFILE_FORM

HIGH = ("hi1", "Senior Backend Engineer (Java)", "Java, Spring Boot, Kafka, PostgreSQL, AWS, payments platform.")
HIGH2 = ("hi2", "Backend Engineer, Payments", "Java, Spring Boot, Kafka, microservices for payments.")
LOW = ("lo1", "Embedded Software Engineer", "Embedded C, RTOS, AUTOSAR, microcontrollers, CAN bus.")
LOW2 = ("lo2", "Software Engineer, Embedded Firmware", "Firmware, RTOS, microcontrollers, embedded C, CAN bus.")


def seed(settings, with_profile=True):
    db.init_db(settings)
    with db.session(settings) as conn:
        for ext, title, desc in (HIGH, HIGH2, LOW, LOW2):
            db.save_job(conn, classify(Job(source="ashby", external_id=ext, title=title, company=f"Co-{ext}",
                                           url=f"https://x.test/{ext}", location="Bengaluru, India", countries="IN",
                                           work_mode="hybrid", description=desc), Profile(), None))
        if with_profile:
            db.set_setting(conn, candidate.PROFILE_KEY, candidate.profile_from_form(PROFILE_FORM))


def titles(page):
    shown = {t[1] for t in (HIGH, HIGH2, LOW, LOW2)}
    return [t for t in re.findall(r">([^<>]+)</(?:b|div)>", page) if t.strip() in shown]


def test_fixture_scores_straddle_the_default():
    me = candidate_from_text(candidate.profile_text(candidate.profile_from_form(PROFILE_FORM)))
    pct = {t: score({"title": t, "description": d, "match": 1}, me)["pct"] for _, t, d in (HIGH, LOW)}
    assert pct[HIGH[1]] >= 60 > pct[LOW[1]]


def test_default_threshold_hides_low_matches_with_a_count(authed, settings):
    seed(settings)
    page = authed.get("/jobs?view=list").text
    shown = titles(page)
    assert HIGH[1] in shown and LOW[1] not in shown and LOW2[1] not in shown
    assert "Hiding 2 jobs below 60% match" in page and "min_match=0" in page
    assert 'name="min_match"' in page and 'value="60"' in page and "data-mm" in page


def test_zero_shows_all_and_is_remembered(authed, settings):
    seed(settings)
    page = authed.get("/jobs?view=list&min_match=0").text
    assert {HIGH[1], LOW[1], LOW2[1]} <= set(titles(page)) and "Hiding" not in page
    assert "Showing every match %" in page
    later = authed.get("/jobs?view=list").text                    # no param: session value 0 is kept
    assert LOW[1] in titles(later)


def test_values_are_clamped_and_junk_ignored(authed, settings):
    seed(settings)
    assert 'value="100"' in authed.get("/jobs?min_match=250").text
    assert 'value="0"' in authed.get("/jobs?min_match=-5").text
    assert 'value="0"' in authed.get("/jobs?min_match=abc").text       # junk keeps the previous value


def test_unscored_jobs_are_never_hidden(authed, settings):
    seed(settings, with_profile=False)                           # no skills known: pct is None
    page = authed.get("/jobs?view=list").text
    assert {HIGH[1], LOW[1], LOW2[1]} <= set(titles(page)) and "Hiding" not in page


def test_best_fit_sort_and_total_respect_threshold(authed, settings):
    seed(settings)
    page = authed.get("/jobs?view=list&sort=fit&show=all").text
    shown = titles(page)
    assert shown[0] in (HIGH[1], HIGH2[1]) and LOW[1] not in shown


def test_dashboard_respects_threshold_and_section_order(authed, settings):
    seed(settings)
    page = authed.get("/").text
    assert LOW[1] not in page and HIGH[1] in page
    assert page.index("Your applications") < page.index("Top job matches") < page.index("Get set up")   # setup sits at the bottom
    authed.get("/jobs?min_match=0")
    assert LOW[1] in authed.get("/").text


def test_groups_respect_threshold(authed, settings):
    seed(settings)
    page = authed.get("/groups").text
    assert LOW[1] not in page and LOW2[1] not in page and "60%+ match" in page
    authed.get("/jobs?min_match=0")
    assert "60%+ match" not in authed.get("/groups").text


def test_no_inline_styles(authed, settings):
    seed(settings)
    for path in ("/jobs", "/jobs?view=list", "/", "/groups"):
        assert "style=" not in authed.get(path).text, path
