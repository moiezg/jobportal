import json

import httpx
import pytest

from app.llm import Provider, chain, not_configured
from app.tailor import TailorError, tailor_openai_compat, tailor_with_fallback

from .conftest import MASTER, TAILORED, FakeClient
from .test_app import post, seed


def prov(name, label, url=None, key="k-secret"):
    return Provider(name, label, f"{name}-model", key, url or f"https://{name}.test/v1", "")


def tool_reply(payload):
    call = {"type": "function", "function": {"name": "submit_tailored_resume", "arguments": json.dumps(payload)}}
    return {"choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "tool_calls": [call]}}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 400}}


def http_for(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_openai_compat_forced_tool_call():
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        assert req.headers["authorization"] == "Bearer k-secret"
        return httpx.Response(200, json=tool_reply(TAILORED))

    res = tailor_openai_compat(http_for(handler), prov("openai", "ChatGPT"), MASTER, "Backend", "Acme", "Java")
    assert res.resume["name"] == "Asha Rao" and res.input_tokens == 900 and not res.warnings
    body = seen[0]
    assert body["tool_choice"]["function"]["name"] == "submit_tailored_resume"
    assert body["max_completion_tokens"] and "max_tokens" not in body


def test_openai_compat_falls_back_to_plain_json_when_tools_unsupported():
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if "tools" in body:
            return httpx.Response(404, json={"error": {"message": "No endpoints found that support tool use"}})
        text = "Here you go:\n```json\n" + json.dumps(TAILORED) + "\n```"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": text}}]})

    p = prov("openrouter", "OpenRouter")
    res = tailor_openai_compat(http_for(handler), p, MASTER, "Backend", "Acme", "Java")
    assert res.resume["name"] == "Asha Rao" and len(bodies) == 2
    assert "JSON schema" in bodies[1]["messages"][0]["content"] and bodies[1]["max_tokens"]


def test_chain_falls_through_in_order_and_reports_why():
    class OutOfCredit(Exception):
        status_code = 400

    def anthropic_factory(key):
        raise OutOfCredit("credit balance too low; key=k-secret")

    def handler(req):
        if req.url.host == "openai.test":
            return httpx.Response(429, json={"error": {"message": "quota for sk-live-abc"}})
        if req.url.host == "gemini.test":     # answers, but with a useless payload
            return httpx.Response(200, json=tool_reply({"name": "x", "experience": []}))
        return httpx.Response(200, json=tool_reply(TAILORED))

    providers = [Provider("anthropic", "Claude", "claude-sonnet-5-5", "k", "", ""),
                 prov("openai", "ChatGPT"), prov("gemini", "Gemini"), prov("xai", "Grok")]
    res, failures = tailor_with_fallback(providers, anthropic_factory, http_for(handler),
                                         MASTER, "Backend", "Acme", "Java")
    assert res.model == "Grok (xai-model)"
    assert [f.split(":")[0] for f in failures] == ["Claude", "ChatGPT", "Gemini"]
    assert "429, rate limit" in failures[1] and "incomplete resume" in failures[2]
    assert "secret" not in " ".join(failures) and "sk-live" not in " ".join(failures)


def test_chain_all_fail_and_unreachable_local_model():
    def handler(req):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(TailorError) as err:
        tailor_with_fallback([prov("ollama", "Ollama (local)", "http://localhost:11434/v1", key="")],
                             None, http_for(handler), MASTER, "t", "c", "d")
    assert "Every AI provider failed" in str(err.value) and "not reachable" in str(err.value)
    with pytest.raises(TailorError, match="No AI provider"):
        tailor_with_fallback([], None, http_for(handler), MASTER, "t", "c", "d")


def test_chain_configuration(settings, monkeypatch):
    assert [p.name for p in chain(settings)] == ["anthropic"]
    assert "ChatGPT: no OPENAI_API_KEY" in not_configured(settings)

    monkeypatch.setenv("LLM_CHAIN", "ollama, groq, bogus, anthropic")
    monkeypatch.setenv("OLLAMA_MODEL", "llama-local")
    monkeypatch.setenv("GROQ_API_KEY", "g")
    from app.config import get_settings

    s = get_settings()
    providers = chain(s)
    assert [p.name for p in providers] == ["ollama", "groq", "anthropic"]
    assert providers[0].base_url == "http://localhost:11434/v1" and providers[0].key == ""
    assert providers[1].model == "auto" and providers[1].tag == "Groq (auto model)"   # key, no model: auto-pick
    assert not_configured(s) == []
    monkeypatch.delenv("OLLAMA_MODEL")
    assert "Ollama (local): no OLLAMA_MODEL" in not_configured(get_settings())        # local stays opt-in


def test_app_shows_fallback(authed, app, settings, monkeypatch):
    class Overloaded(Exception):
        status_code = 529

    def factory(key):
        raise Overloaded()

    monkeypatch.setitem(settings.llm, "groq", {"key": "g", "model": "free-model", "base_url": ""})
    app.state.llm_factory = factory
    app.state.llm_http_factory = lambda: http_for(lambda req: httpx.Response(200, json=tool_reply(TAILORED)))
    seed(settings)
    post(authed, "/resume", {"resume_text": MASTER}, page="/resume")
    assert "Groq (free-model)" in authed.get("/resume").text

    r = post(authed, "/jobs/1/tailor", {}, page="/jobs/1")
    assert r.status_code == 303 and r.headers["location"].startswith("/tailored/")
    page = authed.get(r.headers["location"]).text
    assert "Groq (free-model)" in page and "Claude: HTTP 529" in page


def test_fake_anthropic_client_still_first(settings):
    fake = FakeClient(TAILORED)
    res, failures = tailor_with_fallback(chain(settings), lambda key: fake, http_for(lambda r: None),
                                         MASTER, "t", "c", "d")
    assert res.model == "Claude (claude-sonnet-5-5)" and failures == [] and len(fake.calls) == 1


def test_deepseek_and_qwen_endpoints_and_privacy_notes(settings, monkeypatch, authed):
    for name in ("deepseek", "qwen"):
        monkeypatch.setitem(settings.llm, name, {"key": "k", "model": f"{name}-chat", "base_url": ""})
    by_name = {p.name: p for p in chain(settings)}
    assert by_name["deepseek"].base_url == "https://api.deepseek.com"
    assert by_name["qwen"].base_url == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    assert [p.name for p in chain(settings)] == ["anthropic", "deepseek", "qwen"]
    html = authed.get("/resume").text
    assert "DeepSeek (deepseek-chat) <strong>(data stored in China)</strong>" in html

    urls = []

    def handler(req):
        urls.append(str(req.url))
        return httpx.Response(200, json=tool_reply(TAILORED))

    res, _ = tailor_with_fallback([by_name["qwen"]], None, http_for(handler), MASTER, "t", "c", "d")
    assert res.model == "Qwen (qwen-chat)"
    assert urls == ["https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"]


def text_reply(text, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": text}}]}


def test_ignored_tool_call_retries_as_plain_json():
    bodies = []

    def handler(req):
        body = json.loads(req.content)
        bodies.append(body)
        if "tools" in body:                   # 200, but the model just chats instead of calling the tool
            return httpx.Response(200, json=text_reply("Sure! Here is a tailored resume for you..."))
        return httpx.Response(200, json=text_reply(json.dumps(TAILORED)))

    res = tailor_openai_compat(http_for(handler), prov("ollama_cloud", "Ollama Cloud"), MASTER, "t", "c", "d")
    assert res.resume["name"] == "Asha Rao" and len(bodies) == 2 and "tools" not in bodies[1]

    with pytest.raises(TailorError, match="did not return a structured resume"):
        tailor_openai_compat(http_for(lambda req: httpx.Response(200, json=text_reply("no idea"))),
                             prov("groq", "Groq"), MASTER, "t", "c", "d")

    calls = []

    def truncated(req):
        calls.append(req)
        return httpx.Response(200, json=text_reply('{"name": "Asha', finish="length"))

    with pytest.raises(TailorError, match="ran out of space"):
        tailor_openai_compat(http_for(truncated), prov("groq", "Groq"), MASTER, "t", "c", "d")
    assert len(calls) == 1                    # a cut-off answer is not retried on the same model


def test_ollama_cloud_is_its_own_provider(settings, monkeypatch):
    monkeypatch.setitem(settings.llm, "ollama_cloud", {"key": "", "model": "qwen-cloud", "base_url": ""})
    assert "Ollama Cloud: no OLLAMA_CLOUD_API_KEY" in not_configured(settings)
    monkeypatch.setitem(settings.llm, "ollama_cloud", {"key": "oc", "model": "qwen-cloud", "base_url": ""})
    cloud = next(p for p in chain(settings) if p.name == "ollama_cloud")
    assert cloud.tag == "Ollama Cloud (qwen-cloud)" and cloud.base_url == "https://ollama.com/v1"


def test_multiple_anthropic_keys_are_tried_in_order(settings, monkeypatch, authed):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-one, sk-ant-two,,sk-ant-three")
    from app.config import get_settings

    providers = chain(get_settings())
    assert [p.label for p in providers] == ["Claude key 1", "Claude key 2", "Claude key 3"]
    assert [p.key for p in providers] == ["sk-ant-one", "sk-ant-two", "sk-ant-three"]

    class NoCredit(Exception):
        status_code = 400

    used = []
    fake = FakeClient(TAILORED)

    def factory(key):
        used.append(key)
        if key == "sk-ant-one":
            raise NoCredit("Your credit balance is too low (sk-ant-one)")
        return fake

    res, failures = tailor_with_fallback(providers, factory, http_for(lambda r: None), MASTER, "t", "c", "d")
    assert used == ["sk-ant-one", "sk-ant-two"] and res.model == "Claude key 2 (claude-sonnet-5-5)"
    assert failures == ["Claude key 1: HTTP 400, request rejected; check the model name and credit balance"]

    # the Resume page names keys by position, never by value
    app_settings = get_settings()
    html = authed.get("/resume").text
    assert "sk-ant" not in html and app_settings.anthropic_api_key.startswith("sk-ant-one")


def test_bad_output_skips_remaining_keys_of_that_provider():
    class Junk:
        class messages:
            @staticmethod
            def create(**kw):
                from types import SimpleNamespace
                return SimpleNamespace(content=[SimpleNamespace(type="text", text="hi")],
                                       stop_reason="end_turn", usage=None)

    used = []

    def factory(key):
        used.append(key)
        return Junk()

    providers = [Provider("anthropic", f"Claude key {i}", "m", f"k{i}", "", "") for i in (1, 2, 3)]
    providers.append(prov("groq", "Groq"))
    res, failures = tailor_with_fallback(providers, factory,
                                         http_for(lambda r: httpx.Response(200, json=tool_reply(TAILORED))),
                                         MASTER, "t", "c", "d")
    assert used == ["k1"] and res.model == "Groq (groq-model)" and len(failures) == 1
