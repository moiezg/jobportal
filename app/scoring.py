"""Match % for job cards: your rules (fit / worth a look / no) plus overlap between the skills a
posting mentions and the skills in your profile or master resume. Plain heuristics, no AI."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

# display name -> extra spellings (lowercase). Kept to things that show up in backend / platform postings.
SKILLS = {
    "Java": [], "Kotlin": [], "Scala": [], "Go": ["golang"], "Python": [], "Rust": [], "C++": ["cpp"],
    "C#": [".net", "dotnet"], "Ruby": [], "Rails": ["ruby on rails"], "PHP": [], "Elixir": [], "Erlang": [],
    "TypeScript": [], "JavaScript": [], "Node.js": ["node", "nodejs"], "React": ["react.js", "reactjs"],
    "Spring": ["spring boot", "springboot"], "Django": [], "Flask": [], "FastAPI": [], "Express": [],
    "gRPC": [], "GraphQL": [], "REST": ["restful"], "Microservices": ["microservice"],
    "Kafka": [], "RabbitMQ": [], "Pulsar": [], "Kinesis": [], "SQS": [], "Pub/Sub": ["pubsub"],
    "PostgreSQL": ["postgres"], "MySQL": [], "Oracle": [], "SQL Server": ["mssql"], "SQL": [],
    "MongoDB": ["mongo"], "Cassandra": [], "DynamoDB": [], "Redis": [], "Elasticsearch": ["elastic search"],
    "OpenSearch": [], "ClickHouse": [], "Snowflake": [], "BigQuery": [], "Spark": ["apache spark"],
    "Flink": [], "Airflow": [], "dbt": [], "Hadoop": [],
    "AWS": ["amazon web services"], "GCP": ["google cloud"], "Azure": [], "Kubernetes": ["k8s"],
    "Docker": [], "Terraform": [], "Helm": [], "Ansible": [], "Linux": [], "CI/CD": ["ci / cd"],
    "Jenkins": [], "GitHub Actions": [], "GitLab": [], "ArgoCD": ["argo cd"],
    "Prometheus": [], "Grafana": [], "Datadog": [], "OpenTelemetry": [], "New Relic": [],
    "Distributed systems": ["distributed system"], "System design": [], "Event-driven": ["event driven"],
    "Payments": ["payment"], "Fintech": [], "Machine learning": ["ml"], "LLM": ["llms"],
    "Security": [], "OAuth": [], "Observability": [],
    # other specialties, so off-specialty postings read as a mismatch rather than as "few skills named"
    "C/C++": ["c / c++", "embedded c", "c programming"], "RTOS": ["freertos"], "AUTOSAR": [],
    "Firmware": [], "Microcontrollers": ["microcontroller", "mcu", "mcus"], "ASIC": [], "FPGA": [],
    "Verilog": ["systemverilog"], "VHDL": [], "CAN bus": ["can protocol", "can-bus"], "MATLAB": ["simulink"],
    "Embedded Linux": ["linux kernel", "device drivers", "device driver", "yocto"],
    "Android": [], "iOS": [], "Swift": ["swiftui"], "Objective-C": [], "Flutter": ["dart"],
    "React Native": [], "Angular": ["angularjs"], "Vue": ["vue.js", "vuejs"], "CSS": ["html/css", "scss"],
    "SAP": ["abap", "sap hana", "s/4hana"], "Salesforce": ["apex", "lightning web components"],
    "ServiceNow": [], "Unity3D": ["unity engine"], "Unreal Engine": [],
    "Selenium": [], "Cypress": [], "Appium": [], "Playwright": [],
    "PyTorch": [], "TensorFlow": [], "Computer vision": [], "NLP": [],
}

_ALIASES = {}
for name, extra in SKILLS.items():
    for spelling in [name.lower(), *extra]:
        _ALIASES[spelling] = name
# longest first so "spring boot" wins over "spring"; word-ish boundaries that allow C++, C#, .net, CI/CD
_RX = re.compile(r"(?<![\w+#./])(" + "|".join(re.escape(k) for k in sorted(_ALIASES, key=len, reverse=True))
                 + r")(?![\w+#])", re.I)
# spellings that are also ordinary English: only count them when capitalised ("REST API", not "the rest")
_PROSE = {"go", "rest", "spring", "express", "react", "security", "rust", "spark", "helm", "flask", "ml",
          "node", "oracle", "elastic search", "swift", "dart", "firmware", "angular", "apex"}
_SCAN = 6000


def skills_in(text: str) -> list[str]:
    """Known skills mentioned in text, most frequent first."""
    counts: dict[str, int] = {}
    for m in _RX.finditer((text or "")[:_SCAN * 2]):
        word = m.group(1)
        if word.lower() in _PROSE and word.islower():
            continue
        name = _ALIASES[word.lower()]
        counts[name] = counts.get(name, 0) + 1
    return sorted(counts, key=lambda n: -counts[n])


@dataclass
class Candidate:
    """What the scorer knows about you, read from your profile or master resume text."""
    skills: set[str] = field(default_factory=set)
    years: int | None = None
    level: int = 4                       # 1 junior .. 4 senior .. 5 staff/lead .. 6 manager
    domains: set[str] = field(default_factory=set)
    role_words: set[str] = field(default_factory=set)
    families: set[str] = field(default_factory=set)
    text: str = ""


DOMAINS = {
    "fintech": r"fintech|financial services|banking|neobank|digital bank",
    "payments": r"payments?\b|card issuing|acquiring|remittance",
    "lending": r"lending|loans?\b|credit\b|underwriting",
    "trading": r"trading|brokerage|exchange|crypto",
    "ecommerce": r"e-?commerce|marketplace|retail",
    "saas": r"\bsaas\b|b2b software",
    "devtools": r"developer tools|developer productivity|devtools|ci/cd platform",
    "ai": r"\bllms?\b|machine learning|\bai\b|genai",
}
_ROLE = re.compile(r"backend|back-end|software|engineer|developer|java|platform|api|distributed|"
                   r"microservices|payments?|infrastructure|systems|sde|tech lead|staff", re.I)
_LEVELS = [(1, r"\b(intern|internship|junior|jr\.?|graduate|trainee|entry[- ]level)\b"),
           (6, r"\b(manager|head of|director|vp\b|vice president)"),
           (5, r"\b(staff|principal|lead|architect|distinguished)\b"),
           (4, r"\b(senior|sr\.?|sde[ -]?(3|iii|iv|4))\b"),
           (2, r"\b(mid|intermediate|sde[ -]?(1|i)|engineer i\b)")]
_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*\d{0,2}\s*\+?\s*(?:years|yrs)", re.I)
_LANGS = "German|Dutch|French|Spanish|Italian|Polish|Swedish|Danish|Norwegian|Finnish|Portuguese|Japanese|Mandarin|Czech"
_LANG_REQ = re.compile(
    rf"(?:fluen\w*|native|proficien\w*|business[- ]level|\b[BC][12]\b)\W+(?:\w+\W+){{0,4}}?({_LANGS})|"
    rf"({_LANGS})\s+(?:language\s+)?(?:is\s+)?(?:required|mandatory|essential|a must|fluency|speaking)", re.I)


# ---- role families -------------------------------------------------------------------------
# Order matters: specific specialties are checked before the broad backend / generic titles.
FAMILIES = [
    ("gig", "AI-training / annotation gig",
     r"ai trainer|data annotat|annotator|\brlhf\b|data label|ai tutor|coding specialist"),
    ("embedded", "embedded / firmware / hardware",
     r"embedded|firmware|fpga|asic|hardware|silicon|microcontroller|autosar|rtos|\bbsp\b|device driver|vlsi|"
     r"\bdsp\b|robotics|electrical|electronics|mechatronic|automotive software|ecu\b"),
    ("mobile", "mobile", r"android|\bios\b|mobile|flutter|react native|swiftui"),
    ("it_ops", "IT operations / support",
     r"\bit (systems|support|engineer|administrator|operations)|helpdesk|help desk|desktop support|client platform|"
     r"endpoint|system administrator|sysadmin|network engineer|service desk"),
    ("qa", "QA / test", r"\bqa\b|quality assurance|quality engineer|test(ing)? engineer|engineer in test|sdet|"
                        r"tester|test automation"),
    ("security", "security", r"security engineer|appsec|application security|penetration|infosec|cyber|"
                             r"soc analyst|security analyst|security architect"),
    ("sap", "SAP / ERP / CRM", r"\bsap\b|salesforce|servicenow|dynamics 365|oracle (ebs|fusion|apps)|workday|"
                               r"\berp\b|\bcrm\b|abap|guidewire|pega"),
    ("data_science", "data science / ML",
     r"data scien|machine learning|\bml engineer\b|\bai engineer\b|applied scientist|research scientist|"
     r"deep learning|computer vision|\bnlp\b|ai/ml|ml/ai|mlops"),
    ("data_eng", "data engineering", r"data engineer|data platform|analytics engineer|\betl\b|big data|"
                                     r"data warehouse|data pipeline"),
    ("frontend", "frontend", r"front[- ]?end|\bui (engineer|developer)|web developer|react developer|angular|"
                             r"\bvue\b|javascript developer|ux engineer"),
    ("fullstack", "full-stack", r"full[- ]?stack"),
    ("management", "engineering management", r"engineering manager|head of engineering|director of engineering|"
                                              r"\bvp\b|vice president|delivery manager"),
    ("platform", "platform / DevOps / SRE", r"platform|devops|\bsre\b|site reliability|infrastructure|"
                                           r"cloud engineer|kubernetes|reliability engineer"),
    ("backend", "backend", r"back[- ]?end|\bjava\b|spring|kotlin|golang|\bgo\b|server[- ]side|microservice|"
                           r"\bapi\b|payments?|ledger|billing|distributed|integration engineer"),
]
_TEXT_FAMILIES = ("embedded", "mobile", "qa", "data_science", "data_eng", "frontend", "fullstack", "platform",
                  "backend", "gig")
_FAMILY_LABEL = {k: label for k, label, _ in FAMILIES} | {"general": "general software engineering",
                                                           "other": "a different kind of role"}
_FAMILY_RX = {k: re.compile(rx, re.I) for k, _, rx in FAMILIES}
_GENERIC_TITLE = re.compile(r"software|engineer|developer|\bsde\b|programmer|member of technical staff|architect",
                            re.I)
# what in a profile shows experience in a family (stricter than titles: "platform" alone is too common)
_CANDIDATE_SIGNALS = {
    "backend": r"\bback[- ]?end\b|\bjava\b|spring|microservice|\bapi\b|kafka|restful|\bjvm\b",
    "platform": r"kubernetes|terraform|devops|\bsre\b|\bhelm\b|argo ?cd|\beks\b|ci/cd|gitops",
    "fullstack": r"full[- ]?stack",
    "frontend": r"\breact\b|angular|\bvue\b|frontend|front-end|\bcss\b",
    "data_eng": r"data engineer|\bspark\b|airflow|\betl\b|\bdbt\b|snowflake|data warehouse",
    "data_science": r"machine learning|data scien|deep learning|pytorch|tensorflow|model training",
    "mobile": r"android|\bios\b|swift|flutter|react native",
    "embedded": r"embedded|firmware|rtos|microcontroller|autosar|fpga",
    "qa": r"\bqa\b|sdet|selenium|test automation|\btester\b",
    "security": r"security engineer|appsec|penetration|infosec",
    "sap": r"\bsap\b|abap|salesforce",
    "management": r"engineering manager|head of engineering|people manager|line manag",
}
# how well experience in one family carries to another (symmetric; unlisted pairs are unrelated)
_ADJACENT = {
    frozenset({"backend", "platform"}): 0.7, frozenset({"backend", "fullstack"}): 0.6,
    frozenset({"backend", "data_eng"}): 0.6, frozenset({"backend", "management"}): 0.5,
    frozenset({"backend", "security"}): 0.35, frozenset({"backend", "data_science"}): 0.3,
    frozenset({"platform", "data_eng"}): 0.5, frozenset({"platform", "security"}): 0.45,
    frozenset({"platform", "it_ops"}): 0.35, frozenset({"fullstack", "frontend"}): 0.7,
    frozenset({"data_eng", "data_science"}): 0.5, frozenset({"platform", "management"}): 0.4,
}
UNRELATED = 0.1


def job_family(title: str, description: str = "") -> str:
    """The job's role family from its title; a generic title ('Software Engineer') is read from the text."""
    for key, _label, _rx in FAMILIES:
        if _FAMILY_RX[key].search(title or ""):
            return key
    head = (description or "")[:2500]
    # only technical specialties are inferred from the text: a CRM product or a security team mentioned
    # in the description doesn't make the role a SAP / security job
    hits = {k: len(_FAMILY_RX[k].findall(head)) for k in _TEXT_FAMILIES}
    best = max(hits, key=hits.get)
    if best != "backend" and hits[best] >= 3 and hits[best] > hits["backend"] + 1:
        return best
    if hits["backend"] >= 2:
        return "backend"
    return "general" if _GENERIC_TITLE.search(title or "") else "other"


def candidate_families(text: str) -> set[str]:
    hits = {k: len(re.findall(rx, text or "", re.I)) for k, rx in _CANDIDATE_SIGNALS.items()}
    return {k for k, n in hits.items() if n >= 3}


def family_fit(job_fam: str, mine: set[str]) -> float:
    if not mine:
        return 0.6                                  # nothing known about you: neutral
    if job_fam == "general":
        return 0.8 if mine & {"backend", "platform", "fullstack", "data_eng"} else 0.5
    if job_fam == "other":
        return 0.4
    if job_fam in mine:
        return 1.0
    return max((_ADJACENT.get(frozenset({job_fam, f}), UNRELATED) for f in mine), default=UNRELATED)


def _main_family(mine: set[str]) -> str:
    for key in ("backend", "platform", "fullstack", "data_eng", "frontend", "mobile", "embedded", "data_science"):
        if key in mine:
            return key
    return next(iter(mine), "general")


_STACK_WORDS = re.compile(r"\bjava\b|spring|kotlin|\bjvm\b|back[- ]?end|payments?|fintech|banking|lending|"
                          r"platform|distributed|microservices?|kafka|\bapi\b|ledger", re.I)


def level_of(title: str) -> int:
    for level, rx in _LEVELS:
        if re.search(rx, title or "", re.I):
            return level
    return 3


def candidate_from_text(facts: str) -> Candidate:
    if not (facts or "").strip():
        return Candidate()
    # "Python (learning)" / "Rust (beginner)" are honest notes, not skills to match or lead with
    facts = re.sub(r"[\w.#+/-]+\s*\((?:learning|beginner|basic|familiar)[^)]*\)", "", facts, flags=re.I)
    years = [int(n) for n in re.findall(r"(\d{1,2})\s*\+?\s*years", facts, re.I) if 0 < int(n) < 45]
    if re.search(r"\b(tech(nical)? lead|team lead|staff|principal|architect)\b", facts, re.I):
        level = 5                     # has held a lead / staff title somewhere in the history
    elif re.search(r"\bsenior\b|\bsr\.?\s|sde[ -]?(3|iii|iv|4)", facts, re.I):
        level = 4
    else:
        level = level_of(facts[:600])
    return Candidate(
        skills=set(skills_in(facts)),
        years=max(years) if years else None,
        level=level,
        domains={d for d, rx in DOMAINS.items() if re.search(rx, facts, re.I)},
        role_words={w.lower() for w in _ROLE.findall(facts)},
        families=candidate_families(facts),
        text=facts,
    )


def candidate_skills(facts: str) -> set[str]:
    return set(skills_in(facts))


def _required_years(text: str) -> int | None:
    """'5+ years of experience' / 'experience: 7 years'; ignores '14 years in business' and the like."""
    text = text[:_SCAN]
    for m in _YEARS.finditer(text):
        n = int(m.group(1))
        window = text[max(0, m.start() - 60):m.end() + 60].lower()
        if 1 <= n <= 20 and re.search(r"experien|\bexp\b", window):
            return n
    return None


def _age_days(posted) -> float | None:
    if not posted:
        return None
    try:
        then = datetime.fromisoformat(str(posted).replace("Z", "+00:00"))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - then).total_seconds() / 86400)


def score(job, me) -> dict:
    """Match % and estimated shortlist chance for a job (row or Job) against you.

    pct: how well your profile fits the posting (skills, title, domain, experience).
    shortlist: rough chance of passing the first screen; pct adjusted for eligibility, seniority,
    language, visa, competition and posting age. Both are None until your skills are known."""
    me = me if isinstance(me, Candidate) else Candidate(skills=set(me or ()))

    def get(key: str):
        try:
            return job[key]
        except (KeyError, IndexError):
            return None

    title = get("title") or ""
    desc = (get("description") or "")[:_SCAN]
    found = skills_in(f"{title}\n{title}\n{desc}")          # title skills count twice in the ranking
    matched = [s for s in found if s in me.skills]
    ordered = matched + [s for s in found if s not in matched]
    out = {"pct": None, "shortlist": None, "label": "", "why": [], "parts": {},
           "skills": ordered[:3], "extra": max(0, len(ordered) - 3), "matched": set(matched)}
    if not me.skills:
        return out

    fam = job_family(title, desc)
    fam_fit = family_fit(fam, me.families)
    out["family"] = fam
    # title: does the role's specialty match yours, plus a little for your stack named in the title
    stack = {w.lower().replace("-", "") for w in _STACK_WORDS.findall(title)}
    stack_bonus = 0.2 if stack and (fam_fit >= 0.6 or not me.families) else 0.0
    title_fit = min(1.0, 0.8 * fam_fit + stack_bonus)
    # skills: plain coverage of the skills the posting names (title skills count double); when it names
    # only a few, lean on the specialty signal instead of guessing
    title_skills = set(skills_in(title))
    weight = sum(2 if s in title_skills else 1 for s in found[:12])
    got = sum(2 if s in title_skills else 1 for s in found[:12] if s in me.skills)
    coverage = got / weight if weight else 0.0
    confidence = min(1.0, weight / 6.0)
    skills_fit = confidence * coverage + (1 - confidence) * 0.8 * fam_fit
    job_domains = {d for d, rx in DOMAINS.items() if re.search(rx, f"{title} {desc}", re.I)}
    domain_fit = 0.6 if not job_domains else (1.0 if job_domains & me.domains else 0.3)
    req = _required_years(desc)
    if req is None or me.years is None:
        exp_fit = 0.8
    else:
        exp_fit = 1.0 if me.years >= req else (0.6 if me.years >= req - 2 else 0.2)
    raw = 0.55 * skills_fit + 0.20 * title_fit + 0.10 * domain_fit + 0.15 * exp_fit
    # the specialty gates everything: a Java-heavy QA or Salesforce posting is still not your kind of job
    pct = round(100 * raw * (0.5 + 0.5 * fam_fit))
    out["pct"] = max(5, min(pct, 99))
    out["parts"] = {"Skills": round(100 * skills_fit), "Title": round(100 * title_fit),
                    "Domain": round(100 * domain_fit), "Experience": round(100 * exp_fit)}

    chance, why = float(out["pct"]), []

    def adjust(factor: float, reason: str) -> None:
        nonlocal chance
        chance *= factor
        why.append(reason)

    if fam_fit < 0.4:
        adjust(0.3, f"Different specialty: {_FAMILY_LABEL.get(fam, fam)}; your background is "
                    f"{_FAMILY_LABEL.get(_main_family(me.families), 'different')}")
    elif fam_fit < 0.8:
        adjust(0.85, f"Adjacent specialty: {_FAMILY_LABEL.get(fam, fam)}")
    rule = get("match")
    if rule == 2:
        adjust(0.7, "Eligibility (location or visa) is unclear")
    elif rule == 0:
        adjust(0.35, "Outside your rules: location, remote scope or sponsorship don't fit")
    level = level_of(title)
    if level == 1:
        adjust(0.4, "Junior role: you'd likely be screened out as overqualified")
    elif level == 6:
        adjust(0.6, "People-management role: a different track from your experience")
    elif level == 5 and me.level < 5:
        adjust(0.85, "Staff/lead title: one level above your current titles")
    if req and me.years is not None:
        if me.years < req:
            adjust(0.5, f"Asks for {req}+ years; your profile shows {me.years}")
        elif req <= 3 and me.years >= 10:
            adjust(0.85, f"Asks for {req}+ years; you may read as overqualified")
    lang = _LANG_REQ.search(desc)
    if lang:
        name = (lang.group(1) or lang.group(2)).title()
        if name.lower() not in me.text.lower():
            adjust(0.25, f"Requires {name}, which isn't in your profile")
    countries = (get("countries") or "").split(",") if get("countries") else []
    if get("work_mode") == "remote" and get("remote_scope") == "worldwide":
        adjust(0.7, "Open worldwide: a very large applicant pool")
    elif countries and "IN" not in countries:
        adjust(0.75, "Needs visa sponsorship, which narrows the shortlist")
    applicants = get("applicants")
    if isinstance(applicants, int):
        if applicants >= 300:
            adjust(0.5, f"{applicants} people have already applied")
        elif applicants >= 100:
            adjust(0.7, f"{applicants} people have already applied")
        elif applicants < 25:
            adjust(1.1, f"Only {applicants} applicants so far")
    age = _age_days(get("posted_at"))
    if age is not None:
        if age > 30:
            adjust(0.6, "Posted over a month ago: it may be filled")
        elif age > 14:
            adjust(0.8, "Posted over two weeks ago")
        elif age <= 3:
            adjust(1.1, "Posted in the last 3 days: early applicants get read first")
    out["shortlist"] = max(3, min(round(chance), 95))
    out["label"] = "High" if out["shortlist"] >= 60 else ("Medium" if out["shortlist"] >= 35 else "Low")
    out["why"] = why
    return out
