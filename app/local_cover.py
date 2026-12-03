"""Cover letter without AI, assembled only from your own words.

Every sentence about you is a sentence (or bullet) from your saved profile, chosen by relevance to the
posting; the connecting words make no claims. Relocation / visa lines come from your Tailoring
preferences and only appear for jobs outside India. Skills the posting wants that you don't list are
returned as gaps, never mentioned as yours.
"""
from __future__ import annotations

import re

from .candidate import profile_text, visible_experience
from .local_tailor import JobLens
from .scoring import skills_in

MIN_WORDS, MAX_WORDS = 200, 330      # MIN is a target: a thin profile gives a shorter letter, never padding


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text or "") if s.strip()]


def _as_clause(bullet: str) -> str:
    """'Drove the design ...' -> 'drove the design ...' (keeps acronyms like 'ECS' intact)."""
    b = bullet.strip().rstrip(".")
    if len(b) > 1 and b[0].isupper() and b[1].islower():
        b = b[0].lower() + b[1:]
    return b


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _words(paragraphs: list[str]) -> int:
    return sum(len(p.split()) for p in paragraphs)


def write_local_cover(profile: dict, prefs: dict, job_title: str, company: str, job_text: str,
                      countries: list[str] | None = None) -> dict:
    """{greeting, paragraphs, closing, gaps}: facts only, from the profile and preferences."""
    lens = JobLens(job_title, job_text)
    experience = visible_experience(profile)
    facts_text = profile_text(profile)
    role = job_title.strip() or "this"
    company = company.strip()

    opening = [f"I am applying for the {role} role{f' at {company}' if company else ''}."]
    summary = _sentences(profile.get("summary", ""))
    if summary:
        first = summary[0]
        if not re.match(r"(I|I'm|My|As)\b", first):      # "Senior engineer with ..." -> "I am a senior engineer with ..."
            article = "an" if first[:1].lower() in "aeiou" else "a"
            first = f"I am {article} {_as_clause(first)}."
        opening.append(first)
    current = next((e for e in experience if re.search(r"present", e.get("dates", ""), re.I)), None)
    if current and current.get("title") and current.get("company"):
        opening.append(f"I currently work as {current['title']} at {current['company']}.")

    candidates = []
    order = {e.get("company", ""): i for i, e in enumerate(experience)}
    for i, e in enumerate(experience[:5]):            # evidence from the last five roles, not 2010-era ones
        recency = max(0.0, 2.0 - 0.5 * i)                 # recent roles win ties over 2010-era ones
        for b in e.get("bullets") or []:
            candidates.append((lens.score(b) + recency, e.get("company", ""), b))
    candidates.sort(key=lambda t: -t[0])
    picked: list[tuple[str, str]] = []
    seen_companies: dict[str, int] = {}
    for _score, comp, bullet in candidates:
        if seen_companies.get(comp, 0) >= 2:          # spread the evidence across roles
            continue
        picked.append((comp, bullet))
        seen_companies[comp] = seen_companies.get(comp, 0) + 1
        if len(picked) == 3:
            break

    # "Python (learning)" is an honest note, not a skill to claim
    have = set(skills_in(re.sub(r"[\w.#+/-]+\s*\((?:learning|beginner|basic|familiar)[^)]*\)", "", facts_text,
                                flags=re.I)))
    wanted = lens.skills
    matched = [k for k in wanted if k in have][:8]
    gaps = [k for k in wanted if k not in have][:8]

    def build(evidence: list[tuple[str, str]]) -> list[str]:
        paras = [" ".join(opening)]
        if evidence:
            newest_first = sorted(evidence, key=lambda cb: order.get(cb[0], 99))
            lines, prev = [], None
            for comp, b in newest_first:          # "At Acme, I … At Acme, I …" reads badly: say the company once
                lines.append(f"{'I also' if comp == prev else f'At {comp}, I'} {_as_clause(b)}.")
                prev = comp
            paras.append("The work most relevant to this role: " + " ".join(lines))
        if matched:
            paras.append(f"Your posting asks for {_join(matched)}; each of these is part of the experience "
                         "described in my resume.")
        closing = []
        abroad = [c for c in (countries or []) if c and c != "IN"]
        fact_lines = [ln.strip().rstrip(".") for ln in (prefs.get("facts") or "").splitlines() if ln.strip()]
        reloc = [ln for ln in fact_lines if re.search(r"relocat|visa|sponsor|blue card|work permit", ln, re.I)]
        if abroad and reloc:
            closing.append("On logistics: " + "; ".join(_as_clause(r) for r in reloc) + ".")
        closing.append(f"I would welcome the chance to discuss how my experience fits "
                       f"{company or 'your team'}'s needs.")
        paras.append(" ".join(closing))
        return paras

    paragraphs = build(picked)
    while _words(paragraphs) > MAX_WORDS and len(picked) > 1:
        picked = picked[:-1]
        paragraphs = build(picked)
    extra = [c for c in candidates if (c[1], c[2]) not in picked]
    while _words(paragraphs) < MIN_WORDS and extra:
        nxt = extra.pop(0)
        trial = build(picked + [(nxt[1], nxt[2])])
        if _words(trial) > MAX_WORDS:
            break
        picked.append((nxt[1], nxt[2]))
        paragraphs = trial
    return {"greeting": f"Dear {company + ' ' if company else ''}Hiring Team,", "paragraphs": paragraphs,
            "closing": "Kind regards,", "gaps": [f"{g} is asked for in the posting" for g in gaps]}
