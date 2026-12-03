import pytest

from app.geo import india_eligibility
from app.matching import evaluate
from app.models import Job, Profile


@pytest.mark.parametrize("text,status", [
    ("We are hiring globally. Work from anywhere.", "open"),
    ("This role is open to US based applicants only.", "excluded"),
    ("Candidates must be located in the United States or Canada.", "excluded"),
    ("You must be eligible to work in the U.S. on an ongoing basis.", "excluded"),
    ("Remote (US only)", "excluded"),
    ("You need the right to work in the UK.", "excluded"),
    ("Candidates must reside in one of the following cities: Bangalore, Hyderabad.", "open"),
    ("Must be located in India or Singapore.", "open"),
    ("We work in CET timezone (+/- 3 hours).", "doubtful"),
    ("Benefits include a 401(k) match.", "doubtful"),
    ("We can't hire in the following countries: Brazil.", "excluded"),
])
def test_india_eligibility(text, status):
    assert india_eligibility("Anywhere in the World", text)[0] == status


def test_listed_india_wins_and_matching_uses_the_text():
    assert india_eligibility("Remote", "US only", "IN,US")[0] == "listed"
    job = Job(source="wwr", external_id="1", title="Senior Backend Engineer", company="X", url="https://x",
              location="Anywhere in the World", work_mode="remote", remote_scope="worldwide",
              description="Great team. US based applicants only.")
    match, reason = evaluate(job, Profile())
    assert match == 0 and "US based applicants only" in reason
    job.description = "Great team, fully distributed, work from anywhere."
    assert evaluate(job, Profile())[0] == 1


def test_region_in_title_excludes():
    assert india_eligibility("Anywhere in the World", "Great team.", "", "Enterprise Platform Engineer, EMEA")[0] == "excluded"
    assert india_eligibility("Anywhere", "Great team.", "", "Backend Engineer (US)")[0] == "excluded"
    assert india_eligibility("Anywhere", "Great team.", "", "Backend Engineer, APAC / India")[0] == "open"
    assert india_eligibility("Anywhere", "Great team.", "", "Senior Backend Engineer")[0] == "open"
