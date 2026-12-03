"""Your structured profile and standing tailoring preferences (My profile page).

The profile is the source of facts for tailoring once it has at least one job; otherwise the
free-text master resume is used. Preferences are added to every tailoring's instructions.
"""
from __future__ import annotations

import re

from . import db

PROFILE_KEY = "candidate_profile"
PREFS_KEY = "tailoring_prefs"
DRAFT_KEY = "candidate_profile_draft"   # imported from the master resume, not saved yet
IMPORTS_PER_DAY = 5
BLANK_SLOTS = {"experience": 2, "projects": 1, "education": 1}
MAX_ENTRIES = 30
_SHORT, _LONG = 200, 4000
# marks each role's extra facts in the text the AI and the anti-fabrication check read
EXTRA_LABEL = "Additional facts for this role (true; turn into bullets only when the job needs them):"


def _s(form, key: str, limit: int = _SHORT) -> str:
    return str(form.get(key, "") or "").strip()[:limit]


def _lines(text: str) -> list[str]:
    return [ln.strip().lstrip("-•*").strip() for ln in (text or "").splitlines() if ln.strip().lstrip("-•*").strip()]


def load_profile(conn) -> dict:
    p = db.get_setting(conn, PROFILE_KEY, {}) or {}
    return p if isinstance(p, dict) else {}


def load_prefs(conn) -> dict:
    p = db.get_setting(conn, PREFS_KEY, {}) or {}
    return p if isinstance(p, dict) else {}


def _entries(form, prefix: str, fields: tuple[str, ...], long_fields: tuple[str, ...] = (),
             flags: tuple[str, ...] = ()) -> list[dict]:
    out = []
    for i in range(MAX_ENTRIES + max(BLANK_SLOTS.values())):
        entry = {f: _s(form, f"{prefix}-{i}-{f}") for f in fields}
        for f in long_fields:
            entry[f] = _lines(_s(form, f"{prefix}-{i}-{f}", _LONG))
        if any(entry.values()):
            for f in flags:
                if _s(form, f"{prefix}-{i}-{f}"):
                    entry[f] = True
            out.append(entry)
    return out[:MAX_ENTRIES]


def _titled(text: str) -> list[dict]:
    """'Title: text' lines (Key achievements)."""
    out = []
    for line in _lines(text):
        title, sep, body = line.partition(":")
        out.append({"title": title.strip(), "text": body.strip()} if sep else {"title": "", "text": line})
    return out


def profile_from_form(form) -> dict:
    skills = []
    for line in _lines(_s(form, "skills", _LONG)):
        cat, _, items = line.partition(":") if ":" in line else ("Skills", "", line)
        values = [x.strip() for x in items.split(",") if x.strip()]
        if values:
            skills.append({"category": cat.strip() or "Skills", "items": values})
    return {
        "name": _s(form, "name"),
        "headline": _s(form, "headline"),
        "contact": _lines(_s(form, "contact", 1000)),
        "summary": _s(form, "summary", 1500),
        "skills": skills,
        "experience": _entries(form, "exp", ("title", "company", "location", "dates"), ("bullets", "extra"), ("hide",)),
        "projects": _entries(form, "proj", ("name",), ("bullets",)),
        "education": _entries(form, "edu", ("degree", "institution", "dates", "details")),
        "certifications": _lines(_s(form, "certifications", 2000)),
        "key_achievements": _titled(_s(form, "key_achievements", 3000)),
        "languages": _lines(_s(form, "languages", 500)),
        "publications": _lines(_s(form, "publications", 3000)),
    }


def prefs_from_form(form) -> dict:
    length = _s(form, "length")
    english = _s(form, "english")
    return {
        "headline": _s(form, "pref_headline"),
        "emphasise": _s(form, "emphasise", 1500),
        "avoid": _s(form, "avoid", 1500),
        "length": length if length in ("1", "2") else "",
        "english": english if english in ("UK", "US") else "",
        "facts": _s(form, "facts", 2000),
        "dates": "years" if _s(form, "dates") == "years" else "",
    }


def profile_to_form(p: dict) -> dict:
    """The inverse of profile_from_form; used to clean up whatever shape a model returned."""
    def strs(v):
        return [str(x) for x in v] if isinstance(v, list) else []

    def entries(v):
        return [e for e in v if isinstance(e, dict)] if isinstance(v, list) else []

    skills = [s for s in entries(p.get("skills")) if s.get("items")]
    form = {"name": str(p.get("name") or ""), "headline": str(p.get("headline") or ""),
            "contact": "\n".join(strs(p.get("contact"))), "summary": str(p.get("summary") or ""),
            "skills": "\n".join(f"{s.get('category') or 'Skills'}: {', '.join(strs(s.get('items')))}"
                                for s in skills),
            "certifications": "\n".join(strs(p.get("certifications"))),
            "key_achievements": "\n".join(f"{a.get('title')}: {a.get('text')}" if a.get("title") else str(a.get("text") or "")
                                          for a in entries(p.get("key_achievements"))),
            "languages": "\n".join(strs(p.get("languages"))),
            "publications": "\n".join(strs(p.get("publications")))}
    for prefix, key, fields, long_fields in (("exp", "experience", ("title", "company", "location", "dates"),
                                              ("bullets", "extra")),
                                             ("proj", "projects", ("name",), ("bullets",)),
                                             ("edu", "education", ("degree", "institution", "dates", "details"), ())):
        for i, e in enumerate(entries(p.get(key))[:MAX_ENTRIES]):
            for f in fields:
                form[f"{prefix}-{i}-{f}"] = str(e.get(f) or "")
            for f in long_fields:
                form[f"{prefix}-{i}-{f}"] = "\n".join(strs(e.get(f)))
            if e.get("hide"):
                form[f"{prefix}-{i}-hide"] = "1"
    return form


def normalize_profile(p: dict) -> dict:
    return profile_from_form(profile_to_form(p if isinstance(p, dict) else {}))


def skills_text(profile: dict) -> str:
    return "\n".join(f"{s['category']}: {', '.join(s['items'])}" for s in profile.get("skills") or [])


def with_blank_slots(profile: dict) -> dict:
    """Profile plus empty entries so the form always has room to add more."""
    view = dict(profile)
    for key, n in BLANK_SLOTS.items():
        view[key] = list(profile.get(key) or []) + [{} for _ in range(n)]
    return view


_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"


def years_only(dates: str) -> str:
    """'Mar 2025 - Oct 2025' / 'Mar - Oct 2025' -> '2025'; 'Nov 2025 - Present' -> '2025 - Present'."""
    d = re.sub(rf"{_MONTH}\s*([-–—]|to)\s*{_MONTH}\s+(\d{{4}})", r"\2", dates or "", flags=re.I)
    d = re.sub(rf"{_MONTH}\s+(\d{{4}})", r"\1", d, flags=re.I)
    m = re.fullmatch(r"\s*(\d{4})\s*[-–—]\s*(\d{4})\s*", d)
    if m and m.group(1) == m.group(2):
        d = m.group(1)
    return d.strip()


def visible_experience(p: dict) -> list[dict]:
    return [e for e in p.get("experience") or [] if not e.get("hide")]


def profile_text(p: dict, years: bool = False) -> str:
    """The profile as plain resume text (what the model and the anti-fabrication check see).
    Jobs marked 'hide' are left out entirely, so a tailored resume can never mention them."""
    experience = visible_experience(p)
    if not experience:
        return ""
    out = [p.get("name", ""), p.get("headline", ""), " | ".join(p.get("contact") or [])]
    if p.get("summary"):
        out += ["", "Summary", p["summary"]]
    if p.get("skills"):
        out += ["", "Skills", skills_text(p)]
    if p.get("key_achievements"):
        out += ["", "Key achievements"]
        out += [f"- {a['title']}: {a['text']}" if a.get("title") else f"- {a.get('text', '')}"
                for a in p["key_achievements"]]
    out += ["", "Experience"]
    for e in experience:
        head = ", ".join(x for x in (e.get("title"), e.get("company"), e.get("location")) if x)
        dates = years_only(e.get("dates", "")) if years else e.get("dates", "")
        out.append(f"{head} ({dates})" if dates else head)
        out += [f"- {b}" for b in e.get("bullets") or []]
        if e.get("extra"):
            out.append(EXTRA_LABEL)
            out += [f"- {x}" for x in e["extra"]]
    if p.get("projects"):
        out += ["", "Projects"]
        for pr in p["projects"]:
            out.append(pr.get("name", ""))
            out += [f"- {b}" for b in pr.get("bullets") or []]
    if p.get("education"):
        out += ["", "Education"]
        for ed in p["education"]:
            line = ", ".join(x for x in (ed.get("degree"), ed.get("institution")) if x)
            dates = years_only(ed.get("dates", "")) if years else ed.get("dates", "")
            out.append(f"{line} ({dates})" if dates else line)
            if ed.get("details"):
                out.append(ed["details"])
    if p.get("certifications"):
        out += ["", "Certifications"] + [f"- {c}" for c in p["certifications"]]
    if p.get("publications"):
        out += ["", "Publications"] + [f"- {c}" for c in p["publications"]]
    if p.get("languages"):
        out += ["", "Languages"] + [f"- {c}" for c in p["languages"]]
    return "\n".join(out).strip()


def prefs_text(prefs: dict) -> str:
    """Standing instructions added to every tailoring."""
    out = []
    if prefs.get("headline"):
        out.append(f"Use this headline: {prefs['headline']}")
    if prefs.get("emphasise"):
        out.append(f"Emphasise where truthful: {prefs['emphasise']}")
    if prefs.get("avoid"):
        out.append(f"Never include: {prefs['avoid']}")
    if prefs.get("length"):
        out.append("Keep it to one page." if prefs["length"] == "1" else "Keep it to at most two pages.")
    if prefs.get("english"):
        out.append(f"Use {prefs['english']} English spelling.")
    if prefs.get("dates") == "years":
        out.append("Show every date as years only, exactly as given.")
    return "\n".join(out)


def scoring_facts(conn) -> str:
    """Text the match / shortlist scores read: your saved facts, else the unsaved profile draft.
    Scoring is local (nothing goes to an AI), so an unreviewed draft is fine to score with."""
    facts = tailoring_inputs(conn)[0]
    if facts:
        return facts
    draft = db.get_setting(conn, DRAFT_KEY) or {}
    return profile_text(draft.get("profile") or {}) if isinstance(draft, dict) else ""


def tailoring_inputs(conn) -> tuple[str, str, str]:
    """(facts the model may use, standing instructions, which source: 'profile' | 'resume' | '')."""
    prefs = load_prefs(conn)
    facts = profile_text(load_profile(conn), years=prefs.get("dates") == "years")
    source = "profile" if facts else ""
    if not facts:
        facts = (db.get_setting(conn, "master_resume", "") or "").strip()
        source = "resume" if facts else ""
    if facts and prefs.get("facts"):
        facts += "\n\nAdditional facts from the candidate\n" + prefs["facts"]
    return facts, prefs_text(prefs), source


_DOMAIN_WORDS = [(r"payment", "payments"), (r"lending|loan", "lending"), (r"digital[- ]banking|banking", "digital banking"),
                 (r"kafka|event-driven", "Kafka / event-driven architecture"),
                 (r"distributed system|microservice", "distributed microservices"),
                 (r"ecs|eks|kubernetes|terraform", "AWS and Kubernetes migrations"),
                 (r"mentor", "mentoring and code review")]


def suggest_prefs(profile: dict, job_rules) -> dict:
    """Starting values for Tailoring preferences, built only from what is already known (your profile
    and Job rules). Nothing is guessed: a notice period, for example, is left for you to add."""
    text = profile_text(profile) if visible_experience(profile) else ""
    headline = (profile.get("headline") or "").split(" | ")[0].strip()
    emphasise = [label for rx, label in _DOMAIN_WORDS if re.search(rx, text, re.I)]
    facts = []
    homes = [c for c in (job_rules.home_cities or []) if c]
    if homes:
        city = "Bengaluru" if homes[0].lower() in ("bangalore", "bengaluru") else homes[0].title()
        facts.append(f"Based in {city}, India")
    dest = set(job_rules.destination_countries or [])
    regions = [name for name, codes in (("the EU", {"DE", "NL", "FR", "IE", "ES", "EU"}), ("the UK", {"GB"}),
                                        ("Australia", {"AU"}), ("New Zealand", {"NZ"})) if dest & codes]
    if regions:
        joined = ", ".join(regions[:-1]) + (" or " + regions[-1] if len(regions) > 1 else regions[0])
        facts.append(f"Open to relocation to {joined}")
        facts.append("Requires visa sponsorship to work outside India")
    return {"headline": headline, "emphasise": ", ".join(emphasise), "avoid": "", "length": "2",
            "english": "UK", "dates": "", "facts": "\n".join(facts)}


def add_role_fact(profile: dict, role_index: int, fact: str, keyword: str = "") -> dict:
    """Append a true fact to one visible role's extras and list the skill it shows, if not listed yet."""
    p = normalize_profile(profile)
    roles = visible_experience(p)
    if not 0 <= role_index < len(roles):
        raise ValueError("unknown role")
    fact = " ".join(fact.split())[:400]
    role = roles[role_index]
    role.setdefault("extra", [])
    if fact not in role["extra"]:
        role["extra"].append(fact)
    keyword = keyword.strip()[:60]
    if keyword and not any(keyword.lower() == i.lower() for g in p.get("skills") or [] for i in g.get("items") or []):
        p["skills"] = p.get("skills") or []
        group = _skill_group_for(keyword, p["skills"])
        group["items"].append(keyword)
    return p


_GROUP_HINTS = [
    (r"kafka|rabbitmq|redis|sql|postgres|mysql|mongo|cassandra|dynamo|elastic|clickhouse|snowflake|bigquery|spark|"
     r"flink|airflow|dbt|hadoop|sqs|pub/sub|pulsar|kinesis|opensearch", ("messaging", "data", "database")),
    (r"aws|gcp|azure|s3|ec2|eks|ecs|lambda|cloud", ("aws", "cloud")),
    (r"kubernetes|docker|terraform|helm|ansible|jenkins|gitlab|github actions|argo|ci/cd|linux", ("devops", "ci/cd", "cloud")),
    (r"datadog|prometheus|grafana|opentelemetry|new relic|observability|tracing", ("observability",)),
    (r"spring|django|flask|fastapi|express|grpc|graphql|rest|hibernate|junit|react|node", ("framework", "backend")),
    (r"java|kotlin|scala|go$|golang|python|rust|c\+\+|c#|ruby|php|typescript|javascript|bash", ("language",)),
    (r"llm|rag|machine learning|ai|copilot|claude", ("ai",)),
]


def _skill_group_for(keyword: str, groups: list[dict]) -> dict:
    for rx, names in _GROUP_HINTS:
        if re.search(rx, keyword, re.I):
            for g in groups:
                if any(n in (g.get("category") or "").lower() for n in names):
                    return g
    other = next((g for g in groups if (g.get("category") or "").lower() == "other"), None)
    if other is None:
        other = {"category": "Other", "items": []}
        groups.append(other)
    return other
