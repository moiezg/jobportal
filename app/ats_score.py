"""ATS-style check of a resume against one posting: deterministic and explainable.

Most applicant tracking systems do not auto-reject on a number; recruiters search and filter by
keywords, job title and location. So this estimates what we can honestly control:
  * keyword coverage (50): the posting's skills and named requirements found in the resume;
  * title alignment (20): the posting's title words in your headline, summary or job titles;
  * sections (10): summary, experience, skills, education present under standard names;
  * contact (10): an email and a phone number;
  * length (10): roughly one to two pages of text;
minus a penalty for keyword stuffing. It is an estimate, not the employer's actual score.
"""
from __future__ import annotations

import re

from .scoring import skills_in
from .synonyms import evidence, generic_terms_in, labelled, literal

_REQ_LINE = re.compile(r"\b(must|required|requirements?|you have|you'll have|you will have|experience (with|in)|"
                       r"proficien\w*|knowledge of|familiar\w* with|hands-on|expertise|qualifications?)\b", re.I)
_NAMED = re.compile(r"\b(?:[A-Z]{2,6}\d?|[A-Z][a-z]+(?:[A-Z][a-z0-9]+)+|[a-z]+[A-Z][A-Za-z]+)\b")
_IGNORE = {"API", "APIs", "AND", "THE", "YOU", "OUR", "WE", "CV", "US", "UK", "EU", "USA", "EMEA", "APAC", "LATAM",
           "IT", "HR", "OR", "TO", "IN", "AN", "OF", "ON", "AT", "BY", "AS", "IS", "BE", "DO", "IF", "NO", "FAQ",
           "CEO", "CTO", "CFO", "VP", "PTO", "OKR", "OKRs", "TBD", "ASAP", "ETA", "FTE", "EOD", "AM", "PM",
           "GMT", "CET", "EST", "PST", "IST", "UTC", "ETC", "INC", "LTD", "LLC", "PhD", "BSc", "MSc", "BS", "MS",
           "MIT", "EEO", "WFH", "YOUR", "CLASS", "III", "LinkedIn"}
# two capitals are mostly places (CA, NY, DE) or halves of a listed skill (CI, CD); these few are real terms
_TWO_LETTER_KEEP = {"AI", "ML", "UI", "UX", "QA", "OS", "JS", "DB", "BI", "AR", "VR"}
# "Systems</p><p>This team..." reaches us as "SystemsThis": a CamelCase word whose part is one of these is glue
_GLUE = {"this", "the", "that", "these", "we", "you", "our", "your", "they", "it", "in", "as", "if", "with", "for",
         "and", "are", "is", "at", "to", "what", "who", "how", "join", "about", "responsibilities", "requirements",
         "qualifications", "benefits", "description", "overview", "skills", "experience", "apply", "location"}
_TITLE_STOP = {"senior", "sr", "junior", "jr", "staff", "principal", "lead", "ii", "iii", "iv", "i", "the", "and", "of",
               "for", "with", "remote", "hybrid", "onsite", "full", "time", "part", "contract", "m", "f", "d", "w",
               "india", "bangalore", "bengaluru", "london", "berlin", "amsterdam", "team", "level"}
_VARIANTS = {"backend": {"back-end", "back end", "backend"}, "frontend": {"front-end", "front end", "frontend"},
             "developer": {"developer", "engineer", "dev"}, "engineer": {"engineer", "developer"},
             "fullstack": {"full-stack", "full stack", "fullstack"}, "sde": {"sde", "software engineer", "software"}}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{8,}\d")
STUFF_LIMIT = 8
from .synonyms import GENERIC as _GENERIC  # noqa: E402
GENERIC_SET = set(_GENERIC)                      # a keyword repeated more often than this reads as stuffing


def flatten(resume: dict) -> str:
    """All resume text in reading order (what a parser sees)."""
    out = [str(resume.get(k) or "") for k in ("name", "headline", "summary")]
    out += [str(c) for c in resume.get("contact") or []]
    for e in resume.get("experience") or []:
        out += [str(e.get("title", "")), str(e.get("company", ""))] + [str(b) for b in e.get("bullets") or []]
    for p in resume.get("projects") or []:
        out += [str(p.get("name", ""))] + [str(b) for b in p.get("bullets") or []]
    for s in resume.get("skills") or []:
        out += [str(s.get("category", ""))] + [str(i) for i in s.get("items") or []]
    for a in resume.get("key_achievements") or []:
        if isinstance(a, dict):
            out += [str(a.get("title", "")), str(a.get("text", ""))]
    for ed in resume.get("education") or []:
        out += [str(ed.get("degree", "")), str(ed.get("institution", "")), str(ed.get("details", ""))]
    out += [str(c) for c in (resume.get("certifications") or []) + (resume.get("publications") or [])]
    return "\n".join(x for x in out if x)


def posting_keywords(job_title: str, job_text: str) -> list[str]:
    """The posting's skills (normalised names) plus named requirements from requirement-looking lines."""
    text = f"{job_title}\n{job_text or ''}"[:12000]
    keys = list(skills_in(text))
    have = {k.lower() for k in keys}
    for line in re.split(r"[\n•·;]+", text):
        if not _REQ_LINE.search(line):
            continue
        for word in named_terms(line):
            if word.lower() in have:
                continue
            have.add(word.lower())
            keys.append(word)
    return keys[:30]


def named_terms(text: str) -> list[str]:
    """Named things in a line (acronyms, CamelCase tools) that aren't known skills, minus noise: ignored words,
    two-letter codes (places, halves of 'CI/CD') unless a known term, and glued words like 'SystemsThis'."""
    out = []
    for m in _NAMED.finditer(text or ""):
        word = m.group(0)
        parts = re.split(r"(?<=[a-z])(?=[A-Z])", word)
        if len(parts) > 1 and any(p.lower() in _GLUE for p in parts):
            continue                                  # its parts are ordinary words: nothing named here
        if word in _IGNORE or len(word) < 2 or (len(word) == 2 and word.isupper() and word not in _TWO_LETTER_KEEP):
            continue
        if skills_in(word):                           # an alias of a skill already listed
            continue
        out.append(word)
    return out


def _present(keyword: str, text: str, text_skills: set[str]) -> bool:
    if keyword in text_skills:
        return True
    return re.search(rf"(?<![\w+#]){re.escape(keyword)}(?![\w+#])", text, re.I) is not None


def _count(keyword: str, text: str) -> int:
    return len(re.findall(rf"(?<![\w+#]){re.escape(keyword)}(?![\w+#])", text, re.I))


def title_words(job_title: str) -> list[str]:
    words = re.findall(r"[a-z][a-z+#.-]*", (job_title or "").lower().replace("back-end", "backend")
                       .replace("back end", "backend").replace("full-stack", "fullstack").replace("full stack", "fullstack"))
    return [w for w in words if w not in _TITLE_STOP and len(w) > 1][:6]


def ats_check(resume: dict, job_title: str, job_text: str, profile_text: str = "") -> dict:
    text = flatten(resume)
    text_skills = set(skills_in(text))
    profile_skills = set(skills_in(profile_text)) if profile_text else set()
    keys = posting_keywords(job_title, job_text)
    title_skill_set = set(skills_in(job_title or ""))

    present, not_shown, missing = [], [], []
    for k in keys:
        if _present(k, text, text_skills):
            present.append(k)
        elif profile_text and (k in profile_skills or _present(k, profile_text, profile_skills)):
            not_shown.append(k)
        else:
            missing.append(k)
    weight = sum(2 if k in title_skill_set else 1 for k in keys)
    got = sum(2 if k in title_skill_set else 1 for k in present)
    coverage = got / weight if weight else 1.0

    head = " ".join([str(resume.get("headline") or ""), str(resume.get("summary") or "")] +
                    [str(e.get("title", "")) for e in resume.get("experience") or []]).lower()
    head = head.replace("back-end", "backend").replace("back end", "backend").replace("full-stack", "fullstack")
    tw = title_words(job_title)
    found_tw = [w for w in tw if any(v in head for v in _VARIANTS.get(w, {w}))]
    title_fit = len(found_tw) / len(tw) if tw else 1.0

    sections = {"Summary": bool(resume.get("summary")), "Experience": bool(resume.get("experience")),
                "Skills": bool(resume.get("skills")), "Education": bool(resume.get("education"))}
    contact_text = " ".join(str(c) for c in resume.get("contact") or [])
    contact = {"Email": bool(_EMAIL.search(contact_text)), "Phone": bool(_PHONE.search(contact_text))}
    words = len(re.findall(r"\w+", text))
    pages = round(words / 550, 1)
    length_fit = 1.0 if 350 <= words <= 1150 else (0.6 if 200 <= words <= 1500 else 0.3)
    prose = flatten(dict(resume, skills=[]))          # a skills list naming Spring Boot, Spring Cloud... is not stuffing
    stuffed = [k for k in present if _count(k, prose) > STUFF_LIMIT]

    parts = {"Keywords": round(50 * coverage), "Title": round(20 * title_fit),
             "Sections": round(10 * sum(sections.values()) / len(sections)),
             "Contact": round(10 * sum(contact.values()) / len(contact)), "Length": round(10 * length_fit)}
    penalty = min(15, 5 * len(stuffed))
    score = max(0, min(100, sum(parts.values()) - penalty))

    # generic capabilities ("caching") evidenced by a tool you name ("Redis"): searches use the posting's word
    lower = {k.lower() for k in keys}
    generic_fixes = []
    for g in generic_terms_in(f"{job_title}\n{job_text or ''}"[:12000]):
        if g.lower() in lower or g == "Payments":
            continue
        if literal(g, text):
            present.append(g)
        elif evidence(g, text) or (profile_text and evidence(g, profile_text)):
            not_shown.append(g)
            tool = (evidence(g, text) or evidence(g, profile_text))[0]
            generic_fixes.append(f"Use the posting's word: write '{labelled(g, tool)}' in your skills")
        else:
            missing.append(g)

    fixes = [f"Add '{k}': it's in your profile but not in this resume" for k in not_shown[:6] if k not in GENERIC_SET]
    fixes += generic_fixes[:4]
    missing_tw = [w for w in tw if w not in found_tw]
    if missing_tw:
        fixes.append(f"Use the posting's title wording ('{job_title}') in your headline, if it describes you truthfully")
    fixes += [f"Add a {name} section" for name, ok in sections.items() if not ok]
    fixes += [f"Add your {name.lower()} to the contact line" for name, ok in contact.items() if not ok]
    if words > 1150:
        fixes.append(f"About {pages} pages of text: trim older bullets towards two pages")
    elif words < 350:
        fixes.append("Very short: add more of your relevant bullets")
    fixes += [f"'{k}' appears {_count(k, prose)} times outside your skills list: that reads as keyword stuffing"
              for k in stuffed]
    return {"score": score, "parts": parts, "penalty": penalty, "present": present, "not_shown": not_shown,
            "missing": missing, "title_words": tw, "title_found": found_tw, "sections": sections,
            "contact": contact, "words": words, "pages": pages, "stuffed": stuffed, "fixes": fixes}
