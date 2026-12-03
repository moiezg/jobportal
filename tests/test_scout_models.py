import json

import httpx

from app import db, free_catalog as fc, llm
from app.llm import AUTO, Provider, pick_model, resolve_auto

from .test_app import post


def m(mid, created=0, free=False):
    return {"id": mid, "created": created, "free": free}


def scout_file(tmp_path, monkeypatch, models):
    p = tmp_path / "models.json"
    p.write_text(json.dumps({"models": models}))
    monkeypatch.setenv("SCOUT_RESULTS", str(p))
    return p


def entry(provider, model, score, status="active"):
    return {"provider": provider, "model": model, "status": status, "scores": {"score": score}}


GROQ = [m("llama-3.1-8b-instant"), m("llama-3.3-70b-versatile"), m("qwen3-coder-32b"), m("whisper-large-v3")]


def test_without_scout_file_behaviour_is_unchanged(tmp_path, monkeypatch):
    assert pick_model("groq", GROQ) == "llama-3.3-70b-versatile"
    monkeypatch.setenv("SCOUT_RESULTS", str(tmp_path / "missing.json"))
    assert pick_model("groq", GROQ) == "llama-3.3-70b-versatile"


def test_scout_scores_pick_the_best_listed_model(tmp_path, monkeypatch):
    scout_file(tmp_path, monkeypatch, [entry("groq", "qwen3-coder-32b", 91), entry("groq", "llama-3.1-8b-instant", 60),
                                       entry("groq", "not-listed-here", 99), entry("gemini", "x", 100),
                                       entry("groq", "llama-3.3-70b-versatile", 95, "rejected")])
    assert pick_model("groq", GROQ) == "qwen3-coder-32b"       # unlisted and non-routed entries are ignored


def test_scout_removed_models_are_never_auto_picked(tmp_path, monkeypatch):
    scout_file(tmp_path, monkeypatch, [entry("groq", "llama-3.3-70b-versatile", 0, "removed")])
    assert pick_model("groq", GROQ) == "qwen3-coder-32b"


def test_openrouter_scout_score_never_overrides_the_free_check(tmp_path, monkeypatch):
    scout_file(tmp_path, monkeypatch, [entry("openrouter", "q/coder:free", 99)])
    models = [m("q/coder:free", free=False), m("meta-llama/llama-3.3-70b-instruct:free", free=True)]
    assert pick_model("openrouter", models) == "meta-llama/llama-3.3-70b-instruct:free"


def test_openrouter_free_means_every_price_exactly_zero():
    def handler(req):
        return httpx.Response(200, json={"data": [
            {"id": "a/x:free", "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "b/y:free", "pricing": {"prompt": "0", "completion": "0.0000001"}},
            {"id": "c/z:free"},
            {"id": "d/w", "pricing": {"prompt": "0", "completion": "0", "request": "0"}}]})

    p = Provider("openrouter", "OpenRouter", AUTO, "or-k", "https://or.test/v1", "")
    got = {x["id"]: x["free"] for x in llm.list_models(httpx.Client(transport=httpx.MockTransport(handler)), p)}
    assert got == {"a/x:free": True, "b/y:free": False, "c/z:free": False, "d/w": True}


def test_openrouter_auto_rechecks_price_on_every_resolve():
    llm._cache.clear()
    state = {"price": "0", "calls": 0}

    def handler(req):
        state["calls"] += 1
        return httpx.Response(200, json={"data": [
            {"id": "qwen/qwen3-coder:free", "pricing": {"prompt": "0", "completion": state["price"]}},
            {"id": "meta-llama/llama-3.3-70b-instruct:free", "pricing": {"prompt": "0", "completion": "0"}}]})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    p = Provider("openrouter", "OpenRouter", AUTO, "or-unique-9", "https://or.test/v1", "")
    assert resolve_auto(http, p).model == "qwen/qwen3-coder:free"
    state["price"] = "0.000002"                        # became paid: the next resolve must notice
    assert resolve_auto(http, p).model == "meta-llama/llama-3.3-70b-instruct:free"
    assert state["calls"] == 2


def test_auto_cache_follows_the_scout_file(tmp_path, monkeypatch):
    llm._cache.clear()
    http = httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"data": [{"id": x["id"]} for x in GROQ]})))
    p = Provider("groq", "Groq", AUTO, "gq-unique-7", "https://groq.test/v1", "")
    assert resolve_auto(http, p).model == "llama-3.3-70b-versatile"
    scout_file(tmp_path, monkeypatch, [entry("groq", "qwen3-coder-32b", 80)])
    assert resolve_auto(http, p).model == "qwen3-coder-32b"


# ---- Discover free models page -------------------------------------------------------------------

OR_LIST = {"data": [
    {"id": "z/coder:free", "pricing": {"prompt": "0", "completion": "0"}, "context_length": 131072,
     "supported_parameters": ["tools"]},
    {"id": "z/paid-model", "pricing": {"prompt": "0.000001", "completion": "0.000002"}, "context_length": 131072}]}
MODELS_DEV = {
    "groq": {"name": "Groq", "models": {"qwen3-coder-32b": {"id": "qwen3-coder-32b", "tool_call": True,
                                                             "limit": {"context": 131072}, "cost": {"input": 0.3, "output": 0.6}}}},
    "acme-coding-plan": {"name": "Acme Coding Plan", "models": {"acme-1": {"id": "acme-1", "cost": {"input": 0, "output": 0}}}},
    "newcloud": {"name": "NewCloud", "doc": "https://newcloud.example/docs", "models": {
        "nc-coder": {"id": "nc-coder", "limit": {"context": 65536}, "cost": {"input": 0, "output": 0}}}},
}


def catalog_http(calls, fail_litellm=True):
    def handler(req):
        calls.append(str(req.url))
        url = str(req.url)
        if url == fc.SOURCES["openrouter"]:
            return httpx.Response(200, json=OR_LIST)
        if url == fc.SOURCES["models.dev"]:
            return httpx.Response(200, json=MODELS_DEV)
        return httpx.Response(404, json={})
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def test_discover_page_fetches_catalogues_and_limits_checks(authed, app, settings):
    calls = []
    app.state.llm_http_factory = catalog_http(calls)
    page = authed.get("/ai").text
    assert 'href="/ai/models"' in page
    page = authed.get("/ai/models").text
    assert "No list yet." in page and "Check for new free models" in page
    post(authed, "/ai/models/check", page="/ai/models")
    assert len(calls) == 3
    page = authed.get("/ai/models").text
    assert "Found 2 free models" in page
    assert "z/coder:free" in page and "qwen3-coder-32b" in page
    assert "z/paid-model" not in page and "acme-1" not in page and "nc-coder" not in page   # paid / plan / unverified
    assert "litellm failed (HTTP 404)" in page
    assert 'href="https://openrouter.ai/keys" target="_blank" rel="noopener noreferrer"' in page
    assert "style=" not in page and "<script>" not in page
    post(authed, "/ai/models/check", page="/ai/models")          # within 12 h: no network
    assert len(calls) == 3 and "next check is allowed after 12 h" in authed.get("/ai/models").text
    page = authed.get("/ai/models?all=1").text
    assert "nc-coder" in page and "unverified $0" in page


def test_new_models_are_flagged_and_ready_ones_can_be_used(authed, app, settings, monkeypatch, tmp_path):
    cat, seen = fc.build({"openrouter": OR_LIST, "models.dev": MODELS_DEV}, [], {}, "2026-12-01")
    more = {"data": OR_LIST["data"] + [{"id": "y/brand-new:free", "pricing": {"prompt": "0", "completion": "0"}}]}
    cat, _ = fc.build({"openrouter": more, "models.dev": MODELS_DEV}, [], seen, "2026-12-02")
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(cat))
    monkeypatch.setenv("SCOUT_CATALOG", str(path))
    post(authed, "/ai", {"chain": "groq", "groq_keys": "gq-key-1234"}, page="/ai")    # a Groq key -> ready
    page = authed.get("/ai/models").text
    assert "From the free-ai-kit model scout" in page and "Check for new free models" not in page
    assert page.count(">NEW<") == 1 and "1 new" in page
    assert "Use and test" in page                                   # groq has a key -> ready
    app.state.llm_http_factory = lambda: httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"data": [{"id": "qwen3-coder-32b"}]})))
    r = post(authed, "/ai/models/use", {"provider": "groq", "model": "qwen3-coder-32b"}, page="/ai/models")
    assert r.status_code == 303 and r.headers["location"] == "/ai"
    with db.session(settings) as conn:
        assert db.get_setting(conn, llm.UI_SETTING)["providers"]["groq"]["model"] == "qwen3-coder-32b"
    assert "model set to qwen3-coder-32b; key works" in authed.get("/ai").text
    post(authed, "/ai/models/use", {"provider": "groq", "model": "made-up-model"}, page="/ai/models")
    assert "in the free-model list for this provider" in authed.get("/ai/models").text
