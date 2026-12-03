from app import candidate, db, pdfgen
from app.local_tailor import tailor_local
from app.models import Job, Profile
from app.pipeline import classify

from .test_app import post
from .test_candidate import PROFILE_FORM

REDIS_FACT = "Used Redis for idempotency keys and rate limiting on payment APIs"
FORM = dict(PROFILE_FORM, **{"exp-0-bullets": "Organised team offsites\nBuilt payment APIs handling 2M requests per day",
                             "exp-0-extra": f"{REDIS_FACT}\n- Wrote the on-call runbook"})


def test_extras_round_trip_and_are_marked_in_the_facts_text():
    p = candidate.profile_from_form(FORM)
    assert p["experience"][0]["extra"] == [REDIS_FACT, "Wrote the on-call runbook"]
    assert candidate.normalize_profile(p) == p
    assert candidate.profile_from_form(PROFILE_FORM)["experience"][0].get("extra") in (None, [])   # old shape fine
    text = candidate.profile_text(p)
    assert f"{candidate.EXTRA_LABEL}\n- {REDIS_FACT}" in text
    hidden = candidate.profile_from_form(dict(FORM, **{"exp-0-hide": "1"}))
    assert REDIS_FACT not in candidate.profile_text(hidden)           # hidden roles never reach the AI


def test_full_profile_pdf_does_not_print_extras():
    p = candidate.profile_from_form(FORM)
    html = pdfgen.render_html(dict(p, experience=candidate.visible_experience(p)))   # what /me/preview.pdf prints
    assert "Organised team offsites" in html and REDIS_FACT not in html


def test_local_engine_adds_a_relevant_extra_and_says_so():
    p = candidate.profile_from_form(FORM)
    r, changes, _ = tailor_local(p, "Backend Engineer", "We need Redis and Java for our payments platform.",
                                 ["IN"], "", candidate.profile_text(p))
    bullets = r["experience"][0]["bullets"]
    assert bullets[0] == REDIS_FACT and "extra" not in r["experience"][0]
    assert any("added" in c and "Redis" in c for c in changes)
    r2, changes2, _ = tailor_local(p, "Frontend Engineer", "React and CSS.", ["IN"], "", candidate.profile_text(p))
    assert REDIS_FACT not in r2["experience"][0]["bullets"]          # irrelevant facts stay out
    assert "Wrote the on-call runbook" not in r2["experience"][0]["bullets"]


def test_quick_capture_adds_fact_and_skill_and_redirects_safely(authed, settings):
    db.init_db(settings)
    post(authed, "/me", PROFILE_FORM, page="/me")
    r = post(authed, "/me/fact", {"role": "0", "keyword": "Redis", "fact": REDIS_FACT, "back": "/tailored/7"},
             page="/me")
    assert r.headers["location"] == "/tailored/7"
    with db.session(settings) as conn:
        p = candidate.load_profile(conn)
    assert REDIS_FACT in p["experience"][0]["extra"]
    assert any("Redis" in g["items"] for g in p["skills"])
    r = post(authed, "/me/fact", {"role": "0", "keyword": "gRPC", "fact": "Built gRPC services for payouts",
                                  "back": "https://evil.example/x"}, page="/me")
    assert r.headers["location"] == "/me"                              # never an external redirect
    r = post(authed, "/me/fact", {"role": "0", "keyword": "Rust", "fact": "  short ", "back": "/tailored/7"},
             page="/me")
    assert r.headers["location"] == "/tailored/7" and "Nothing was added" in authed.get("/me").text
    with db.session(settings) as conn:
        p = candidate.load_profile(conn)
    assert not any("Rust" in g["items"] for g in p["skills"])          # no skill without a fact
    assert post(authed, "/me/fact", {"role": "9", "keyword": "Go", "fact": "Wrote Go services",
                                     "back": "/me"}, page="/me").headers["location"] == "/me"
    assert authed.post("/me/fact", data={"role": "0", "fact": REDIS_FACT}).status_code == 403


def test_ats_card_offers_quick_capture(authed, app, settings):
    from .conftest import TAILORED, FakeClient
    db.init_db(settings)
    with db.session(settings) as conn:
        db.save_job(conn, classify(Job(source="ashby", external_id="r1", title="Backend Engineer", company="Acme",
                                       url="https://x.test/1", location="Bengaluru, India", countries="IN",
                                       work_mode="hybrid", description="Java, Kafka, Elixir and Haskell required."),
                                   Profile(), None))
    post(authed, "/me", PROFILE_FORM, page="/me")
    fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: fake
    loc = post(authed, "/jobs/1/tailor", page="/jobs/1").headers["location"]
    page = authed.get(loc).text
    assert 'action="/me/fact"' in page and "I've used Elixir" in page and f'value="{loc}"' in page
