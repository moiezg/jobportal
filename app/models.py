"""Plain data classes shared across the app."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict

EU27 = [
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
    "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
]
# "EU" is a pseudo-country used when a posting only says "Europe" / "EU" / "EMEA".
DEFAULT_DESTINATIONS = EU27 + ["EU", "GB", "AU", "NZ"]

DEFAULT_TITLE_KEYWORDS = [
    "backend", "back-end", "back end", "software engineer", "software developer",
    "java", "kotlin", "golang", "python", "node", "platform engineer",
    "distributed systems", "api engineer", "sde", "member of technical staff",
]
DEFAULT_EXCLUDE_KEYWORDS = [
    "junior", "jr", "intern", "internship", "trainee", "graduate", "entry level",
    "frontend", "front-end", "front end", "ios", "android", "mobile", "qa", "sdet",
    "data scientist", "data analyst", "designer", "sales", "marketing", "recruiter",
]
ADZUNA_SUPPORTED = ["gb", "us", "at", "au", "be", "br", "ca", "ch", "de", "es", "fr",
                    "in", "it", "mx", "nl", "nz", "pl", "sg", "za"]
DEFAULT_ADZUNA = ["gb", "au", "nz", "de", "nl", "fr", "at", "be", "es", "it", "pl", "in"]


@dataclass
class Profile:
    title_keywords: list[str] = field(default_factory=lambda: list(DEFAULT_TITLE_KEYWORDS))
    exclude_keywords: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDE_KEYWORDS))
    home_cities: list[str] = field(default_factory=lambda: ["bangalore", "bengaluru"])
    destination_countries: list[str] = field(default_factory=lambda: list(DEFAULT_DESTINATIONS))
    adzuna_countries: list[str] = field(default_factory=lambda: list(DEFAULT_ADZUNA))
    ats_boards: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Profile":
        base = cls()
        if not d:
            return base
        for key in base.to_dict():
            val = d.get(key)
            if isinstance(val, list):
                setattr(base, key, [str(x).strip() for x in val if str(x).strip()][:200])
        return base


@dataclass
class Job:
    source: str
    external_id: str
    title: str
    company: str
    url: str
    location: str = ""
    countries: str = ""          # comma separated ISO codes, e.g. "DE,NL"
    work_mode: str = "unknown"   # remote | hybrid | onsite | unknown
    remote_scope: str = "n/a"    # worldwide | restricted | unknown | n/a
    description: str = ""
    posted_at: str | None = None
    explicit_sponsorship: str | None = None   # "visa" if the source itself flags it
    sponsorship: str = "unknown"  # visa | relocation | both | none | unknown
    sponsorship_evidence: str = ""
    uk_sponsor: str = ""          # "" | licensed | possible | not_found
    uk_sponsor_note: str = ""
    match: int = 0                # 0 = no, 1 = fits, 2 = worth a look
    match_reason: str = ""
    applicants: int | None = None     # only sources that publish it (Reed)
    expires_at: str | None = None     # closing date when the source publishes one
    id: int | None = None

    @property
    def country_list(self) -> list[str]:
        return [c for c in self.countries.split(",") if c]
