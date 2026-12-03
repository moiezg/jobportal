"""'Gap -> Fix' summary of a tailored resume: what the posting asks for, what your master material showed,
and what this resume shows now.

  before   the ATS keyword check run on your saved profile (or the master resume text when there is no profile)
  after    the same check on the tailored resume
  pct      share of the posting's keywords the resume shows (plain count, so it matches the bar)
Keyword segments (each posting keyword lands in exactly one):
  shown      already in the master, still shown
  now_shown  you had it (profile facts, role extras, or a tool that evidences a generic term) and now it's shown
  hidden     in your profile but this resume doesn't show it
  missing    not in your profile at all: never added, labelled "not in profile"
Requirement rows come from the AI's `requirements` when present, else from the keywords. States are
'full' / 'partial' / 'none'. Nothing here invents a skill: it only compares texts.
"""
from __future__ import annotations

import json
import re

from .ats_score import _present, ats_check, flatten, named_terms
from .diffview import KEPT, REWRITTEN, _company_key, _norm, _similar
from .scoring import skills_in
from .synonyms import GENERIC, evidence, generic_terms_in, literal

_STOP = {"with", "and", "the", "for", "from", "into", "experience", "years", "strong", "knowledge", "using", "of",
         "in", "on", "a", "an", "to", "or", "solid", "good", "deep", "proven", "production", "building", "build",
         "working", "work", "ability", "skills", "understanding", "hands", "hands-on", "plus"}
MAX_ROWS = 10


def before_resume(profile: dict, master_text: str) -> dict:
    """What your master material shows: the saved profile (visible roles, bullets only), else the resume text."""
    roles = [e for e in profile.get("experience") or [] if not e.get("hide")]
    if roles:
        return dict(profile, experience=roles)
    return {"summary": master_text or ""}


def _key(k: str) -> str:
    return k.strip().lower()


def keyword_segments(before: dict, after: dict) -> dict:
    """Split the posting's keywords (same list in both checks) into shown / now_shown / hidden / missing."""
    b_present = {_key(k) for k in before["present"]}
    b_have = {_key(k) for k in before["not_shown"]}
    a_have = {_key(k) for k in after["not_shown"]}
    seg = {"shown": [], "now_shown": [], "hidden": [], "missing": []}
    seen = set()
    for k in list(after["present"]) + list(after["not_shown"]) + list(after["missing"]):
        lk = _key(k)
        if lk in seen:
            continue
        seen.add(lk)
        if k in after["present"]:
            seg["shown" if lk in b_present else "now_shown"].append(k)
        elif lk in b_present or lk in b_have or lk in a_have:
            seg["hidden"].append(k)
        else:
            seg["missing"].append(k)
    return seg


def _pct(n: int, total: int) -> int:
    return round(100 * n / total) if total else 0


def terms_of(requirement: str) -> list[str]:
    """Checkable terms in a requirement: known skills, generic capabilities, named tools (e.g. 'Go', 'CQRS')."""
    terms = list(skills_in(requirement))
    low = {t.lower() for t in terms}
    for g in generic_terms_in(requirement):
        if g.lower() not in low:
            terms.append(g)
            low.add(g.lower())
    for w in named_terms(requirement):
        if w.lower() not in low:
            terms.append(w)
            low.add(w.lower())
    return terms


def _has(term: str, text: str) -> bool:
    if term in GENERIC:
        return literal(term, text) or bool(evidence(term, text))
    return _present(term, text, set(skills_in(text)))


def state(requirement: str, text: str) -> str:
    """'full' / 'partial' / 'none': how much of a requirement the text shows."""
    terms = terms_of(requirement)
    if terms:
        got = sum(_has(t, text) for t in terms)
        return "full" if got == len(terms) else ("partial" if got else "none")
    words = [w for w in re.findall(r"[a-z][a-z+#./-]{2,}", requirement.lower()) if w not in _STOP]
    if not words:
        return "none"
    norm = f" {_norm(text)} "
    share = sum(f" {_norm(w)} " in norm for w in words) / len(words)
    return "full" if share >= 0.75 else ("partial" if share >= 0.34 else "none")


_AI_STATE = {"covered": "full", "partial": "partial", "gap": "none"}


def _bullet_for(requirement: str, ev: str, diffs: list[dict]) -> str | None:
    """Anchor of the tailored bullet that now covers a requirement: the AI's evidence line, else a term match.
    Open (recent) roles and changed bullets first, so the link lands on what tailoring did."""
    rows = [r for d in diffs for r in d["rows"]]
    opened = {r["anchor"] for d in diffs if d.get("open") for r in d["rows"]}
    rows.sort(key=lambda r: (r["anchor"] not in opened, r["status"] == "Kept"))   # stable within each group
    if ev and ev.lower() not in ("none", "skills"):
        best = max(rows, key=lambda r: _similar(ev, r["after"]), default=None)
        if best is not None and _similar(ev, best["after"]) >= 0.6:
            return best["anchor"]
    terms = terms_of(requirement)
    if not terms:
        return None
    for want_all in (True, False):
        for r in rows:
            hits = [t for t in terms if _has(t, r["after"])]
            if hits and (not want_all or len(hits) == len(terms)):
                return r["anchor"]
    return None


def requirement_rows(reqs: list[dict], seg: dict, before_text: str, after_text: str, profile_text: str,
                     diffs: list[dict]) -> tuple[list[dict], int, str]:
    """([{label, before, after, verdict, anchor}], hidden-by-cap count, source 'ai' | 'keywords')."""
    rows = []
    if reqs:
        source = "ai"
        for r in reqs:
            label = str(r.get("requirement") or "").strip()
            if not label:
                continue
            after = _AI_STATE.get(r.get("status"), state(label, after_text))
            rows.append({"label": label, "before": state(label, before_text), "after": after,
                         "ev": str(r.get("evidence") or "")})
    else:
        source = "keywords"
        picks = ([(k, "full", "none") for k in seg["now_shown"][:4]] + [(k, "full", "full") for k in seg["shown"][:3]]
                 + [(k, "none", None) for k in seg["hidden"][:3]] + [(k, "none", "none") for k in seg["missing"][:4]])
        for k, after, before in picks:
            if before is None:                                  # hidden now: was it shown in the master?
                before = "full" if _has(k, before_text) else "none"
            rows.append({"label": k, "before": before, "after": after, "ev": ""})
    extra = max(0, len(rows) - MAX_ROWS) if source == "ai" else (
        sum(len(v) for v in seg.values()) - len(rows))
    rows = rows[:MAX_ROWS]
    for r in rows:
        if r["after"] == "full":
            r["verdict"] = "covered"
        elif r["after"] == "partial":
            r["verdict"] = "partial"
        elif profile_text and state(r["label"], profile_text) != "none":
            r["verdict"] = "not shown"                          # you have it; this resume doesn't show it
        else:
            r["verdict"] = "gap"                                # not in your profile: stays a gap
        ev = r.pop("ev")
        r["anchor"] = _bullet_for(r["label"], ev, diffs) if r["after"] != "none" else None
    return rows, extra, source


def _summary_change(profile: dict, tailored: dict) -> str | None:
    after = str(tailored.get("summary") or "").strip()
    before = str(profile.get("summary") or "").strip()
    if not after:
        return None
    if not before:
        return "new"
    if _similar(after, before) >= KEPT and len(_norm(after)) >= 0.9 * len(_norm(before)):
        return "kept"
    if set(_norm(after).split()) <= set(_norm(before).split()):
        return "shortened"
    return "rewritten"


def change_counts(profile: dict, tailored: dict, diffs: list[dict]) -> dict:
    """rewritten / moved up / trimmed / from role extras / summary, from the role-by-role diff."""
    extras = {}
    for e in profile.get("experience") or []:
        extras.setdefault(_company_key(e.get("company", "")), []).extend(e.get("extra") or [])
    rewritten = moved = trimmed = from_extras = 0
    for i, d in enumerate(diffs):
        rewritten += d["counts"].get("Rewritten", 0)
        trimmed += len(d["removed"])
        kept = [r["src"] for r in d["rows"] if r.get("src") is not None]
        order = sorted(kept)
        moved += sum(1 for pos, src in enumerate(kept) if pos < order.index(src))
        role_extras = extras.get(_company_key(d.get("company", "")), [])
        from_extras += sum(1 for r in d["rows"] if r["status"] == "New"
                           and any(_similar(r["after"], x) >= REWRITTEN for x in role_extras))
    return {"rewritten": rewritten, "moved_up": moved, "trimmed": trimmed, "from_extras": from_extras,
            "summary": _summary_change(profile, tailored)}


def _numbers(before: dict, after: dict, reqs: list[dict]) -> dict:
    seg = keyword_segments(before, after)
    total = sum(len(v) for v in seg.values())
    shown_before = len(seg["shown"]) + sum(1 for k in seg["hidden"] if _key(k) in {_key(x) for x in before["present"]})
    gaps = (sum(1 for r in reqs if r.get("status") == "gap") if reqs else len(seg["missing"]))
    return {"seg": seg, "total": total, "shared": total - len(seg["missing"]), "before": _pct(shown_before, total),
            "after": _pct(len(seg["shown"]) + len(seg["now_shown"]), total), "gaps": gaps}


def added_since(seg: dict, notes: dict) -> list[str]:
    """Hidden keywords the profile didn't have when this resume was made (the local engine listed them as gaps):
    the resume is older than the profile, not worse than it. Tailoring again will show them."""
    then_gaps = {str(g) for g in (notes or {}).get("gaps") or []}
    return [k for k in seg["hidden"] if f"{k} is asked for in the posting" in then_gaps]


def mini(profile: dict, master_text: str, tailored: dict, notes: dict, job_title: str, job_text: str,
         profile_text: str) -> dict:
    """Just the numbers for the pill on job cards: {before, after, gaps, total, shared}. shared = posting keywords
    you have at all; with none, before/after are 0 by definition and the pill says so instead of 'ATS 0->0'."""
    b = ats_check(before_resume(profile, master_text), job_title, job_text, profile_text)
    a = ats_check(tailored, job_title, job_text, profile_text)
    n = _numbers(b, a, (notes or {}).get("requirements") or [])
    return {k: n[k] for k in ("before", "after", "gaps", "total", "shared")}


def gap_fix(profile: dict, master_text: str, tailored: dict, notes: dict, job_title: str, job_text: str,
            profile_text: str, diffs: list[dict], after_check: dict | None = None) -> dict:
    before_res = before_resume(profile, master_text)
    b = ats_check(before_res, job_title, job_text, profile_text)
    a = after_check or ats_check(tailored, job_title, job_text, profile_text)
    reqs = (notes or {}).get("requirements") or []
    n = _numbers(b, a, reqs)
    rows, more, source = requirement_rows(reqs, n["seg"], flatten(before_res), flatten(tailored), profile_text, diffs)
    return dict(n, rows=rows, more_rows=more, source=source, counts=change_counts(profile, tailored, diffs),
                added_since=added_since(n["seg"], notes),
                bar=bar_segments(n["seg"]), basis="saved profile" if before_res.get("experience") else "master resume")


def bar_segments(seg: dict) -> list[dict]:
    """[{kind, n, x, w}] for a 0-100 SVG viewBox; boundaries are rounded cumulatively so widths sum to 100."""
    total = sum(len(v) for v in seg.values())
    out, cum = [], 0
    for kind in ("shown", "now_shown", "hidden", "missing"):
        n = len(seg[kind])
        x = round(100 * cum / total) if total else 0
        cum += n
        if n:
            out.append({"kind": kind, "n": n, "x": x, "w": round(100 * cum / total) - x})
    return out


# ---- page helpers (one profile load per page, one query for all cards) ----------------------------------

_MINI_CACHE: dict[tuple, dict] = {}


def _inputs(conn) -> tuple[dict, str, str]:
    from . import candidate, db
    return (candidate.load_profile(conn), (db.get_setting(conn, "master_resume", "") or ""),
            candidate.scoring_facts(conn))


def for_page(conn, resume: dict, notes: dict, job_title: str, job_text: str, diffs: list[dict],
             after_check: dict | None = None) -> dict:
    profile, master, facts = _inputs(conn)
    return gap_fix(profile, master, resume, notes, job_title, job_text, facts, diffs, after_check)


def minis(conn, jobs) -> dict[int, dict]:
    """{job_id: {before, after, gaps, tid}} for the latest tailored resume of each listed job (one query)."""
    by_id = {j["id"]: j for j in jobs}
    if not by_id:
        return {}
    marks = ",".join("?" * len(by_id))
    rows = conn.execute(
        f"SELECT id, job_id, resume_json, notes_json FROM tailored WHERE id IN "
        f"(SELECT MAX(id) FROM tailored WHERE job_id IN ({marks}) GROUP BY job_id)", list(by_id)).fetchall()
    if not rows:
        return {}
    profile, master, facts = _inputs(conn)
    stamp = hash((json.dumps(profile, sort_keys=True), master, facts))
    out = {}
    for r in rows:
        job = by_id[r["job_id"]]
        key = (r["id"], stamp, job["title"], hash(job["description"] or ""))
        hit = _MINI_CACHE.get(key)
        if hit is None:
            if len(_MINI_CACHE) > 2000:
                _MINI_CACHE.clear()
            hit = _MINI_CACHE[key] = dict(mini(profile, master, json.loads(r["resume_json"]),
                                               json.loads(r["notes_json"] or "{}"), job["title"],
                                               job["description"] or "", facts), tid=r["id"])
        if hit["total"]:                     # nothing measurable in the posting: no pill at all
            out[r["job_id"]] = hit
    return out
