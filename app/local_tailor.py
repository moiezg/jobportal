"""Tailoring without AI: select and reorder your own words for a job, then fit the PDF to the page limit.

Nothing is rewritten or added, so the result cannot contain made-up facts. Steps:
  * score every bullet, summary sentence, achievement and skill by the job's skills, domains and terms;
  * keep the most relevant bullets per role (recent roles keep more) in relevance order; your extra
    facts for a role ("More facts about this role") compete with its bullets and become bullets when the
    posting asks for what they show;
  * shorten the summary to its most relevant sentences;
  * for roles abroad, add relocation / visa facts you stated to the headline;
  * make sure every posting keyword you have stays visible (ATS / recruiter searches match on words);
  * print the PDF and drop the least relevant bullets until it fits the page limit, never the only
    bullet that carries one of those keywords if another bullet can go instead.
"""
from __future__ import annotations

import copy
import re

from .ats_score import flatten, posting_keywords
from .scoring import DOMAINS, skills_in
from .synonyms import evidence, generic_terms_in, labelled, literal, maps_to

_STOP = set("""about above after again against also among and any are because been before being below between
both but can could does doing down during each few for from further had has have having here how into its
itself just more most must other our ours out over own same should some such than that the their them then
there these they this those through under until very was were what when where which while who whom why will
with would you your team role work working join company years experience strong ability including across within
using build building""".split())
BULLETS_PER_ROLE = [5, 4, 3, 4, 2, 1, 1]          # by recency; later roles keep 1
EXTRA_MIN_SCORE = 2.0      # a role fact must name a skill or domain the posting wants before it can become a bullet
SUMMARY_SENTENCES = 3
ACHIEVEMENTS = 4
EU_CODES = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT",
            "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "EU"}


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z+#.-]{3,}", (text or "").lower()) if w not in _STOP}


class JobLens:
    """What the job cares about, used to score your content."""

    def __init__(self, title: str, description: str):
        text = f"{title}\n{title}\n{description or ''}"[:12000]
        self.skills = skills_in(text)
        self.title_skills = set(skills_in(title or ""))
        self.domains = {d for d, rx in DOMAINS.items() if re.search(rx, text, re.I)}
        self.terms = _terms(text)
        self.keywords = posting_keywords(title, description)
        self.generics = generic_terms_in(text)     # "event streaming", "caching"... the tools you name count too

    def score(self, text: str) -> float:
        own = set(skills_in(text))
        s = sum(3.0 if k in self.title_skills else 2.0 for k in own if k in self.skills)
        s += sum(1.5 for d, rx in DOMAINS.items() if d in self.domains and re.search(rx, text, re.I))
        s += 1.5 * sum(1 for g in self.generics if evidence(g, text) or literal(g, text))
        s += 0.15 * min(len(_terms(text) & self.terms), 10)
        if re.search(r"\d", text):
            s += 0.5                                   # measurable results read better
        return s


def _short(text: str, n: int = 60) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text or "") if s.strip()]


def headline_for(base: str, countries: list[str], facts: str, profile_text: str) -> str:
    """Add relocation facts to the headline for roles outside India, only from what you stated."""
    abroad = [c for c in countries if c and c != "IN"]
    if not abroad:
        return base
    extras = []
    if re.search(r"open to relocation|relocation[- ]ready|relocating", facts + " " + profile_text, re.I) \
            and not re.search(r"relocat", base, re.I):        # an AI may already have added it
        extras.append("Relocation\u2011ready")       # non-breaking hyphen: never split across lines
    if set(abroad) & EU_CODES and re.search(r"anabin\s*h\+", profile_text, re.I) \
            and not re.search(r"anabin", base, re.I):
        blue = " · EU Blue Card" if re.search(r"blue\s*card", profile_text, re.I) else ""
        extras.append(f"Anabin H+{blue}")
    if not extras:
        return base
    # keep the headline to ~2 lines: the main title and the years, then the relocation facts
    segs = [s.strip() for s in base.split(" | ") if s.strip()]
    kept = segs[:1] + [s for s in segs[1:] if re.search(r"\d+\+?\s*years", s, re.I)][:1]
    return " | ".join(kept + extras)


def tailor_local(profile: dict, job_title: str, job_text: str, countries: list[str] | None = None,
                 facts: str = "", profile_text: str = "") -> tuple[dict, list[str], list[str]]:
    """(resume, changes, gaps) for one job, built only from the profile."""
    lens = JobLens(job_title, job_text)
    r = copy.deepcopy(profile)
    changes: list[str] = []

    sents = _sentences(r.get("summary", ""))
    if len(sents) > SUMMARY_SENTENCES:
        keep = [0] + sorted(range(1, len(sents)), key=lambda i: -lens.score(sents[i]))[:SUMMARY_SENTENCES - 1]
        r["summary"] = " ".join(sents[i] for i in sorted(keep))
        changes.append(f"Shortened the summary to the {SUMMARY_SENTENCES} sentences most relevant to this job")

    experience = [e for e in r.get("experience") or [] if not e.get("hide")]
    for i, e in enumerate(experience):
        bullets = e.get("bullets") or []
        cap = BULLETS_PER_ROLE[min(i, len(BULLETS_PER_ROLE) - 1)]
        # your extra facts for this role compete with its bullets, but only when the posting cares about them
        extras = [x for x in e.pop("extra", None) or [] if x not in bullets and lens.score(x) >= EXTRA_MIN_SCORE]
        ranked = sorted(bullets + extras, key=lambda b: -lens.score(b))
        e["bullets"] = ranked[:cap]
        e["_scores"] = [lens.score(b) for b in e["bullets"]]
        for x in e["bullets"]:
            if x in extras:
                why = [k for k in lens.skills if k in set(skills_in(x))]
                reason = f"the posting asks for {', '.join(why[:3])}" if why else "it is relevant to this posting"
                changes.append(f"{e.get('company')}: added \u201c{_short(x)}\u201d from your role facts ({reason})")
        if len(bullets) > cap:
            changes.append(f"{e.get('company')}: kept the {cap} of {len(bullets)} bullets most relevant here")
    r["experience"] = experience

    # keywords the posting asks for that you have: if only a dropped bullet carries one, bring it back
    full_profile = flatten(profile) + "\n" + (profile_text or "")
    wanted = [k for k in lens.keywords if _has(k, full_profile)]
    for k in wanted:
        if _has(k, flatten(r)):
            continue
        for i, e in enumerate(experience):
            original = next((x for x in profile.get("experience") or [] if x.get("company") == e.get("company")
                             and x.get("title") == e.get("title")), None)
            pool = list((original or {}).get("bullets") or []) + list((original or {}).get("extra") or [])
            spare = [b for b in pool if b not in e["bullets"] and _has(k, b)]
            if spare:
                e["bullets"].append(spare[0])
                e["_scores"].append(lens.score(spare[0]))
                changes.append(f"{e.get('company')}: kept a bullet that shows {k}, which the posting asks for")
                break
    r["_ats_keywords"] = wanted

    if r.get("key_achievements"):
        ach = sorted(r["key_achievements"], key=lambda a: -lens.score(f"{a.get('title')} {a.get('text')}"))
        r["key_achievements"] = ach[:ACHIEVEMENTS]

    mine = set()
    for group in r.get("skills") or []:
        items = group.get("items") or []
        mine |= set(skills_in(", ".join(items)))
        # posting keywords you have lead each group; "Python (learning)" never leads, however relevant
        group["items"] = sorted(items, key=lambda it: (bool(re.search(r"\((learning|beginner|basic)", it, re.I)),
                                                       not any(_has(k, it) for k in wanted), -lens.score(it)))
    r["skills"] = sorted(r.get("skills") or [], key=lambda g: (-sum(_has(k, ", ".join(g["items"])) for k in wanted),
                                                               -sum(lens.score(x) for x in g["items"])))
    if r.get("skills"):
        changes.append("Put the skill groups and skills this job asks for first")
        changes += _label_generics(r, lens)

    new_headline = headline_for(r.get("headline", ""), countries or [], facts, profile_text)
    if new_headline != r.get("headline", ""):
        changes.append("Added your relocation facts to the headline (role is outside India)")
        r["headline"] = new_headline

    have = mine | set(skills_in(profile_text))
    gaps = [f"{k} is asked for in the posting" for k in lens.skills if k not in have][:8]
    return r, changes, gaps


NO_LABEL = {"Payments"}           # a domain, not something to write on a skills line
MAX_LABELS = 3


def _label_generics(r: dict, lens: JobLens) -> list[str]:
    """Posting asks for 'caching', you list Redis: rewrite that skill as 'Caching (Redis)' so a search for the
    posting's word finds it. Only ever around a skill you already list; never the bare generic term."""
    notes, done = [], 0
    for g in lens.generics:
        if g in NO_LABEL or done >= MAX_LABELS or literal(g, flatten(r)):
            continue
        for group in r.get("skills") or []:
            items = group.get("items") or []
            hit = next((k for k, it in enumerate(items) if "(" not in it
                        and any(maps_to(g, name) for name in skills_in(it))), None)
            if hit is None:
                continue
            item = items.pop(hit)
            items.insert(0, labelled(g, item))
            notes.append(f"Wrote '{labelled(g, item)}' in your skills: the posting asks for {g.lower()}")
            done += 1
            break
    return notes


def _has(keyword: str, text: str) -> bool:
    if keyword in set(skills_in(text)):
        return True
    return re.search(rf"(?<![\w+#]){re.escape(keyword)}(?![\w+#])", text or "", re.I) is not None


def _sole_carrier(r: dict, i: int, j: int) -> bool:
    """Would dropping bullet j of role i make a protected posting keyword vanish from the resume?"""
    keys = r.get("_ats_keywords") or []
    bullet = r["experience"][i]["bullets"][j]
    carried = [k for k in keys if _has(k, bullet)]
    if not carried:
        return False
    rest = copy.deepcopy(r)
    rest["experience"][i]["bullets"].pop(j)
    text = flatten(rest)
    return any(not _has(k, text) for k in carried)


def _drop_weakest(r: dict) -> str | None:
    """Remove the least relevant bullet, preferring older roles; never a role's last bullet, and never the
    only bullet showing a posting keyword while another bullet can go instead."""
    best = None
    n = len(r["experience"])
    for protect in (True, False):
        for i, e in enumerate(r["experience"]):
            if len(e.get("bullets") or []) <= 1:
                continue
            for j in range(len(e["bullets"]) - 1, -1, -1):    # weakest first: bullets are in relevance order
                if protect and _sole_carrier(r, i, j):
                    continue
                weight = e["_scores"][j] - 0.4 * (n - i)      # older roles give way first
                if best is None or weight < best[0]:
                    best = (weight, i, j)
                break
        if best is not None:
            break
    if best is None:
        return None
    _, i, j = best
    e = r["experience"][i]
    e["bullets"].pop(j)
    e["_scores"].pop(j)
    return e.get("company")


def fit_pages(resume: dict, max_pages: int, render) -> tuple[dict, int, list[str]]:
    """Trim until `render(resume) -> (pdf, pages)` fits. Returns (resume, pages, notes)."""
    notes: list[str] = []
    r = copy.deepcopy(resume)
    for e in r.get("experience") or []:           # AI results and edited resumes carry no (or stale) scores
        n = len(e.get("bullets") or [])
        e["_scores"] = (list(e.get("_scores") or []) + [0.0] * n)[:n]
    pages = render(_clean(r))[1]
    tries = 0
    while pages > max_pages and tries < 25:
        tries += 1
        company = _drop_weakest(r)
        if company is None:
            if len(r.get("key_achievements") or []) > 2:
                r["key_achievements"].pop()
            elif r.get("publications"):
                r["publications"] = []
                notes.append("Dropped publications to fit the page limit")
            else:
                break
        pages = render(_clean(r))[1]
    if tries:
        notes.append(f"Trimmed the least relevant bullets to fit {max_pages} page{'s' if max_pages > 1 else ''}"
                     f" ({pages} now)")
    return _clean(r), pages, notes


def _clean(r: dict) -> dict:
    out = copy.deepcopy(r)
    out.pop("_ats_keywords", None)
    for e in out.get("experience") or []:
        e.pop("_scores", None)
        e.pop("hide", None)
        e.pop("extra", None)               # role facts are inputs, never printed as-is
    return out
