import pytest

from app.geo import infer_countries, infer_remote_scope, infer_work_mode
from app.matching import evaluate
from app.models import Job, Profile
from app.sponsorship import detect_sponsorship
from app.textutil import html_to_text, safe_url


@pytest.mark.parametrize("text,expected", [
    ("We offer visa sponsorship and relocation support for the right candidate.", "both"),
    ("We can sponsor a Skilled Worker visa for exceptional candidates.", "visa"),
    ("Competitive salary and a relocation package to Berlin.", "relocation"),
    ("We do not offer visa sponsorship.", "none"),
    ("Unfortunately we are unable to sponsor visas at this time.", "none"),
    ("Visa sponsorship is not available for this role.", "none"),
    ("We cannot offer sponsorship. Candidates must have the right to work in the UK.", "none"),
    ("Candidates must have the right to work in Germany.", "none"),
    ("Relocation assistance is provided. We don't sponsor visas.", "relocation"),
    ("No relocation assistance is offered.", "none"),
    ("We sponsor visas for engineers. We do not sponsor for support roles.", "unknown"),
    ("Join our team and sponsor a hackathon.", "unknown"),
    ("Great culture, strong engineering team.", "unknown"),
])
def test_sponsorship(text, expected):
    assert detect_sponsorship(text)[0] == expected


def test_sponsorship_explicit_flag_and_evidence():
    kind, ev = detect_sponsorship("Plain text", explicit="visa")
    assert kind == "visa" and "visa" in ev.lower()
    kind, ev = detect_sponsorship("Blah. We offer visa sponsorship. Blah.")
    assert kind == "visa" and "visa sponsorship" in ev


@pytest.mark.parametrize("loc,expected", [
    ("Berlin, Germany", ["DE"]), ("Remote - India", ["IN"]), ("London, UK", ["GB"]),
    ("Remote (EU)", ["EU"]), ("Bangalore, Karnataka", ["IN"]), ("Worldwide", []),
    ("Amsterdam or Berlin", ["NL", "DE"]), ("Greater London", ["GB"]), ("Sydney, NSW", ["AU"]),
    ("Remote, USA", ["US"]), ("Auckland", ["NZ"]), ("", []),
    ("Latin America", ["LATAM"]), ("LATAM", ["LATAM"]), ("North America", ["AMER"]),
])
def test_countries(loc, expected):
    assert infer_countries(loc) == expected


def test_work_mode_and_scope():
    assert infer_work_mode("Berlin (Hybrid)") == "hybrid"
    assert infer_work_mode("Remote - India") == "remote"
    assert infer_work_mode("Berlin", description="This is a fully remote role") == "remote"
    assert infer_work_mode("Berlin", description="Join our office") == "unknown"
    assert infer_work_mode("x", explicit="On-Site") == "onsite"
    assert infer_remote_scope("remote", "Worldwide") == "worldwide"
    assert infer_remote_scope("remote", "Poland") == "restricted"
    assert infer_remote_scope("remote", "", "Candidates must be located in the US.") == "restricted"
    assert infer_remote_scope("remote", "", "We hire anywhere in the world; work from anywhere.") == "worldwide"
    assert infer_remote_scope("hybrid", "Berlin") == "n/a"


def test_html_to_text_and_urls():
    assert html_to_text("&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt;&lt;ul&gt;&lt;li&gt;One&lt;/li&gt;&lt;/ul&gt;") == "Hello world\n\n• One"
    assert "alert" not in html_to_text("<script>alert(1)</script><p>Hi</p>")
    assert safe_url("javascript:alert(1)") == ""
    assert safe_url("https://example.com/x") == "https://example.com/x"


def J(title="Senior Backend Engineer", location="", countries="", mode="unknown", scope="n/a",
      sponsorship="unknown", uk=""):
    return Job(source="t", external_id="1", title=title, company="Co", url="https://x.test",
               location=location, countries=countries, work_mode=mode, remote_scope=scope,
               sponsorship=sponsorship, uk_sponsor=uk)


@pytest.mark.parametrize("job,expected", [
    (J(location="Remote - India", countries="IN", mode="remote"), 1),
    (J(location="Bengaluru", countries="IN", mode="hybrid"), 1),
    (J(location="Pune", countries="IN", mode="hybrid"), 0),
    (J(location="Bangalore", countries="IN", mode="onsite"), 1),
    (J(location="Bangalore", countries="IN", mode="unknown"), 1),
    (J(location="Mumbai", countries="IN", mode="onsite"), 0),
    (J(location="Worldwide", mode="remote", scope="worldwide"), 1),
    (J(location="Berlin", countries="DE", mode="onsite", sponsorship="relocation"), 1),
    (J(location="Berlin", countries="DE", mode="remote", sponsorship="visa"), 1),
    (J(location="Berlin", countries="DE", mode="onsite"), 0),
    (J(location="Sydney", countries="AU", sponsorship="none"), 0),
    (J(location="London", countries="GB", uk="licensed"), 2),
    (J(location="London", countries="GB", sponsorship="visa", uk="licensed"), 1),
    (J(location="Remote, USA", countries="US", mode="remote", scope="restricted"), 0),
    (J(location="Remote", mode="remote", scope="unknown"), 2),
    (J(title="Frontend Engineer", location="Remote - India", countries="IN", mode="remote"), 0),
    (J(title="Junior Backend Engineer", location="Remote - India", countries="IN", mode="remote"), 0),
    (J(title="Pastry Chef", location="Remote - India", countries="IN", mode="remote"), 0),
    (J(location="Auckland", countries="NZ", sponsorship="both"), 1),
    (J(location="Remote - Europe", countries="EU", mode="remote", scope="restricted"), 0),
])
def test_matching_rules(job, expected):
    score, reason = evaluate(job, Profile())
    assert score == expected, (job.title, job.location, reason)
    assert reason
