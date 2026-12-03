"""Before -> after view of a tailored resume against your saved profile, role by role.

Each tailored bullet is labelled by its closest original bullet in the same role:
  Kept       nearly identical wording
  Rewritten  clearly based on an original bullet, reworded
  New        not close to any single original bullet (built from that role's other facts, or merged)
Originals that no tailored bullet is based on are listed as Removed.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

KEPT = 0.92
REWRITTEN = 0.45
RECENT_ROLES = 4


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w%$₦+.]+", " ", (text or "").lower())).strip()


def _similar(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    overlap = len(ta & tb) / max(1, min(len(ta), len(tb)))     # reworded bullets keep most of their words
    return max(ratio, 0.85 * overlap)


def _company_key(name: str) -> str:
    return _norm(name).split(" ")[0] if name else ""


def role_diffs(profile: dict, tailored: dict) -> list[dict]:
    """[{title, company, dates, open, rows: [{status, after, before, score, anchor, src}], removed: [str]}]"""
    originals = {}
    for e in profile.get("experience") or []:
        originals.setdefault(_company_key(e.get("company", "")), []).append(e)
    out = []
    for i, e in enumerate(tailored.get("experience") or []):
        sources = originals.get(_company_key(e.get("company", "")), [])
        before = [b for src in sources for b in src.get("bullets") or []]
        used: set[int] = set()
        rows = []
        for k, after in enumerate(e.get("bullets") or []):
            best, best_i = 0.0, -1
            for j, b in enumerate(before):
                s = _similar(after, b)
                if s > best:
                    best, best_i = s, j
            if best >= KEPT:
                status = "Kept"
            elif best >= REWRITTEN:
                status = "Rewritten"
            else:
                status = "New"
            if status != "New" and best_i >= 0:
                used.add(best_i)
            rows.append({"status": status, "after": after, "score": round(best, 2), "anchor": f"b{i}-{k}",
                         "src": best_i if status != "New" and best_i >= 0 else None,
                         "before": before[best_i] if status != "New" and best_i >= 0 else ""})
        removed = [b for j, b in enumerate(before) if j not in used]
        counts = {k: sum(r["status"] == k for r in rows) for k in ("Kept", "Rewritten", "New")}
        out.append({"title": e.get("title", ""), "company": e.get("company", ""), "dates": e.get("dates", ""),
                    "open": i < RECENT_ROLES, "rows": rows, "removed": removed, "counts": counts,
                    "matched_role": bool(sources)})
    return out
