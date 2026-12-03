import json

import httpx

from app import llm
from app.llm import AUTO, Provider, pick_model, resolve_auto
from app.tailor import tailor_with_fallback

from .conftest import MASTER, TAILORED
from .test_app import post


def m(mid, created=0, free=False):
    return {"id": mid, "created": created, "free": free}


def test_pick_model_per_provider():
    openai = [m("text-embedding-3-large", 9), m("gpt-image-1", 9), m("whisper-1", 9), m("gpt-5-mini", 8),
              m("gpt-5", 7), m("gpt-4.1", 5), m("o4-mini", 6), m("gpt-4o-realtime-preview", 9)]
    assert pick_model("openai", openai) == "gpt-5"                       # full-size over mini, chat only
    router = [m("anthropic/claude-sonnet-5-5"), m("qwen/qwen3-coder:free", free=True),
              m("meta-llama/llama-3.3-70b-instruct:free", free=True), m("qwen/qwen3-8b:free", free=True)]
    assert pick_model("openrouter", router) == "qwen/qwen3-coder:free"  # free only, preferred family, not 8b
    assert pick_model("openrouter", [m("openai/gpt-5")]) is None         # never a paid OpenRouter model
    gemini = [m("gemini-2.5-pro"), m("gemini-2.5-flash"), m("gemini-2.5-flash-lite"), m("gemini-embedding-001")]
    assert pick_model("gemini", gemini) == "gemini-2.5-flash"            # best free-tier quota
    groq = [m("llama-3.1-8b-instant"), m("llama-3.3-70b-versatile"), m("whisper-large-v3")]
    assert pick_model("groq", groq) == "llama-3.3-70b-versatile"
    xai = [m("grok-4", 1), m("grok-4-mini", 2), m("grok-5", 3)]
    assert pick_model("xai", xai) == "grok-5"                            # newest of the family


def test_list_models_shapes_and_auto_resolution_is_cached():
    calls = []

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, json={"data": [
            {"id": "models/gemini-2.5-flash"}, {"id": "models/gemini-2.5-pro"}]})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    p = Provider("gemini", "Gemini", AUTO, "gk-unique-1", "https://g.test/v1beta/openai", "")
    assert resolve_auto(http, p).model == "gemini-2.5-flash"
    assert resolve_auto(http, p).model == "gemini-2.5-flash" and len(calls) == 1      # cached
    assert resolve_auto(http, Provider("gemini", "Gemini", "fixed", "k", "u", "")).model == "fixed"


def test_chain_picks_model_then_tailors():
    bodies = []

    def handler(req):
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "llama-3.1-8b-instant"},
                                                      {"id": "llama-3.3-70b-versatile"}]})
        body = json.loads(req.content)
        bodies.append(body)
        call = {"type": "function", "function": {"name": "submit_tailored_resume", "arguments": json.dumps(TAILORED)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    p = Provider("groq", "Groq", AUTO, "gq-unique-2", "https://groq.test/v1", "")
    res, failures = tailor_with_fallback([p], None, http, MASTER, "t", "c", "d")
    assert bodies[0]["model"] == "llama-3.3-70b-versatile" and res.model == "Groq (llama-3.3-70b-versatile)"


def test_no_usable_model_moves_on():
    http = httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"data": [{"id": "text-embedding-3-small"}]})))
    p = Provider("openai", "ChatGPT", AUTO, "ok-unique-3", "https://o.test/v1", "")
    try:
        tailor_with_fallback([p], None, http, MASTER, "t", "c", "d")
        raise AssertionError("expected failure")
    except Exception as exc:
        assert "no suitable model" in str(exc)


def test_save_and_test_saves_the_pasted_key_first(authed, app, settings):
    llm._cache.clear()
    app.state.llm_http_factory = lambda: httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"data": [{"id": "deepseek-reasoner"}, {"id": "deepseek-chat"}]})))
    page = authed.get("/ai").text
    assert "Leave blank to pick the best model automatically" in page and "Save and test DeepSeek" in page
    assert "data-warn-unsaved" in page
    # paste a key and press "Save and test" in one go: the key must be saved, then tested
    post(authed, "/ai", {"chain": "deepseek", "deepseek_keys": "sk-deep-1234abcd", "test": "deepseek"}, page="/ai")
    page = authed.get("/ai").text
    assert "AI providers saved." in page and "1 key saved here (…abcd)" in page
    assert "key works (2 models). Using deepseek-chat (picked automatically)" in page
    assert "using <code>deepseek-chat</code> (automatic)" in page

    app.state.llm_http_factory = lambda: httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(401, json={"error": "bad key"})))
    post(authed, "/ai", {"chain": "deepseek", "test": "deepseek"}, page="/ai")
    assert "HTTP 401, API key rejected" in authed.get("/ai").text
