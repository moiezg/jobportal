"""Bulk apply: cluster fitting jobs that one tailored resume can serve.

Jobs are grouped by role family (from title and skills) and by region type, because a resume for
an abroad role states relocation needs that a Bangalore one should not. For each group the page
shows the skills most postings ask for that you have (lead with these) and the ones you lack
(gaps: never claimed). Applications are always submitted by you on the employer's site.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace

from .scoring import Candidate, score, skills_in

FAMILIES = [  # (key, label, title regex, skills that also signal it)
    ("java", "Java / JVM backend", r"\bjava\b|kotlin|spring|jvm|scala", {"Java", "Kotlin", "Spring", "Scala"}),
    ("platform", "Platform / DevOps / SRE", r"platform|devops|sre\b|site reliability|infrastructure|cloud engineer",
     {"Kubernetes", "Terraform", "Docker", "Helm", "ArgoCD"}),
    ("go", "Go backend", r"\bgo(lang)?\b", {"Go"}),
    ("python", "Python backend", r"python|django|flask|fastapi", {"Python", "Django", "Flask", "FastAPI"}),
    ("node", "Node.js / TypeScript backend", r"node|typescript", {"Node.js", "TypeScript"}),
    ("fullstack", "Full-stack", r"full[- ]?stack", {"React"}),
    ("data", "Data engineering", r"data engineer|data platform|analytics engineer", {"Spark", "Airflow", "dbt"}),
    ("ai", "AI / ML engineering", r"\bai\b|machine learning|\bml\b|llm", {"LLM", "Machine learning"}),
]
REGIONS = {"india": "India (Bangalore or remote)", "remote": "Remote, open worldwide",
           "abroad": "Abroad with visa / relocation"}
MIN_SIZE = 2
COMMON_SHARE = 0.4          # a skill is "common" when at least 40% of the group's postings ask for it


@dataclass
class Group:
    key: str
    name: str
    region: str
    jobs: list = field(default_factory=list)
    scores: list = field(default_factory=list)
    lead_with: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    avg_match: int = 0
    avg_shortlist: int = 0

    @property
    def size(self) -> int:
        return len(self.jobs)


def family_of(title: str, skills: list[str]) -> tuple[str, str]:
    for key, label, rx, signal in FAMILIES:
        if re.search(rx, title or "", re.I):
            return key, label
    top = set(skills[:4])
    for key, label, _rx, signal in FAMILIES:
        if top & signal:
            return key, label
    return "backend", "General backend / software"


def region_of(job) -> str:
    countries = (job["countries"] or "").split(",") if job["countries"] else []
    if "IN" in countries:
        return "india"
    if job["work_mode"] == "remote" and job["remote_scope"] == "worldwide":
        return "remote"
    return "abroad"


def build_groups(rows, me: Candidate) -> list[Group]:
    """Groups of 2+ fitting jobs, biggest and most promising first."""
    buckets: dict[str, Group] = {}
    for job in rows:
        s = score(job, me)
        found = skills_in(f"{job['title']}\n{(job['description'] or '')[:6000]}")
        fam, fam_label = family_of(job["title"], found)
        region = region_of(job)
        key = f"{fam}-{region}"
        g = buckets.setdefault(key, Group(key=key, name=f"{fam_label} · {REGIONS[region]}", region=region))
        g.jobs.append(job)
        g.scores.append((s, found))
    groups = []
    for g in buckets.values():
        if g.size < MIN_SIZE:
            continue
        need = Counter(sk for _s, found in g.scores for sk in set(found))
        ranked = sorted(need.items(), key=lambda t: (-t[1], t[0]))      # stable: most asked-for, then A-Z
        common = [sk for sk, n in ranked if n / g.size >= COMMON_SHARE]
        g.lead_with = [sk for sk in common if sk in me.skills][:8]
        g.gaps = [sk for sk in common if sk not in me.skills][:6]
        pcts = [s["pct"] for s, _ in g.scores if s["pct"] is not None]
        chances = [s["shortlist"] for s, _ in g.scores if s["shortlist"] is not None]
        g.avg_match = round(sum(pcts) / len(pcts)) if pcts else 0
        g.avg_shortlist = round(sum(chances) / len(chances)) if chances else 0
        order = sorted(range(g.size), key=lambda i: -(g.scores[i][0]["shortlist"] or 0))
        g.jobs = [g.jobs[i] for i in order]
        g.scores = [g.scores[i] for i in order]
        groups.append(g)
    return sorted(groups, key=lambda g: (-(g.avg_match + g.avg_shortlist) * min(g.size, 10), g.name))


def group_posting(g: Group, max_chars: int = 9000) -> str:
    """A synthetic 'posting' for tailoring one resume to the whole group."""
    lines = [f"This resume will be sent to {g.size} similar roles ({g.name}).",
             "Titles: " + "; ".join(sorted({j['title'] for j in g.jobs}))[:1200],
             "Companies: " + ", ".join(sorted({j['company'] for j in g.jobs}))[:600],
             "Skills most of these postings ask for: " + ", ".join(g.lead_with + g.gaps),
             "", "Most representative posting:", (g.jobs[0]["description"] or "")[:max_chars]]
    return "\n".join(lines)[:max_chars + 3000]


def select_jobs(g: Group, job_ids) -> Group | None:
    """The group narrowed to the posted job ids (ids from other groups are ignored).

    No ids posted -> the whole group. Ids posted but none in this group -> None (caller reports it)."""
    wanted = {int(i) for i in job_ids or [] if str(i).strip().lstrip("-").isdigit()}
    if not wanted:
        return g
    keep = [i for i, j in enumerate(g.jobs) if j["id"] in wanted]
    if not keep:
        return None
    return replace(g, jobs=[g.jobs[i] for i in keep], scores=[g.scores[i] for i in keep])
