import json

import httpx

from app.llm import Provider, chain, not_configured
from app.tailor import tailor_with_fallback

from .conftest import MASTER, TAILORED
from .test_app import post


def test_bedrock_needs_only_a_key(settings, monkeypatch):
    assert "Amazon Ergo (Bedrock): no BEDROCK_API_KEY" in not_configured(settings)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "bdr-key")          # AWS's own variable name works
    from app.config import get_settings
    p = next(p for p in chain(get_settings()) if p.name == "bedrock")
    assert p.model == "global.amazon.ergo-1.0" and p.key == "bdr-key"
    assert p.base_url == "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1"


def test_bedrock_request_shape():
    seen = []

    def handler(req):
        seen.append((str(req.url), req.headers["authorization"], json.loads(req.content)))
        call = {"type": "function", "function": {"name": "submit_tailored_resume", "arguments": json.dumps(TAILORED)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

    p = Provider("bedrock", "Amazon Ergo (Bedrock)", "global.amazon.ergo-1.0", "bdr-key",
                 "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1", "")
    res, failures = tailor_with_fallback([p], None, httpx.Client(transport=httpx.MockTransport(handler)),
                                         MASTER, "Backend Engineer", "Acme", "Java")
    url, auth, body = seen[0]
    assert url.endswith("/openai/v1/chat/completions") and auth == "Bearer bdr-key"
    assert body["model"] == "global.amazon.ergo-1.0" and body["max_completion_tokens"] == 16000
    assert body["reasoning_effort"] == "medium" and "max_tokens" not in body
    assert res.model == "Amazon Ergo (Bedrock) (global.amazon.ergo-1.0)" and failures == []


def test_bedrock_save_and_test_pings_instead_of_listing_models(authed, app):
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    app.state.llm_http_factory = lambda: httpx.Client(transport=httpx.MockTransport(handler))
    post(authed, "/ai", {"chain": "bedrock", "bedrock_keys": "bdr-long-term-9876", "test": "bedrock"}, page="/ai")
    page = authed.get("/ai").text
    assert calls == ["/openai/v1/chat/completions"]
    assert "Amazon Ergo (Bedrock): key works" in page and "global.amazon.ergo-1.0" in page
    assert "Generate a long-term key" in page
