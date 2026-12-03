"""Detect visa-sponsorship / relocation statements in job text, with negation handling.

This is a text heuristic, not a legal check. 'visa', 'relocation' or 'both' means the
posting *says* so; 'none' means it says it will NOT sponsor / needs existing work rights;
'unknown' means the text is silent or contradictory.
"""
from __future__ import annotations

import re

_VISA = re.compile(
    r"""(?:
        visa\s+sponsor\w* |
        sponsor\w*\s+(?:\w+\s+){0,3}?(?:work\s+)?(?:visas?|permits?) |
        (?:work\s+)?(?:visa|permit)s?\s+(?:support|assistance|sponsorship|provided|available|offered) |
        visa\s+(?:and\s+)?relocation |
        sponsorship\s+(?:is\s+|are\s+)?(?:available|provided|offered|possible) |
        (?:we|will|can|able\s+to|happy\s+to|ready\s+to|willing\s+to)\s+(?:also\s+)?sponsor |
        (?:immigration|visa)\s+(?:support|assistance|help|services?) |
        blue\s+card\s+(?:support|sponsor\w*|assistance)
    )""",
    re.I | re.X,
)
_BROAD = re.compile(r"\b(?:visa|work\s+permit|sponsor\w*)\b", re.I)
_RELOC = re.compile(
    r"""(?:
        relocat(?:ion|e)\s+(?:package|assistance|support|bonus|allowance|budget|benefits?|help|
                             services?|stipend|sponsorship|is\s+(?:offered|provided|available|included|supported)) |
        (?:paid|full|generous|comprehensive)\s+relocation |
        (?:offer|offers|offering|provide|provides|providing|include|includes|including)\s+(?:\w+\s+){0,3}relocation |
        help\s+(?:you\s+)?relocat\w+ |
        support\s+(?:you\s+)?(?:with\s+)?(?:your\s+)?relocat\w+
    )""",
    re.I | re.X,
)
_RELOC_BROAD = re.compile(r"\brelocat\w+", re.I)
_RTW = re.compile(
    r"right\s+to\s+work|work\s+authori[sz]ation|(?:eligible|authori[sz]ed|permitted|legally\s+(?:entitled|allowed))\s+to\s+work",
    re.I,
)
_REQUIRE = re.compile(r"\b(?:must|required|need|needs|essential|mandatory|only)\b", re.I)

_NEG_CUE = re.compile(
    r"\b(?:no|not|without|unable|cannot|can't|cant|won't|wont|never|unfortunately|neither|nor)\b|n't\b",
    re.I,
)
_BREAK = re.compile(r"\b(?:but|however|although|though|while|whereas|yet)\b|[;:]", re.I)
_NEG_AFTER = re.compile(
    r"^\s*(?:(?:is|are)\s+not\b|isn't|aren't|(?:is|are)\s+unavailable|will\s+not\s+be|won't\s+be|"
    r"cannot\s+be|can't\s+be|not\s+(?:available|offered|provided)|unavailable)",
    re.I,
)
_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+|•")


def _negated(sentence: str, start: int, end: int) -> bool:
    window = sentence[max(0, start - 60):start]
    tail = _BREAK.split(window)[-1]
    if _NEG_CUE.search(tail):
        return True
    return bool(_NEG_AFTER.match(sentence[end:end + 45]))


def _snip(sentence: str) -> str:
    s = " ".join(sentence.split())
    return s if len(s) <= 220 else s[:217] + "..."


def detect_sponsorship(text: str, explicit: str | None = None) -> tuple[str, str]:
    """Return (kind, evidence). kind: visa | relocation | both | none | unknown."""
    visa_pos: list[str] = []
    visa_neg: list[str] = []
    reloc_pos: list[str] = []
    reloc_neg: list[str] = []
    rtw: list[str] = []

    for sentence in _SPLIT.split(text or ""):
        if not sentence.strip():
            continue
        for m in _VISA.finditer(sentence):
            if _negated(sentence, m.start(), m.end()):
                visa_neg.append(_snip(sentence))
            else:
                visa_pos.append(_snip(sentence))
        for m in _BROAD.finditer(sentence):
            if _negated(sentence, m.start(), m.end()):
                visa_neg.append(_snip(sentence))
        for m in _RELOC.finditer(sentence):
            if _negated(sentence, m.start(), m.end()):
                reloc_neg.append(_snip(sentence))
            else:
                reloc_pos.append(_snip(sentence))
        for m in _RELOC_BROAD.finditer(sentence):
            if _negated(sentence, m.start(), m.end()):
                reloc_neg.append(_snip(sentence))
        if _RTW.search(sentence) and _REQUIRE.search(sentence):
            rtw.append(_snip(sentence))

    if explicit == "visa":
        visa_pos.insert(0, "Source marks this job as offering visa sponsorship")

    mixed = False
    visa = bool(visa_pos)
    reloc = bool(reloc_pos)
    if visa and visa_neg:
        visa, mixed = False, True
    if reloc and reloc_neg:
        reloc, mixed = False, True
    # A negated "sponsor" sentence can also trip the positive pattern's neighbour; the
    # contradiction rule above makes that safe (it falls back to 'unknown').

    if visa and reloc:
        return "both", visa_pos[0]
    if visa:
        return "visa", visa_pos[0]
    if reloc:
        return "relocation", reloc_pos[0]
    if mixed:
        return "unknown", "Mixed signals: " + (visa_neg or reloc_neg or visa_pos or reloc_pos)[0]
    if visa_neg or reloc_neg:
        return "none", (visa_neg or reloc_neg)[0]
    if rtw:
        return "none", "Requires existing right to work: " + rtw[0]
    return "unknown", ""
