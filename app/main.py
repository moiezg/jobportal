"""FastAPI application: server-rendered pages, single user."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import db
from .auth import (LoginLimiter, NotAuthenticated, NotLocal, check_password, csrf_token, require_login,
                   verify_csrf)
from .config import Settings, get_settings, validate_for_serving
from .diffview import role_diffs
from .docgen import build_cover_docx, build_docx, safe_filename
from .pdfgen import ATS_TEMPLATE, PdfError, build_cover_pdf, build_pdf
from .local_cover import write_local_cover
from . import candidate, gapfix, groups, liveness, llm
from .ats_score import ats_check, posting_keywords
from .llm import chain, not_configured
from .bullet_tailor import tailor_bullets
from .local_tailor import _clean as local_clean, fit_pages, headline_for, tailor_local
from .models import Profile
from .pipeline import Refresher, rematch_all
from .resume_io import ResumeReadError, extract_text
from .sources import SOURCE_LABELS
from .geo import country_name
from .scoring import candidate_from_text, score
from .sources.ats import RECOMMENDED_BOARDS, parse_spec
from .sources.base import describe_error, make_client
from .tailor import TailorError, import_profile, tailor_with_fallback, verify_against_master, write_cover_letter
from .uk_register import UKRegister, download_register, parse_register, replace_register

BASE = Path(__file__).parent
LOCAL_ENGINE = "Local engine (no AI)"
PAGE_SIZE = 40
DEFAULT_MIN_MATCH = 60          # job lists hide jobs below this match % unless you change it
MAX_RESUME_CHARS = 60000


def _dt(value) -> str:
    if not value:
        return ""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime("%d %b %Y")
    except ValueError:
        return str(value)[:10]


def _ago(value) -> str:
    if not value:
        return ""
    try:
        then = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)[:10]
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    secs = max(0, (datetime.now(timezone.utc) - then).total_seconds())
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if secs >= size:
            n = int(secs // size)
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


def _hue(name) -> int:
    """Stable avatar colour class (0-7) for a company name."""
    return sum((name or "?").lower().encode("utf-8")) % 8


def _split(text: str, lower: bool = False, upper: bool = False) -> list[str]:
    items = [p.strip() for p in re.split(r"[\n,]+", text or "") if p.strip()]
    if lower:
        items = [i.lower() for i in items]
    if upper:
        items = [i.upper() for i in items]
    seen, out = set(), []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out[:200]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    validate_for_serving(settings)
    db.init_db(settings)

    app = FastAPI(title="Job Portal", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.limiter = LoginLimiter()
    app.state.refresher = Refresher(settings)
    app.state.llm_factory = _default_llm_factory(settings)
    app.state.llm_http_factory = lambda: httpx.Client(timeout=180.0)

    app.add_middleware(
        SessionMiddleware, secret_key=settings.secret_key, session_cookie="jp_session",
        max_age=14 * 24 * 3600, same_site="lax", https_only=settings.cookie_secure,
    )
    app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")
    templates = Jinja2Templates(directory=str(BASE / "templates"))
    # templates change only on restart, together with the code: a newer template must never call a route
    # the running server doesn't have yet (that showed an empty PDF preview once)
    templates.env.auto_reload = False
    # changes whenever a static file changes, so browsers never keep a stale stylesheet
    templates.env.globals["asset_v"] = hashlib.sha256(b"".join(
        f.read_bytes() for f in sorted((BASE / "static").iterdir()) if f.is_file())).hexdigest()[:10]
    templates.env.filters["dt"] = _dt
    templates.env.globals["require_login"] = settings.require_login
    templates.env.filters["ago"] = _ago
    templates.env.filters["hue"] = _hue

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        # inline PDF previews (marked by their route) may be framed by this app's own pages, nothing else may
        framable = response.headers.get("X-Frame-Preview") == "1"
        if framable:
            del response.headers["X-Frame-Preview"]
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
        ancestors = "'self'" if framable else "'none'"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            f"form-action 'self'; frame-ancestors {ancestors}; base-uri 'none'"
        )
        return response

    @app.exception_handler(NotAuthenticated)
    async def _not_auth(request: Request, exc: NotAuthenticated):
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(NotLocal)
    async def _not_local(request: Request, exc: NotLocal):
        return PlainTextResponse("This portal only answers on this computer (open http://localhost). "
                                 "To host it for remote access, set REQUIRE_LOGIN=1 and APP_PASSWORD.",
                                 status_code=403)

    # ---- helpers ---------------------------------------------------------------------

    def get_db():
        conn = db.connect(settings)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def flash(request: Request, text: str, kind: str = "info") -> None:
        msgs = request.session.get("flash", [])
        msgs.append({"kind": kind, "text": text})
        request.session["flash"] = msgs[-5:]

    def render(request: Request, name: str, status_code: int = 200, **ctx):
        msgs = request.session.pop("flash", [])
        nav = {}
        if request.session.get("auth"):
            with db.session(settings) as conn:
                nav = dict(conn.execute(
                    f"SELECT (SELECT COUNT(*) FROM jobs WHERE match = 1 AND {db.OPEN}) AS fits, "
                    "(SELECT COUNT(*) FROM applications) AS tracked").fetchone())
        ctx.update(csrf_token=csrf_token(request), flash=msgs, labels=SOURCE_LABELS,
                   statuses=db.STATUSES, nav=nav)
        return templates.TemplateResponse(request, name, ctx, status_code=status_code)

    auth = [Depends(require_login)]
    guarded = [Depends(require_login), Depends(verify_csrf)]

    # ---- auth ------------------------------------------------------------------------

    @app.get("/healthz")
    def healthz():
        return JSONResponse({"ok": True})

    @app.get("/login")
    def login_page(request: Request):
        if request.session.get("auth") or not settings.require_login:
            return RedirectResponse("/", status_code=303)
        return render(request, "login.html")

    @app.post("/login", dependencies=[Depends(verify_csrf)])
    def login(request: Request, password: str = Form(default="")):
        if not settings.require_login:
            return RedirectResponse("/", status_code=303)
        ip = request.client.host if request.client else "unknown"
        limiter: LoginLimiter = app.state.limiter
        if limiter.blocked(ip):
            return render(request, "login.html", status_code=429,
                          error="Too many attempts. Try again in a few minutes.")
        if not check_password(password, settings.app_password):
            limiter.record_failure(ip)
            time.sleep(0.5)
            return render(request, "login.html", status_code=401, error="Wrong password.")
        limiter.reset(ip)
        request.session.clear()
        request.session["auth"] = True
        return RedirectResponse("/", status_code=303)

    @app.post("/logout", dependencies=[Depends(verify_csrf)])
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login" if settings.require_login else "/", status_code=303)

    def _me(conn):
        return candidate_from_text(candidate.scoring_facts(conn))

    score_cache: dict[tuple, dict] = {}

    def _min_match(request: Request, value: str = "") -> int:
        """Minimum match % for job lists: from ?min_match= (clamped 0-100, remembered), else the session."""
        if str(value).strip():
            try:
                request.session["jobs_min_match"] = max(0, min(100, int(float(value))))
            except ValueError:
                pass
        return int(request.session.get("jobs_min_match", DEFAULT_MIN_MATCH))

    def _passes(s: dict, min_match: int) -> bool:
        # jobs without a score yet (no skills in your profile) are never hidden
        return s["pct"] is None or s["pct"] >= min_match

    def _cached_score(job, me) -> dict:
        """score() is pure, so reuse it until the job is re-fetched or your profile text changes."""
        key = (job["id"], job["fetched_at"], job["match"], hash(me.text))
        hit = score_cache.get(key)
        if hit is None:
            if len(score_cache) > 20000:
                score_cache.clear()
            hit = score_cache[key] = score(job, me)
        return hit

    @app.get("/", dependencies=auth)
    def dashboard(request: Request, conn=Depends(get_db), status: str = ""):
        mine = _me(conn)
        recent = conn.execute(
            "SELECT jobs.*, (SELECT status FROM applications a WHERE a.job_id = jobs.id) AS app_status "
            f"FROM jobs WHERE match = 1 AND {db.OPEN} ORDER BY posted_at IS NULL, posted_at DESC LIMIT 60").fetchall()
        min_match = _min_match(request)
        ranked = sorted(((j, s) for j in recent if _passes(s := _cached_score(j, mine), min_match)),
                        key=lambda t: (-(t[1]["shortlist"] or 0), -(t[1]["pct"] or 0)))
        top, more = ranked[:4], ranked[4:19]
        where, params = "", []
        if status in db.STATUSES:
            where, params = "WHERE a.status = ?", [status]
        apps = conn.execute(
            "SELECT a.*, j.title, j.company, j.url, j.id AS jid, j.closed_at, j.closed_reason, "
            "(SELECT COUNT(*) FROM tailored t WHERE t.job_id = j.id) AS tailorings "
            f"FROM applications a JOIN jobs j ON j.id = a.job_id {where} "
            "ORDER BY a.updated_at DESC LIMIT 50", params).fetchall()
        by_status = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) AS n FROM applications GROUP BY status")}
        facts, _, _ = candidate.tailoring_inputs(conn)
        steps = [
            ("Add your profile", "My profile or a master resume", bool(facts), "/me"),
            ("Connect an AI provider", "For resume tailoring", bool(chain(llm.effective(settings, conn))), "/ai"),
            ("Fetch jobs", "From the free job boards", bool(db.get_setting(conn, "last_refresh")), "/jobs"),
            ("Track a job", "Save one to your tracker", bool(sum(by_status.values())), "/jobs"),
        ]
        return render(request, "dashboard.html", top=top, more=more, apps=apps, by_status=by_status,
                      has_resume=bool(facts), has_key=bool(chain(llm.effective(settings, conn))),
                      status=status if status in db.STATUSES else "", steps=steps,
                      setup_done=all(done for _, _, done, _ in steps), min_match=min_match,
                      last=db.get_setting(conn, "last_refresh"), running=app.state.refresher.running,
                      gap_mini=gapfix.minis(conn, [j for j, _ in top + more]))

    # ---- jobs ------------------------------------------------------------------------

    @app.get("/jobs", dependencies=auth)
    def jobs_page(
        request: Request, conn=Depends(get_db), q: str = "", show: str = "fit", mode: str = "",
        sponsorship: str = "", country: str = "", source: str = "", sort: str = "new",
        page: int = Query(1, ge=1, le=500), view: str = "", min_match: str = "",
    ):
        if view in ("list", "cards"):                  # remembered for the next visit
            request.session["jobs_view"] = view
        view = request.session.get("jobs_view", "cards")
        min_match = _min_match(request, min_match)
        where, params = [db.OPEN], []            # closed jobs are never listed
        if show == "fit":
            where.append("match = 1")
        elif show == "maybe":
            where.append("match IN (1, 2)")
        if q.strip():
            like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(title LIKE ? ESCAPE '\\' OR company LIKE ? ESCAPE '\\' "
                         "OR description LIKE ? ESCAPE '\\')")
            params += [like, like, like]
        if mode in ("remote", "hybrid", "onsite", "unknown"):
            where.append("work_mode = ?")
            params.append(mode)
        if sponsorship in ("visa", "relocation", "both", "none", "unknown"):
            where.append("sponsorship = ?")
            params.append(sponsorship)
        if country == "india":         # jobs you can take from India: located there, or remote worldwide
            where.append("((',' || countries || ',') LIKE '%,IN,%' "
                         "OR (work_mode = 'remote' AND remote_scope = 'worldwide'))")
        elif re.fullmatch(r"[A-Za-z]{2,5}", country or ""):
            where.append("(',' || countries || ',') LIKE ?")
            params.append(f"%,{country.upper()},%")
        if source in SOURCE_LABELS:
            where.append("source = ?")
            params.append(source)
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        order = ("match ASC, posted_at IS NULL, posted_at DESC" if sort == "fit"
                 else "posted_at IS NULL, posted_at DESC, id DESC")
        total = conn.execute(f"SELECT COUNT(*) AS n FROM jobs {clause}", params).fetchone()["n"]
        select = (f"SELECT jobs.*, (SELECT status FROM applications a WHERE a.job_id = jobs.id) AS app_status "
                  f"FROM jobs {clause} ORDER BY {order}")
        mine = _me(conn)
        hidden = 0
        if sort == "fit" or min_match > 0:
            # match % is computed here, not in SQL: score every filtered job (cached), apply the threshold and
            # "Best fit first", then page, so totals and pages reflect what you see
            ranked = [(j, _cached_score(j, mine)) for j in conn.execute(select, params).fetchall()]
            kept = [t for t in ranked if _passes(t[1], min_match)]
            hidden, ranked = len(ranked) - len(kept), kept
            if sort == "fit":
                ranked.sort(key=lambda t: (-(t[1]["shortlist"] if t[1]["shortlist"] is not None else -1),
                                           -(t[1]["pct"] if t[1]["pct"] is not None else -1)))
            total = len(ranked)
            ranked = ranked[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
            rows, page_scores = [j for j, _ in ranked], [s for _, s in ranked]
        else:
            rows = conn.execute(select + " LIMIT ? OFFSET ?", params + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
            page_scores = None
        counts = conn.execute(
            f"SELECT SUM(match = 1) AS fit, SUM(match = 2) AS maybe, COUNT(*) AS total FROM jobs WHERE {db.OPEN}"
        ).fetchone()
        base_qs = urlencode({k: v for k, v in dict(q=q, show=show, mode=mode, sponsorship=sponsorship,
                                                   country=country, source=source, sort=sort).items() if v})
        per_country: dict[str, int] = {}
        for r in conn.execute(f"SELECT countries FROM jobs WHERE countries != '' AND {db.OPEN}"):
            for code in set(r["countries"].split(",")):
                per_country[code] = per_country.get(code, 0) + 1
        india_n = conn.execute(
            f"SELECT COUNT(*) AS n FROM jobs WHERE {db.OPEN} AND ((',' || countries || ',') LIKE '%,IN,%' "
            "OR (work_mode = 'remote' AND remote_scope = 'worldwide'))").fetchone()["n"]
        country_opts = sorted(((c, country_name(c), n) for c, n in per_country.items()), key=lambda t: t[1])
        scores = page_scores if page_scores is not None else [score(j, mine) for j in rows]
        return render(
            request, "jobs.html", jobs=rows, scores=scores, pairs=list(zip(rows, scores)),
            country_opts=country_opts, india_n=india_n, total=total, page=page, pages=max(1, -(-total // PAGE_SIZE)),
            counts=counts, base_qs=base_qs, f=dict(q=q, show=show, mode=mode, sponsorship=sponsorship,
                                                  country=country, source=source, sort=sort),
            last=db.get_setting(conn, "last_refresh"), running=app.state.refresher.running,
            has_resume=bool(candidate.tailoring_inputs(conn)[0]),
            uk_loaded=UKRegister(conn).loaded, view=view, min_match=min_match, hidden=hidden,
            has_key=bool(chain(llm.effective(settings, conn))), gap_mini=gapfix.minis(conn, rows),
        )

    @app.get("/jobs/{job_id}", dependencies=auth)
    def job_page(request: Request, job_id: int, conn=Depends(get_db)):
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["closed_at"] is None and liveness.enabled() and liveness.is_stale(job["checked_at"]):
            # "is it still open?" at most once a day per job; only positive evidence closes it
            liveness.check_now(settings, conn, job)
            conn.commit()
            job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        application = conn.execute("SELECT * FROM applications WHERE job_id=?", (job_id,)).fetchone()
        versions = conn.execute(
            "SELECT id, created_at, model FROM tailored WHERE job_id=? ORDER BY id DESC", (job_id,)
        ).fetchall()
        letters = conn.execute(
            "SELECT id, created_at, model FROM cover_letters WHERE job_id=? ORDER BY id DESC", (job_id,)
        ).fetchall()
        return render(request, "job.html", job=job, application=application, versions=versions, letters=letters,
                      fit=score(job, _me(conn)),
                      has_resume=bool(candidate.tailoring_inputs(conn)[0]),
                      has_key=bool(chain(llm.effective(settings, conn))))

    @app.post("/jobs/{job_id}/check", dependencies=guarded)
    def check_job_open(request: Request, job_id: int, conn=Depends(get_db)):
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["closed_at"]:
            flash(request, "This job is already marked closed.", "info")
        else:
            verdict = liveness.check_now(settings, conn, job, timeout=8.0)
            if verdict.status == "closed":
                flash(request, f"This job looks closed: {verdict.reason}.", "error")
            elif verdict.status == "open":
                flash(request, f"Still open as far as we can tell ({verdict.reason}).", "ok")
            else:
                flash(request, f"Couldn't confirm either way ({verdict.reason}), so it stays listed.", "info")
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)

    @app.post("/jobs/{job_id}/track", dependencies=guarded)
    def track_job(request: Request, job_id: int, conn=Depends(get_db)):
        if not conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
            raise HTTPException(404, "Job not found")
        conn.execute("INSERT OR IGNORE INTO applications(job_id, status, updated_at) VALUES(?, 'saved', ?)",
                     (job_id, db.now_iso()))
        flash(request, "Added to your tracker.", "ok")
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)

    # ---- tailoring -------------------------------------------------------------------

    def _over_daily_cap(request: Request, conn) -> bool:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        ai = "substr(created_at,1,10)=? AND model NOT LIKE 'Local engine%'"   # the free local engine doesn't count
        used = conn.execute(
            f"SELECT (SELECT COUNT(*) FROM tailored WHERE {ai}) + "
            f"(SELECT COUNT(*) FROM cover_letters WHERE {ai}) + "
            f"(SELECT COUNT(*) FROM group_resumes WHERE {ai}) AS n",
            (today, today, today)).fetchone()["n"]
        if used >= settings.max_tailors_per_day:
            flash(request, f"Daily limit of {settings.max_tailors_per_day} AI generations reached "
                           "(tailored resumes + cover letters, MAX_TAILORS_PER_DAY).", "error")
            return True
        return False

    # ---- bulk apply: one resume for a group of similar jobs ---------------------------

    def _groups(conn, min_match: int = 0):
        rows = conn.execute(
            "SELECT jobs.*, (SELECT status FROM applications a WHERE a.job_id = jobs.id) AS app_status "
            f"FROM jobs WHERE match = 1 AND {db.OPEN} AND id NOT IN "
            "(SELECT job_id FROM applications WHERE status != 'saved') "
            "ORDER BY posted_at IS NULL, posted_at DESC LIMIT 500").fetchall()
        me = _me(conn)
        if min_match:            # the page shows only jobs at or above your threshold; actions use the ticked ids
            rows = [j for j in rows if _passes(_cached_score(j, me), min_match)]
        return groups.build_groups(rows, me)

    def _group(conn, key: str):
        found = next((g for g in _groups(conn) if g.key == key), None)
        if not found:
            raise HTTPException(404, "That group no longer exists (jobs were applied to or refreshed).")
        return found

    @app.get("/groups", dependencies=auth)
    def groups_page(request: Request, conn=Depends(get_db)):
        made = {r["group_key"]: r for r in conn.execute(
            "SELECT id, group_key, created_at, model FROM group_resumes ORDER BY id")}
        min_match = _min_match(request)
        return render(request, "groups.html", groups=_groups(conn, min_match), made=made, min_match=min_match,
                      has_facts=bool(candidate.tailoring_inputs(conn)[0]),
                      has_profile=bool(candidate.visible_experience(candidate.load_profile(conn))),
                      has_key=bool(chain(llm.effective(settings, conn))))

    def _selected(request: Request, conn, key: str, job_ids: list[int]):
        """The group narrowed to the ticked jobs; None (with a message) if none of them belong to it."""
        g = groups.select_jobs(_group(conn, key), job_ids)
        if g is None:
            flash(request, "None of the selected jobs are in that group any more. Reload and try again.", "error")
        return g

    @app.post("/groups/{key}/tailor", dependencies=guarded)
    def group_tailor(request: Request, key: str, job_ids: list[int] = Form(default=[]), conn=Depends(get_db)):
        back = RedirectResponse("/groups", status_code=303)
        g = _selected(request, conn, key, job_ids)
        if g is None:
            return back
        master, standing, _ = candidate.tailoring_inputs(conn)
        if not master:
            flash(request, "Save My profile (or paste a master resume) first.", "error")
            return RedirectResponse("/me", status_code=303)
        providers = chain(llm.effective(settings, conn))
        if not providers:
            gid = _save_local_group(conn, g, g, ["No AI key saved yet"])   # g is already the selected jobs
            if gid is not None:
                _fallback_flash(request, "no AI key saved yet")
                return RedirectResponse(f"/groups/resume/{gid}", status_code=303)
            flash(request, "No AI provider has a key yet. Every provider, even the free ones, needs a key from your own "
                           "account: the quickest is a free Gemini key (see the AI providers page).", "error")
            return back
        if _over_daily_cap(request, conn):
            return back
        extra = "\n".join(x for x in (
            standing, f"This single resume must suit all {g.size} roles in this group.",
            g.lead_with and "Lead with: " + ", ".join(g.lead_with),
            g.gaps and "Most of these postings ask for " + ", ".join(g.gaps) + "; do not claim them.") if x)
        http = app.state.llm_http_factory()
        try:
            result, failures = tailor_with_fallback(providers, app.state.llm_factory, http, master, g.name,
                                                    f"{g.size} companies", groups.group_posting(g), extra)
        except TailorError as exc:
            gid = _save_local_group(conn, g, g, [str(exc)])           # every provider failed: local engine
            if gid is not None:
                _fallback_flash(request, str(exc))
                return RedirectResponse(f"/groups/resume/{gid}", status_code=303)
            flash(request, str(exc), "error")
            return back
        finally:
            http.close()
        cur = conn.execute(
            "INSERT INTO group_resumes(group_key, group_name, job_ids_json, created_at, resume_json, notes_json, "
            "model, input_tokens, output_tokens) VALUES(?,?,?,?,?,?,?,?,?)",
            (g.key, g.name, json.dumps([j["id"] for j in g.jobs]), db.now_iso(), json.dumps(result.resume),
             json.dumps({"changes": result.changes, "gaps": result.gaps, "warnings": result.warnings,
                         "fallbacks": failures, "requirements": result.requirements or []}),
             result.model, result.input_tokens, result.output_tokens))
        return RedirectResponse(f"/groups/resume/{cur.lastrowid}", status_code=303)

    def _group_resume(conn, gid: int):
        row = conn.execute("SELECT * FROM group_resumes WHERE id=?", (gid,)).fetchone()
        if not row:
            raise HTTPException(404, "Group resume not found")
        ids = json.loads(row["job_ids_json"])
        jobs = [conn.execute("SELECT * FROM jobs WHERE id=?", (i,)).fetchone() for i in ids]
        return row, [j for j in jobs if j]

    @app.get("/groups/resume/{gid}", dependencies=auth)
    def group_resume_page(request: Request, gid: int, conn=Depends(get_db)):
        row, jobs = _group_resume(conn, gid)
        resume = json.loads(row["resume_json"])
        posting = "\n\n".join(f"{j['title']}\n{(j['description'] or '')[:4000]}" for j in jobs)
        ats = ats_check(resume, jobs[0]["title"] if jobs else row["group_name"], posting,
                        candidate.scoring_facts(conn)) if jobs else None
        notes, diffs = json.loads(row["notes_json"]), role_diffs(candidate.load_profile(conn), resume)
        gap = gapfix.for_page(conn, resume, notes, jobs[0]["title"], posting, diffs, ats) if jobs else None
        return render(request, "tailored.html", t=row, resume=resume,
                      notes=notes, ats=ats, fact_roles=_fact_roles(conn),
                      back=f"/groups/resume/{gid}",
                      group={"name": row["group_name"], "size": len(jobs), "jobs": jobs},
                      diffs=diffs, gap=gap)

    def _pdf_response(request: Request, resume: dict, fname: str, back: str):
        ats = request.query_params.get("ats") != "0"      # ATS-safe single column is the default; ?ats=0 = designed
        if ats:
            fname = fname.replace(".pdf", "_ATS.pdf")
        try:
            data, pages = build_pdf(resume, ATS_TEMPLATE) if ats else build_pdf(resume)
        except PdfError as exc:
            flash(request, str(exc), "error")
            return RedirectResponse(back, status_code=303)
        headers = {"Content-Disposition": f'attachment; filename="{fname}"', "X-Resume-Pages": str(pages)}
        return Response(data, media_type="application/pdf", headers=headers)

    def _inline_pdf(make, fname: str):
        """PDF shown inside the app's own pages (iframe). Without Chrome: a short 503 the frame displays."""
        try:
            data, pages = make()
        except PdfError as exc:
            return Response(f"Preview unavailable: {exc}", status_code=503, media_type="text/plain",
                            headers={"X-Frame-Preview": "1"})
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{fname}"', "X-Resume-Pages": str(pages),
                                 "X-Frame-Preview": "1", "Cache-Control": "no-store"})

    @app.get("/tailored/{tid}/preview.pdf", dependencies=auth)
    def tailored_preview(request: Request, tid: int, conn=Depends(get_db)):
        row = _load_tailored(conn, tid)
        resume = json.loads(row["resume_json"])
        template = "resume_pdf.html" if request.query_params.get("ats") == "0" else ATS_TEMPLATE
        return _inline_pdf(lambda: build_pdf(resume, template),
                           safe_filename(resume.get("name", ""), row["job_company"], row["job_title"], ext="pdf"))

    @app.get("/groups/resume/{gid}/preview.pdf", dependencies=auth)
    def group_resume_preview(request: Request, gid: int, conn=Depends(get_db)):
        row, _ = _group_resume(conn, gid)
        resume = json.loads(row["resume_json"])
        template = "resume_pdf.html" if request.query_params.get("ats") == "0" else ATS_TEMPLATE
        return _inline_pdf(lambda: build_pdf(resume, template),
                           safe_filename(resume.get("name", ""), row["group_name"].split(" · ")[0], ext="pdf"))

    @app.get("/cover/{cid}/preview.pdf", dependencies=auth)
    def cover_preview(cid: int, conn=Depends(get_db)):
        row = _load_cover(conn, cid)
        profile = candidate.load_profile(conn)
        letter = json.loads(row["letter_json"])
        return _inline_pdf(lambda: build_cover_pdf(letter, profile, row["job_company"], row["job_title"]),
                           safe_filename("Cover_letter", profile.get("name", ""), row["job_company"], ext="pdf"))

    @app.get("/tailored/{tid}/download.pdf", dependencies=auth)
    def tailored_pdf(request: Request, tid: int, conn=Depends(get_db)):
        row = _load_tailored(conn, tid)
        resume = json.loads(row["resume_json"])
        return _pdf_response(request, resume, safe_filename(resume.get("name", ""), row["job_company"],
                                                            row["job_title"], ext="pdf"), f"/tailored/{tid}")

    @app.get("/groups/resume/{gid}/download.pdf", dependencies=auth)
    def group_resume_pdf(request: Request, gid: int, conn=Depends(get_db)):
        row, _ = _group_resume(conn, gid)
        resume = json.loads(row["resume_json"])
        return _pdf_response(request, resume, safe_filename(resume.get("name", ""), row["group_name"].split(" · ")[0],
                                                            ext="pdf"), f"/groups/resume/{gid}")

    @app.get("/me/preview.pdf", dependencies=auth)
    def profile_pdf(request: Request, conn=Depends(get_db)):
        profile = candidate.load_profile(conn)
        if not candidate.visible_experience(profile):
            flash(request, "Save your profile with at least one job first.", "error")
            return RedirectResponse("/me", status_code=303)
        resume = dict(profile, experience=candidate.visible_experience(profile))
        return _pdf_response(request, resume, safe_filename(profile.get("name", ""), "full_profile", ext="pdf"), "/me")

    @app.get("/groups/resume/{gid}/download.docx", dependencies=auth)
    def group_resume_docx(gid: int, conn=Depends(get_db)):
        row, _ = _group_resume(conn, gid)
        resume = json.loads(row["resume_json"])
        fname = safe_filename(resume.get("name", ""), row["group_name"].split(" · ")[0])
        return Response(build_docx(resume),
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    @app.post("/groups/{key}/track", dependencies=guarded)
    def group_track(request: Request, key: str, status: str = Form(default="saved"),
                    job_ids: list[int] = Form(default=[]), conn=Depends(get_db)):
        if status not in ("saved", "applied"):
            raise HTTPException(400, "Invalid status")
        g = _selected(request, conn, key, job_ids)
        if g is None:
            return RedirectResponse("/groups", status_code=303)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for j in g.jobs:
            conn.execute("INSERT OR IGNORE INTO applications(job_id, status, updated_at) VALUES(?, 'saved', ?)",
                         (j["id"], db.now_iso()))
            if status == "applied":
                conn.execute("UPDATE applications SET status='applied', applied_on=?, updated_at=? WHERE job_id=?",
                             (today, db.now_iso(), j["id"]))
        flash(request, f"{g.size} job{'s' if g.size != 1 else ''} "
                       f"{'marked as applied' if status == 'applied' else 'saved to your tracker'}.", "ok")
        return RedirectResponse("/groups" if status == "saved" else "/tracker", status_code=303)

    @app.post("/jobs/{job_id}/cover-letter", dependencies=guarded)
    def cover_letter_job(request: Request, job_id: int, instructions: str = Form(default=""),
                         conn=Depends(get_db)):
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        back = RedirectResponse(f"/jobs/{job_id}", status_code=303)
        facts, standing, _ = candidate.tailoring_inputs(conn)
        if not facts:
            flash(request, "Fill in My profile (or paste a master resume) first.", "error")
            return RedirectResponse("/me", status_code=303)
        providers = chain(llm.effective(settings, conn))
        if not providers:
            cid = _save_local_cover(conn, job, ["No AI key saved yet"])
            if cid is not None:
                _fallback_flash(request, "no AI key saved yet")
                return RedirectResponse(f"/cover/{cid}", status_code=303)
            flash(request, "No AI provider has a key yet. Every provider, even the free ones, needs a key from your own "
                           "account: the quickest is a free Gemini key (see the AI providers page).", "error")
            return back
        if _over_daily_cap(request, conn):
            return back
        extra = "\n".join(x for x in (standing, instructions.strip() and
                                       "For this cover letter: " + instructions.strip()) if x)
        http = app.state.llm_http_factory()
        try:
            result, failures = write_cover_letter(providers, app.state.llm_factory, http, facts,
                                                  job["title"], job["company"], job["description"], extra)
        except TailorError as exc:
            cid = _save_local_cover(conn, job, [str(exc)])            # every provider failed: local letter
            if cid is not None:
                _fallback_flash(request, str(exc))
                return RedirectResponse(f"/cover/{cid}", status_code=303)
            flash(request, str(exc), "error")
            return back
        finally:
            http.close()
        cur = conn.execute(
            "INSERT INTO cover_letters(job_id, created_at, letter_json, notes_json, model, input_tokens, "
            "output_tokens) VALUES(?,?,?,?,?,?,?)",
            (job_id, db.now_iso(), json.dumps(result.resume),
             json.dumps({"gaps": result.gaps, "warnings": result.warnings, "fallbacks": failures,
                         "instructions": instructions.strip()[:1500]}),
             result.model, result.input_tokens, result.output_tokens))
        return RedirectResponse(f"/cover/{cur.lastrowid}", status_code=303)

    @app.post("/jobs/{job_id}/cover-letter-local", dependencies=guarded)
    def cover_letter_local(request: Request, job_id: int, conn=Depends(get_db)):
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        cid = _save_local_cover(conn, job)
        if cid is None:
            flash(request, "Save My profile with at least one job first.", "error")
            return RedirectResponse("/me", status_code=303)
        return RedirectResponse(f"/cover/{cid}", status_code=303)

    def _load_cover(conn, cid: int):
        row = conn.execute(
            "SELECT c.*, j.title AS job_title, j.company AS job_company, j.id AS jid FROM cover_letters c "
            "JOIN jobs j ON j.id = c.job_id WHERE c.id=?", (cid,)).fetchone()
        if not row:
            raise HTTPException(404, "Cover letter not found")
        return row

    @app.get("/cover/{cid}", dependencies=auth)
    def cover_page(request: Request, cid: int, conn=Depends(get_db)):
        row = _load_cover(conn, cid)
        letter = json.loads(row["letter_json"])
        return render(request, "cover.html", c=row, letter=letter, notes=json.loads(row["notes_json"]),
                      plain="\n\n".join([letter["greeting"], *letter["paragraphs"], letter["closing"]]))

    @app.get("/cover/{cid}/download.docx", dependencies=auth)
    def cover_docx(cid: int, conn=Depends(get_db)):
        row = _load_cover(conn, cid)
        profile = candidate.load_profile(conn)
        data = build_cover_docx(json.loads(row["letter_json"]), profile.get("name", ""),
                                profile.get("contact") or [], row["job_company"], row["job_title"])
        fname = safe_filename("Cover_letter", profile.get("name", ""), row["job_company"])
        return Response(data,
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    @app.get("/cover/{cid}/download.pdf", dependencies=auth)
    def cover_pdf(request: Request, cid: int, conn=Depends(get_db)):
        row = _load_cover(conn, cid)
        try:
            data, pages = build_cover_pdf(json.loads(row["letter_json"]), candidate.load_profile(conn),
                                          row["job_company"], row["job_title"])
        except PdfError as exc:
            flash(request, str(exc), "error")
            return RedirectResponse(f"/cover/{cid}", status_code=303)
        fname = safe_filename("Cover_letter", candidate.load_profile(conn).get("name", ""), row["job_company"],
                              ext="pdf")
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"', "X-Letter-Pages": str(pages)})

    @app.post("/jobs/{job_id}/tailor", dependencies=guarded)
    def tailor_job(request: Request, job_id: int, instructions: str = Form(default=""),
                   conn=Depends(get_db)):
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        back = RedirectResponse(f"/jobs/{job_id}", status_code=303)
        master, standing, _ = candidate.tailoring_inputs(conn)
        if not master:
            flash(request, "Fill in My profile (or paste a master resume) first.", "error")
            return RedirectResponse("/me", status_code=303)
        providers = chain(llm.effective(settings, conn))
        if not providers:
            tid = _save_local_tailored(conn, job, ["No AI key saved yet"])
            if tid is not None:
                _fallback_flash(request, "no AI key saved yet")
                return RedirectResponse(f"/tailored/{tid}", status_code=303)
            flash(request, "No AI provider has a key yet. Every provider, even the free ones, needs a key from your own "
                           "account: the quickest is a free Gemini key (see the AI providers page).", "error")
            return back
        if _over_daily_cap(request, conn):
            return back
        http = app.state.llm_http_factory()
        try:
            abroad = [c for c in (job["countries"] or "").split(",") if c and c != "IN"]
            extra = "\n".join(x for x in (
                standing, instructions.strip() and "For this job: " + instructions.strip(),
                abroad and "This role is outside India: if the candidate facts state relocation readiness, "
                           "Anabin H+ or EU Blue Card (EU roles only), mention them in the headline using the "
                           "candidate's own wording.") if x)
            profile = candidate.load_profile(conn)
            if _tailor_mode() == "bullets" and candidate.visible_experience(profile) \
                    and any(p.name != "anthropic" for p in providers):
                # small free models do best with small checked tasks: see app/bullet_tailor.py
                prefs = candidate.load_prefs(conn)
                style = "\n".join(x for x in (
                    prefs.get("english") and f"Use {prefs['english']} English spelling.",
                    instructions.strip() and "Candidate's note for this job (trusted; still never invent facts): "
                    + instructions.strip()[:500]) if x)
                result, failures = tailor_bullets(
                    profile, providers, http, job["title"], job["description"] or "",
                    [c for c in (job["countries"] or "").split(",") if c], prefs.get("facts", "") or "",
                    candidate.profile_text(profile), style)
            else:
                result, failures = tailor_with_fallback(providers, app.state.llm_factory, http, master,
                                                        job["title"], job["company"], job["description"],
                                                        extra)
        except TailorError as exc:
            tid = _save_local_tailored(conn, job, [str(exc)])        # every provider failed: local engine
            if tid is not None:
                _fallback_flash(request, str(exc))
                return RedirectResponse(f"/tailored/{tid}", status_code=303)
            flash(request, str(exc), "error")
            return back
        finally:
            http.close()
        if failures:
            flash(request, f"Used {result.model} after: " + "; ".join(failures))
        countries = [c for c in (job["countries"] or "").split(",") if c]
        headline = headline_for(result.resume.get("headline", ""), countries,
                                candidate.load_prefs(conn).get("facts", "") or "", master)
        if headline != result.resume.get("headline", ""):     # same relocation facts whichever AI answered
            result.resume["headline"] = headline
            result.changes = list(result.changes) + ["Added your relocation facts to the headline"]
        try:                                       # hold the PDF to the page limit when Chrome is available
            result.resume, _, fit_notes = fit_pages(result.resume, _max_pages(conn), build_pdf,
                                                    posting_keywords(job["title"], job["description"] or ""))
            result.changes = list(result.changes) + fit_notes
        except PdfError:
            result.resume = local_clean(result.resume)     # drop the engine's internal scoring keys
        cur = conn.execute(
            "INSERT INTO tailored(job_id, created_at, resume_json, notes_json, model, input_tokens, "
            "output_tokens) VALUES(?,?,?,?,?,?,?)",
            (job_id, db.now_iso(), json.dumps(result.resume),
             json.dumps({"changes": result.changes, "gaps": result.gaps, "warnings": result.warnings,
                         "instructions": instructions.strip()[:1500], "fallbacks": failures,
                         "requirements": result.requirements or []}),
             result.model, result.input_tokens, result.output_tokens),
        )
        return RedirectResponse(f"/tailored/{cur.lastrowid}", status_code=303)

    # ---- local tailoring engine (no AI, free) ------------------------------------------

    def _tailor_mode() -> str:
        """TAILOR_MODE=bullets (default: per-bullet tasks, best for free models) or whole (one big prompt)."""
        mode = os.environ.get("TAILOR_MODE", "bullets").strip().lower()
        return mode if mode in ("bullets", "whole") else "bullets"

    def _max_pages(conn) -> int:
        return 1 if candidate.load_prefs(conn).get("length") == "1" else 2

    def _local_resume(conn, title: str, text: str, countries: list[str]):
        """(resume, changes, gaps, warnings) from the saved profile, or None without a usable profile."""
        profile = candidate.load_profile(conn)
        if not candidate.visible_experience(profile):
            return None
        facts = candidate.load_prefs(conn).get("facts", "") or ""
        ptext = candidate.profile_text(profile)
        resume, changes, gaps = tailor_local(profile, title, text, countries, facts, ptext)
        try:
            resume, _, notes = fit_pages(resume, _max_pages(conn), build_pdf)
            changes += notes
        except PdfError:
            changes.append("Page fitting skipped: PDF export needs Chrome on this machine")
            resume = local_clean(resume)            # drop the engine's internal scoring keys
        warnings = verify_against_master(f"{ptext}\n{facts}", resume)
        return resume, changes, gaps, warnings

    @app.post("/jobs/{job_id}/tailor-local", dependencies=guarded)
    def tailor_job_local(request: Request, job_id: int, conn=Depends(get_db)):
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        tid = _save_local_tailored(conn, job)
        if tid is None:
            flash(request, "Save My profile with at least one job first.", "error")
            return RedirectResponse("/me", status_code=303)
        return RedirectResponse(f"/tailored/{tid}", status_code=303)

    # ---- the local engine as the last fallback for the AI actions ---------------------

    def _fallback_flash(request: Request, reasons: str) -> None:
        reasons = reasons.removeprefix("Every AI provider failed. ").strip().rstrip(".")
        if len(reasons) > 160:
            reasons = reasons[:157] + "..."
        flash(request, f"AI unavailable ({reasons}), so the free local engine made this: it reorders your own "
                       "words but doesn't rephrase.")

    def _save_local_tailored(conn, job, fallbacks: list[str] | None = None) -> int | None:
        """Local-engine resume for one job, stored like an AI one. None without a saved profile."""
        out = _local_resume(conn, job["title"], job["description"],
                            [c for c in (job["countries"] or "").split(",") if c])
        if out is None:
            return None
        resume, changes, gaps, warnings = out
        cur = conn.execute(
            "INSERT INTO tailored(job_id, created_at, resume_json, notes_json, model, input_tokens, "
            "output_tokens) VALUES(?,?,?,?,?,0,0)",
            (job["id"], db.now_iso(), json.dumps(resume),
             json.dumps({"changes": changes, "gaps": gaps, "warnings": warnings, "instructions": "",
                         "fallbacks": fallbacks or []}), LOCAL_ENGINE))
        return cur.lastrowid

    def _save_local_group(conn, g, sub, fallbacks: list[str] | None = None) -> int | None:
        """Local-engine resume for the selected jobs of a group. None without a saved profile."""
        countries = sorted({c for j in sub.jobs for c in (j["countries"] or "").split(",") if c})
        out = _local_resume(conn, g.name, groups.group_posting(sub), countries)
        if out is None:
            return None
        resume, changes, gaps, warnings = out
        cur = conn.execute(
            "INSERT INTO group_resumes(group_key, group_name, job_ids_json, created_at, resume_json, "
            "notes_json, model, input_tokens, output_tokens) VALUES(?,?,?,?,?,?,?,0,0)",
            (g.key, g.name, json.dumps([j["id"] for j in sub.jobs]), db.now_iso(), json.dumps(resume),
             json.dumps({"changes": changes, "gaps": gaps, "warnings": warnings, "fallbacks": fallbacks or []}),
             LOCAL_ENGINE))
        return cur.lastrowid

    def _save_local_cover(conn, job, fallbacks: list[str] | None = None) -> int | None:
        """Local facts-only cover letter for one job. None without a saved profile."""
        profile = candidate.load_profile(conn)
        if not candidate.visible_experience(profile):
            return None
        prefs = candidate.load_prefs(conn)
        countries = [c for c in (job["countries"] or "").split(",") if c]
        letter = write_local_cover(profile, prefs, job["title"], job["company"], job["description"], countries)
        gaps = letter.pop("gaps", [])
        source = "\n".join([candidate.profile_text(profile), prefs.get("facts") or "", job["company"], job["title"]])
        text = "\n".join([letter["greeting"], *letter["paragraphs"]])
        cur = conn.execute(
            "INSERT INTO cover_letters(job_id, created_at, letter_json, notes_json, model, input_tokens, "
            "output_tokens) VALUES(?,?,?,?,?,0,0)",
            (job["id"], db.now_iso(), json.dumps(letter),
             json.dumps({"gaps": gaps, "warnings": verify_against_master(source, {"summary": text}),
                         "fallbacks": fallbacks or [], "instructions": ""}), LOCAL_ENGINE))
        return cur.lastrowid

    @app.post("/groups/{key}/tailor-local", dependencies=guarded)
    async def group_tailor_local(request: Request, key: str):
        form = await request.form()
        with db.session(settings) as conn:
            g = await run_in_threadpool(_group, conn, key)
            sub = groups.select_jobs(g, form.getlist("job_ids"))     # same rules as the other group actions
            if sub is None:
                flash(request, "None of the selected jobs are in that group. Reload the page and try again.", "error")
                return RedirectResponse("/groups", status_code=303)
            gid = await run_in_threadpool(_save_local_group, conn, g, sub)
            if gid is None:
                flash(request, "Save My profile with at least one job first.", "error")
                return RedirectResponse("/me", status_code=303)
        return RedirectResponse(f"/groups/resume/{gid}", status_code=303)

    def _load_tailored(conn, tid: int):
        row = conn.execute(
            "SELECT t.*, j.title AS job_title, j.company AS job_company, j.url AS job_url, j.id AS jid "
            "FROM tailored t JOIN jobs j ON j.id = t.job_id WHERE t.id=?", (tid,)).fetchone()
        if not row:
            raise HTTPException(404, "Not found")
        return row

    @app.get("/tailored/{tid}", dependencies=auth)
    def tailored_page(request: Request, tid: int, conn=Depends(get_db)):
        row = _load_tailored(conn, tid)
        resume = json.loads(row["resume_json"])
        job = conn.execute("SELECT title, description FROM jobs WHERE id=?", (row["jid"],)).fetchone()
        ats = ats_check(resume, job["title"], job["description"], candidate.scoring_facts(conn)) if job else None
        notes, diffs = json.loads(row["notes_json"]), role_diffs(candidate.load_profile(conn), resume)
        gap = gapfix.for_page(conn, resume, notes, job["title"], job["description"] or "", diffs, ats) if job else None
        return render(request, "tailored.html", t=row, resume=resume,
                      notes=notes, ats=ats, fact_roles=_fact_roles(conn),
                      back=f"/tailored/{tid}",
                      diffs=diffs, gap=gap)

    @app.get("/tailored/{tid}/download.docx", dependencies=auth)
    def tailored_docx(tid: int, conn=Depends(get_db)):
        row = _load_tailored(conn, tid)
        resume = json.loads(row["resume_json"])
        data = build_docx(resume)
        fname = safe_filename(resume.get("name", ""), row["job_company"], row["job_title"])
        return Response(
            data,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    # ---- master resume ---------------------------------------------------------------

    @app.get("/resume", dependencies=auth)
    def resume_page(request: Request, conn=Depends(get_db)):
        return render(request, "resume.html", resume=db.get_setting(conn, "master_resume", ""),
                      providers=chain(llm.effective(settings, conn)),
                      skipped=not_configured(llm.effective(settings, conn)),
                      cap=settings.max_tailors_per_day, source=candidate.tailoring_inputs(conn)[2])

    @app.post("/resume", dependencies=guarded)
    def resume_save(request: Request, resume_text: str = Form(default=""),
                    file: UploadFile | None = File(default=None), conn=Depends(get_db)):
        text = resume_text
        if file is not None and file.filename:
            try:
                text = extract_text(file.filename, file.file.read(5 * 1024 * 1024 + 1))
            except ResumeReadError as exc:
                flash(request, str(exc), "error")
                return RedirectResponse("/resume", status_code=303)
        text = text.strip()[:MAX_RESUME_CHARS]
        db.set_setting(conn, "master_resume", text)
        flash(request, "Master resume saved." if text else "Master resume cleared.", "ok")
        return RedirectResponse("/resume", status_code=303)

    # ---- profile ---------------------------------------------------------------------

    # ---- my profile and tailoring preferences ------------------------------------------

    @app.get("/me", dependencies=auth)
    def me_page(request: Request, conn=Depends(get_db)):
        draft = db.get_setting(conn, candidate.DRAFT_KEY)
        profile = draft["profile"] if draft else candidate.load_profile(conn)
        saved_prefs = db.get_setting(conn, candidate.PREFS_KEY)
        prefs = saved_prefs or candidate.suggest_prefs(profile, db.load_profile(conn))
        return render(request, "me.html", p=candidate.with_blank_slots(profile),
                      skills_text=candidate.skills_text(profile), prefs=prefs, prefs_suggested=not saved_prefs,
                      source=candidate.tailoring_inputs(conn)[2], draft=draft,
                      has_profile=bool(candidate.load_profile(conn).get("experience")),
                      has_resume=bool(db.get_setting(conn, "master_resume")),
                      has_key=bool(chain(llm.effective(settings, conn))))

    @app.post("/me/import", dependencies=guarded)
    def me_import(request: Request, conn=Depends(get_db)):
        back = RedirectResponse("/me", status_code=303)
        resume_text = db.get_setting(conn, "master_resume", "") or ""
        if not resume_text.strip():
            flash(request, "Paste your master resume on the Resume page first.", "error")
            return back
        counter = "profile_imports:" + datetime.now(timezone.utc).strftime("%Y-%m-%d")
        used = int(db.get_setting(conn, counter, 0) or 0)
        if used >= candidate.IMPORTS_PER_DAY:
            flash(request, f"You can fill from your resume {candidate.IMPORTS_PER_DAY} times a day.", "error")
            return back
        db.set_setting(conn, counter, used + 1)
        conn.commit()
        http = app.state.llm_http_factory()
        try:
            result, failures = import_profile(chain(llm.effective(settings, conn)), app.state.llm_factory,
                                              http, resume_text)
        except TailorError as exc:
            flash(request, str(exc), "error")
            return back
        finally:
            http.close()
        db.set_setting(conn, candidate.DRAFT_KEY, {
            "profile": candidate.normalize_profile(result.resume), "model": result.model,
            "warnings": result.warnings, "fallbacks": failures})
        return back

    @app.post("/me/draft/discard", dependencies=guarded)
    def me_discard_draft(request: Request, conn=Depends(get_db)):
        conn.execute("DELETE FROM settings WHERE key=?", (candidate.DRAFT_KEY,))
        flash(request, "Imported draft discarded.")
        return RedirectResponse("/me", status_code=303)

    @app.post("/me", dependencies=guarded)
    async def me_save(request: Request):
        profile = candidate.profile_from_form(await request.form())
        with db.session(settings) as conn:
            db.set_setting(conn, candidate.PROFILE_KEY, profile)
            conn.execute("DELETE FROM settings WHERE key=?", (candidate.DRAFT_KEY,))
        flash(request, "Profile saved." if profile["experience"] else
              "Profile saved. Add at least one job for tailoring to use it.")
        return RedirectResponse("/me", status_code=303)

    def _fact_roles(conn) -> list[tuple[int, str]]:
        """(index among visible roles, label), most recent first, for the 'I've used this' forms."""
        roles = candidate.visible_experience(candidate.load_profile(conn))
        return [(i, f"{e.get('title')} at {e.get('company')}") for i, e in enumerate(roles)]

    @app.post("/me/fact", dependencies=guarded)
    def me_add_fact(request: Request, role: int = Form(default=-1), fact: str = Form(default=""),
                    keyword: str = Form(default=""), back: str = Form(default="/me"), conn=Depends(get_db)):
        safe_back = back if re.fullmatch(r"/(tailored|groups/resume)/\d+", back or "") else "/me"
        fact = " ".join(fact.split())
        if len(fact) < 10:
            flash(request, "Write a short true sentence about where you used it (10+ characters). "
                           "Nothing was added.", "error")
            return RedirectResponse(safe_back, status_code=303)
        try:
            profile = candidate.add_role_fact(candidate.load_profile(conn), role, fact, keyword)
        except ValueError:
            flash(request, "Pick one of your roles.", "error")
            return RedirectResponse(safe_back, status_code=303)
        db.set_setting(conn, candidate.PROFILE_KEY, profile)
        flash(request, "Saved. Re-tailor this job to use it.", "ok")
        return RedirectResponse(safe_back, status_code=303)

    @app.post("/me/preferences", dependencies=guarded)
    async def me_prefs_save(request: Request):
        prefs = candidate.prefs_from_form(await request.form())
        with db.session(settings) as conn:
            db.set_setting(conn, candidate.PREFS_KEY, prefs)
        flash(request, "Tailoring preferences saved.")
        return RedirectResponse("/me", status_code=303)

    # ---- AI providers --------------------------------------------------------------

    @app.get("/ai", dependencies=auth)
    def ai_page(request: Request, conn=Depends(get_db)):
        eff = llm.effective(settings, conn)
        return render(request, "ai.html", rows=llm.provider_rows(settings, conn),
                      chain_text=", ".join(eff.llm_chain), active=chain(eff))

    @app.post("/ai", dependencies=guarded)
    async def ai_save(request: Request):
        form = await request.form()
        with db.session(settings) as conn:
            problems = llm.save_from_form(settings, conn, form)
        for msg in problems:
            flash(request, msg, "error")
        flash(request, "AI providers saved.", "ok")
        name = str(form.get("test") or "")
        if name in llm.PROVIDERS:                    # "Save and test": test with what was just saved
            http = app.state.llm_http_factory()
            try:
                with db.session(settings) as conn:
                    res = await run_in_threadpool(llm.test_provider, settings, conn, http, name)
            finally:
                http.close()
            label = llm.PROVIDERS[name][0]
            if res["ok"]:
                flash(request, f"{label}: key works ({res['count']} models). Using {res['model']}"
                               f"{' (picked automatically)' if res.get('auto') else ''}.", "ok")
            else:
                flash(request, f"{label}: {res['detail']}", "error")
        return RedirectResponse("/ai", status_code=303)

    from .model_discovery import add_routes as add_discovery_routes   # /ai/models: discover free models
    add_discovery_routes(app, settings, render=render, flash=flash, auth=auth, guarded=guarded, get_db=get_db)

    @app.get("/profile", dependencies=auth)
    def profile_page(request: Request, conn=Depends(get_db)):
        uk = UKRegister(conn)
        n = conn.execute("SELECT COUNT(*) AS n FROM uk_sponsors").fetchone()["n"]
        return render(request, "profile.html", p=db.load_profile(conn), uk_count=n,
                      uk_updated=db.get_setting(conn, "uk_register_updated"), uk_loaded=uk.loaded,
                      has_adzuna=bool(settings.adzuna_app_id and settings.adzuna_app_key),
                      recommended=RECOMMENDED_BOARDS)

    @app.post("/profile/boards/recommended", dependencies=guarded)
    def add_recommended_boards(request: Request, conn=Depends(get_db)):
        profile = db.load_profile(conn)
        wanted = [b for group in RECOMMENDED_BOARDS.values() for b in group]
        added = [b for b in wanted if b not in profile.ats_boards]
        profile.ats_boards = profile.ats_boards + added
        db.save_profile(conn, profile)
        flash(request, f"Added {len(added)} company boards. They are fetched with the next 'Fetch new jobs'."
              if added else "All recommended boards are already in your list.")
        return RedirectResponse("/profile", status_code=303)

    @app.post("/profile", dependencies=guarded)
    def profile_save(
        request: Request, title_keywords: str = Form(default=""), exclude_keywords: str = Form(default=""),
        home_cities: str = Form(default=""), destination_countries: str = Form(default=""),
        adzuna_countries: str = Form(default=""), ats_boards: str = Form(default=""),
        conn=Depends(get_db),
    ):
        boards = _split(ats_boards)
        bad = [b for b in boards if not parse_spec(b)]
        boards = [b for b in boards if parse_spec(b)]
        profile = Profile(
            title_keywords=_split(title_keywords, lower=True),
            exclude_keywords=_split(exclude_keywords, lower=True),
            home_cities=_split(home_cities, lower=True),
            destination_countries=_split(destination_countries, upper=True),
            adzuna_countries=_split(adzuna_countries, lower=True),
            ats_boards=boards,
        )
        db.save_profile(conn, profile)
        n = rematch_all(conn, profile)
        msg = f"Profile saved; re-checked {n} stored jobs."
        if bad:
            msg += " Ignored invalid company boards: " + ", ".join(bad[:5])
        flash(request, msg, "ok" if not bad else "info")
        return RedirectResponse("/profile", status_code=303)

    @app.post("/uk-register/refresh", dependencies=guarded)
    def uk_register_refresh(request: Request):
        try:
            with make_client(settings) as client:
                rows = parse_register(download_register(client))
            with db.session(settings) as conn:
                n = replace_register(conn, rows)
                db.set_setting(conn, "uk_register_updated", db.now_iso())
                rematch_all(conn, db.load_profile(conn))
            flash(request, f"UK sponsor register loaded: {n:,} Skilled Worker sponsors.", "ok")
        except Exception as exc:  # noqa: BLE001
            flash(request, f"Could not load the UK register: {describe_error(exc)}", "error")
        return RedirectResponse("/profile", status_code=303)

    # ---- refresh jobs ----------------------------------------------------------------

    @app.post("/refresh", dependencies=guarded)
    def refresh_jobs(request: Request, next: str = Form(default="/jobs")):
        if app.state.refresher.start(force=True):
            flash(request, "Fetching jobs in the background. This page updates when it finishes.", "info")
        else:
            flash(request, "A refresh is already running.", "info")
        return RedirectResponse("/" if next == "/" else "/jobs", status_code=303)

    # ---- tracker ---------------------------------------------------------------------

    @app.get("/tracker", dependencies=auth)
    def tracker_page(request: Request, conn=Depends(get_db)):
        rows = conn.execute(
            "SELECT a.*, j.title, j.company, j.location, j.url, j.id AS jid, j.closed_at, j.closed_reason "
            "FROM applications a "
            "JOIN jobs j ON j.id = a.job_id ORDER BY a.updated_at DESC").fetchall()
        return render(request, "tracker.html", apps=rows)

    @app.post("/tracker/{app_id}", dependencies=guarded)
    def tracker_update(request: Request, app_id: int, status: str = Form(default="saved"),
                       notes: str = Form(default=""), applied_on: str = Form(default=""),
                       conn=Depends(get_db)):
        if status not in db.STATUSES:
            raise HTTPException(400, "Invalid status")
        applied = None
        if applied_on.strip():
            try:
                applied = date.fromisoformat(applied_on.strip()).isoformat()
            except ValueError:
                flash(request, "Applied date must look like 2026-12-31.", "error")
                return RedirectResponse("/tracker", status_code=303)
        elif status == "applied":
            applied = date.today().isoformat()
        cur = conn.execute(
            "UPDATE applications SET status=?, notes=?, applied_on=COALESCE(?, applied_on), updated_at=? "
            "WHERE id=?", (status, notes.strip()[:4000], applied, db.now_iso(), app_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "Not found")
        return RedirectResponse("/tracker", status_code=303)

    @app.post("/tracker/{app_id}/delete", dependencies=guarded)
    def tracker_delete(request: Request, app_id: int, conn=Depends(get_db)):
        conn.execute("DELETE FROM applications WHERE id=?", (app_id,))
        return RedirectResponse("/tracker", status_code=303)

    # ---- optional automatic refresh ---------------------------------------------------

    if settings.auto_refresh_hours > 0:
        def loop() -> None:
            while True:
                time.sleep(settings.auto_refresh_hours * 3600)
                app.state.refresher.start(force=False)

        threading.Thread(target=loop, daemon=True, name="auto-refresh").start()

    return app


def _default_llm_factory(settings: Settings):
    def factory(api_key: str):
        import anthropic

        return anthropic.Anthropic(api_key=api_key, timeout=120.0, max_retries=2)

    return factory
