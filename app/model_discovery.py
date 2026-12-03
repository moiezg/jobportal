"""'Discover free models' page (/ai/models): free models from public catalogues, NEW ones flagged.

Data comes from the free-ai-kit scout's scout/catalog.json (SCOUT_CATALOG, or the kit's default path when present)
or, without the kit, from the same public catalogues fetched here on demand (at most every MIN_HOURS).
"""
from __future__ import annotations

import datetime as dt
import json
import time

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from . import db, free_catalog as fc, llm

SETTING = "free_models_catalog"
SEEN = "free_models_seen"
MIN_HOURS = 12
UNVERIFIED = "listed at $0, unverified"


def load(conn) -> tuple[dict, str]:
    """(catalogue, where it came from: 'kit' | 'portal' | '')."""
    path = llm.scout_file("SCOUT_CATALOG", "catalog.json")
    if path:
        try:
            data = json.loads(path.read_text())
            if isinstance(data, dict) and isinstance(data.get("candidates"), list):
                return data, "kit"
        except (OSError, ValueError):
            pass
    data = db.get_setting(conn, SETTING) or {}
    return (data, "portal") if data.get("candidates") is not None else ({}, "")


def _entries(src: str, data) -> int:
    if src == "openrouter" and isinstance(data, dict):
        return len(data.get("data") or [])
    if src == "models.dev" and isinstance(data, dict):
        return sum(len((p or {}).get("models") or {}) for p in data.values() if isinstance(p, dict))
    return len(data) if isinstance(data, dict) else 0


def refresh(conn, http, force: bool = False) -> tuple[bool, str]:
    """Fetch the public catalogues (one request each, no keys) unless checked in the last MIN_HOURS."""
    current = db.get_setting(conn, SETTING) or {}
    age = time.time() - float(current.get("fetched_at") or 0)
    if not force and age < MIN_HOURS * 3600:
        return False, f"Checked {int(age // 3600)} h ago; the next check is allowed after {MIN_HOURS} h."
    raw, sources = {}, {}
    for src, url in fc.SOURCES.items():
        try:
            r = http.get(url, headers={"User-Agent": fc.UA, "Accept": "application/json"}, timeout=60.0)
            r.raise_for_status()
            raw[src] = r.json()
            sources[src] = {"url": url, "ok": True, "error": "", "entries": _entries(src, raw[src])}
        except Exception as exc:  # noqa: BLE001 - one source failing never stops the rest
            code = getattr(getattr(exc, "response", None), "status_code", None)
            sources[src] = {"url": url, "ok": False, "error": f"HTTP {code}" if code else type(exc).__name__,
                            "entries": 0}
    if not raw:
        return False, "Couldn't reach any catalogue; try again later."
    cat, seen = fc.build(raw, [], db.get_setting(conn, SEEN) or {}, dt.date.today().isoformat())
    cat.update(sources=sources, fetched_at=time.time())
    db.set_setting(conn, SETTING, cat)
    db.set_setting(conn, SEEN, seen)
    n = [r for r in cat["candidates"] if r["free_basis"] != UNVERIFIED]
    return True, f"Found {len(n)} free models ({sum(r['new'] for r in n)} new)."


def have_keys(settings, conn) -> set[str]:
    return {r["name"] for r in llm.provider_rows(settings, conn) if r["source"] in ("app", "env")}


def rows(settings, conn, cat: dict, show_all: bool) -> list[dict]:
    have = have_keys(settings, conn)
    out = []
    for c in cat.get("candidates") or []:
        if not isinstance(c, dict) or (c.get("free_basis") == UNVERIFIED and not show_all):
            continue
        name = c.get("provider", "")
        here = name in llm.PROVIDERS and name != "anthropic"
        out.append(dict(c, portal=here, status="ready" if here and name in have else "needs sign-up",
                        label=llm.PROVIDERS[name][0] if here else c.get("provider_name") or name,
                        signup_url=c.get("signup_url") if str(c.get("signup_url", "")).startswith("https://") else ""))
    return out


def use_model(conn, name: str, model: str, cat: dict) -> bool:
    """Put a catalogue model in a provider's model field (only models the catalogue lists for that provider)."""
    if name not in llm.PROVIDERS or not any(isinstance(c, dict) and c.get("provider") == name and
                                            c.get("model") == model for c in cat.get("candidates") or []):
        return False
    ui = llm._load_ui(conn)
    providers = ui.get("providers") if isinstance(ui.get("providers"), dict) else {}
    cfg = dict(providers.get(name) or {})
    cfg["model"] = model[:200]
    providers[name] = cfg
    ui["providers"] = providers
    db.set_setting(conn, llm.UI_SETTING, ui)
    return True


def add_routes(app, settings, *, render, flash, auth, guarded, get_db) -> None:
    @app.get("/ai/models", dependencies=auth)
    def free_models_page(request: Request, all: int = 0, conn=Depends(get_db)):  # noqa: A002 - query name
        cat, origin = load(conn)
        items = rows(settings, conn, cat, bool(all))
        unverified = sum(1 for c in cat.get("candidates") or [] if isinstance(c, dict)
                         and c.get("free_basis") == UNVERIFIED)
        return render(request, "ai_models.html", items=items, cat=cat, origin=origin, show_all=bool(all),
                      unverified=unverified, sources=sorted((cat.get("sources") or {}).items()),
                      new_count=sum(1 for r in items if r.get("new")), min_hours=MIN_HOURS,
                      free_count=sum(1 for r in items if r.get("free_basis") != UNVERIFIED))

    @app.post("/ai/models/check", dependencies=guarded)
    async def free_models_check(request: Request):
        http = app.state.llm_http_factory()
        try:
            with db.session(settings) as conn:
                ok, msg = await run_in_threadpool(refresh, conn, http)
        finally:
            http.close()
        flash(request, msg, "ok" if ok else "info")
        return RedirectResponse("/ai/models", status_code=303)

    @app.post("/ai/models/use", dependencies=guarded)
    async def free_models_use(request: Request):
        form = await request.form()
        name, model = str(form.get("provider", "")), str(form.get("model", "")).strip()
        with db.session(settings) as conn:
            ok = use_model(conn, name, model, load(conn)[0])
        if not ok:
            flash(request, "That model isn't in the free-model list for this provider.", "error")
            return RedirectResponse("/ai/models", status_code=303)
        http = app.state.llm_http_factory()
        try:
            with db.session(settings) as conn:
                res = await run_in_threadpool(llm.test_provider, settings, conn, http, name)
        finally:
            http.close()
        label = llm.PROVIDERS[name][0]
        if res["ok"]:
            note = f" {res['detail']}." if res.get("detail") else ""
            flash(request, f"{label}: model set to {model}; key works ({res['count']} models).{note}", "ok")
        else:
            flash(request, f"{label}: model set to {model}, but the test failed: {res['detail']}", "error")
        return RedirectResponse("/ai", status_code=303)
