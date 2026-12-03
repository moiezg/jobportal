import io

from docx import Document

from app.llm import Provider
from app.tailor import COVER_TOOL, TailorError, cover_prompt, write_cover_letter

from .conftest import MASTER, TAILORED, FakeClient
from .test_app import post, seed

LETTER = {"greeting": "Dear Hiring Team at Acme GmbH,",
          "paragraphs": ["Your payments platform needs reliable backend engineering.",
                         "At PayCo I built payment APIs in Java handling 2M requests per day and cut p99 latency by 35%."],
          "closing": "Kind regards,", "gaps": ["Kubernetes is requested"]}


def claude(name="Claude"):
    return Provider("anthropic", name, "claude-sonnet-5-5", "k", "", "")


def test_cover_prompt_forms():
    p = cover_prompt(MASTER, "Senior Backend Engineer", "Acme", "Java role")
    assert p.kind == "cover" and p.tool is COVER_TOOL and "<candidate_facts>" in p.user
    assert "submit_cover_letter tool" in p.system and "submit_cover_letter tool" not in p.json_system


def test_cover_letter_flags_invented_facts_but_not_the_company():
    invented = dict(LETTER, paragraphs=LETTER["paragraphs"] + ["I also led 40 engineers at Globex using Rust."])
    fake = FakeClient(invented)
    res, failures = write_cover_letter([claude()], lambda key: fake, None, MASTER,
                                       "Senior Backend Engineer", "Acme GmbH", "We use Rust.")
    assert failures == [] and res.resume["paragraphs"][-1].startswith("I also led")
    text = " ".join(res.warnings)
    assert "40" in text and "Globex" in text and "Rust" in text and "Acme" not in text
    assert res.gaps == ["Kubernetes is requested"]
    assert fake.calls[0]["tool_choice"]["name"] == "submit_cover_letter"


def test_empty_letter_falls_through_and_needs_facts():
    empty = FakeClient({"greeting": "Hi", "paragraphs": [], "closing": "Bye"})
    good = FakeClient(LETTER)
    clients = {"k1": empty, "k2": good}
    providers = [Provider("anthropic", "Claude key 1", "m", "k1", "", ""),
                 Provider("anthropic", "Claude key 2", "m", "k2", "", "")]
    try:
        write_cover_letter(providers, lambda key: clients[key], None, MASTER, "t", "c", "d")
        raise AssertionError("expected all providers to fail: bad output skips the same provider's other keys")
    except TailorError as exc:
        assert "empty cover letter" in str(exc)
    try:
        write_cover_letter(providers, lambda key: good, None, "  ", "t", "c", "d")
        raise AssertionError("expected missing facts error")
    except TailorError as exc:
        assert "My profile" in str(exc)


def test_cover_letter_flow_download_and_shared_cap(authed, app, settings):
    seed(settings)
    fake = FakeClient(LETTER)
    app.state.llm_factory = lambda key: fake
    r = post(authed, "/jobs/1/cover-letter", {}, page="/jobs/1")
    assert r.headers["location"] == "/me"                      # no facts yet
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    assert "Write cover letter" in authed.get("/jobs/1").text

    r = post(authed, "/jobs/1/cover-letter", {"instructions": "Keep it short"}, page="/jobs/1")
    assert r.status_code == 303 and r.headers["location"].startswith("/cover/")
    assert "For this cover letter: Keep it short" in fake.calls[0]["messages"][0]["content"]
    page = authed.get(r.headers["location"]).text
    assert "Dear Hiring Team at Acme GmbH," in page and "Kubernetes is requested" in page
    assert "Earlier letters" in authed.get("/jobs/1").text

    dl = authed.get(r.headers["location"] + "/download.docx")
    assert dl.status_code == 200 and "Cover_letter" in dl.headers["content-disposition"]
    assert "2M requests per day" in "\n".join(p.text for p in Document(io.BytesIO(dl.content)).paragraphs)

    resume_fake = FakeClient(TAILORED)
    app.state.llm_factory = lambda key: resume_fake
    for _ in range(2):                                          # cap is 3 in tests, shared with tailoring
        assert post(authed, "/jobs/1/tailor", {}, page="/jobs/1").headers["location"].startswith("/tailored/")
    capped = post(authed, "/jobs/1/cover-letter", {}, page="/jobs/1")
    assert capped.headers["location"] == "/jobs/1" and "Daily limit" in authed.get("/jobs/1").text
    assert authed.get("/cover/999").status_code == 404
