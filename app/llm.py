"""Which AI providers can tailor a resume, and in what order they are tried."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path

import httpx

from . import db
from .config import Settings
from .free_catalog import all_zero
from .textutil import safe_url

UI_SETTING = "ai_providers"   # {"chain": [...], "providers": {name: {"keys": <sealed>, "model", "base_url"}}}

_TRAINS = "free tier: may use your resume to train models"

# name -> (label, default OpenAI-compatible base URL, needs an API key, privacy note shown in the UI)
PROVIDERS = {
    "anthropic": ("Claude", "", True, ""),
    "openai": ("ChatGPT", "https://api.openai.com/v1", True, ""),
    "gemini": ("Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", True, _TRAINS),
    "xai": ("Grok", "https://api.x.ai/v1", True, ""),
    # Amazon Ergo on Bedrock's OpenAI-compatible endpoint; a Bedrock API key is the bearer token.
    # Bedrock has no /models listing, so the model ID is preset (DEFAULT_MODELS).
    "bedrock": ("Amazon Ergo (Bedrock)", "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1", True,
                "paid; zero data retention"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com", True, "data stored in China"),
    # Alibaba Cloud Model Studio, international (Singapore) endpoint; keys are tied to a region
    "qwen": ("Qwen", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", True, "Alibaba Cloud"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", True, _TRAINS),
    "groq": ("Groq", "https://api.groq.com/openai/v1", True, _TRAINS),
    # Ollama's hosted models (paid per token since 2026, no free usage tier); same API as a local Ollama
    "ollama_cloud": ("Ollama Cloud", "https://ollama.com/v1", True, "paid per token"),
    "ollama": ("Ollama (local)", "http://localhost:11434/v1", False, ""),
}


AUTO = "auto"
# providers whose API cannot list models: blank model means this one
DEFAULT_MODELS = {"bedrock": "global.amazon.ergo-1.0"}


@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    model: str
    key: str
    base_url: str
    note: str

    @property
    def tag(self) -> str:
        return f"{self.label} ({'auto model' if self.model == AUTO else self.model})"


def _resolve(settings: Settings, name: str) -> tuple[list[Provider], str]:
    """One Provider per API key (<NAME>_API_KEY may hold several, comma-separated, tried in order)."""
    label, default_url, needs_key, note = PROVIDERS[name]
    if name == "anthropic":
        key, model, base = settings.anthropic_api_key, settings.anthropic_model, ""
    else:
        cfg = settings.llm.get(name, {})
        key, model, base = cfg.get("key", ""), cfg.get("model", ""), cfg.get("base_url", "")
    up = name.upper()
    keys = [k.strip() for k in key.split(",") if k.strip()]
    if needs_key and not keys:
        return [], f"{label}: no {up}_API_KEY"
    if not model:
        if not needs_key:                      # local Ollama: only used when you name a model
            return [], f"{label}: no {up}_MODEL"
        model = DEFAULT_MODELS.get(name, AUTO)
    url = (base or default_url).rstrip("/")
    if len(keys) <= 1:
        return [Provider(name, label, model, keys[0] if keys else "", url, note)], ""
    return [Provider(name, f"{label} key {i}", model, k, url, note) for i, k in enumerate(keys, 1)], ""


def chain(settings: Settings) -> list[Provider]:
    """Configured providers in the order they will be tried."""
    return [p for n in settings.llm_chain for p in _resolve(settings, n)[0]]


def not_configured(settings: Settings) -> list[str]:
    """Why each provider in LLM_CHAIN is being skipped (for the Resume page)."""
    return [why for why in (_resolve(settings, n)[1] for n in settings.llm_chain) if why]


# ---- keys entered in the UI (stored encrypted in the settings table) ---------------------

def _fernet(settings: Settings):
    from cryptography.fernet import Fernet

    digest = hashlib.sha256(b"jobportal/ai-keys:" + settings.secret_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def seal(settings: Settings, keys: list[str]) -> str:
    return _fernet(settings).encrypt(",".join(keys).encode("utf-8")).decode("ascii")


def unseal(settings: Settings, token: str) -> list[str] | None:
    """Saved keys, or None when they can't be decrypted (SECRET_KEY changed)."""
    from cryptography.fernet import InvalidToken

    try:
        raw = _fernet(settings).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None
    return [k for k in raw.split(",") if k]


def split_keys(raw: str) -> list[str]:
    return [k.strip() for k in (raw or "").replace("\n", ",").split(",") if k.strip()]


def _load_ui(conn) -> dict:
    ui = db.get_setting(conn, UI_SETTING, {}) or {}
    return ui if isinstance(ui, dict) else {}


def effective(settings: Settings, conn) -> Settings:
    """Settings with the UI's providers applied on top of the environment (UI wins per field)."""
    ui = _load_ui(conn)
    llm = {n: dict(settings.llm.get(n, {})) for n in PROVIDERS if n != "anthropic"}
    anthropic_key, anthropic_model = settings.anthropic_api_key, settings.anthropic_model
    for name, cfg in (ui.get("providers") or {}).items():
        if name not in PROVIDERS or not isinstance(cfg, dict):
            continue
        keys = unseal(settings, cfg["keys"]) if cfg.get("keys") else None
        model = cfg.get("model") or ""
        if name == "anthropic":
            anthropic_key = ",".join(keys) if keys else anthropic_key
            anthropic_model = model or anthropic_model
            continue
        if keys:
            llm[name]["key"] = ",".join(keys)
        if model:
            llm[name]["model"] = model
        if cfg.get("base_url"):
            llm[name]["base_url"] = cfg["base_url"]
    chain_order = tuple(n for n in ui.get("chain") or [] if n in PROVIDERS) or settings.llm_chain
    return replace(settings, anthropic_api_key=anthropic_key, anthropic_model=anthropic_model,
                   llm=llm, llm_chain=chain_order)


def _hints(keys: list[str]) -> list[str]:
    return ["…" + k[-4:] if len(k) > 8 else "…" for k in keys]


def provider_rows(settings: Settings, conn) -> list[dict]:
    """What the AI providers page shows. Never includes key values, only their last 4 characters."""
    ui = _load_ui(conn).get("providers") or {}
    eff = effective(settings, conn)
    order = list(eff.llm_chain) + [n for n in PROVIDERS if n not in eff.llm_chain]
    rows = []
    for name in order:
        label, default_url, needs_key, note = PROVIDERS[name]
        saved = ui.get(name) if isinstance(ui.get(name), dict) else {}
        env_key = settings.anthropic_api_key if name == "anthropic" else settings.llm.get(name, {}).get("key", "")
        env_model = settings.anthropic_model if name == "anthropic" else settings.llm.get(name, {}).get("model", "")
        app_keys = unseal(settings, saved["keys"]) if saved.get("keys") else None
        if app_keys:
            source, hints = "app", _hints(app_keys)
        elif split_keys(env_key):
            source, hints = "env", _hints(split_keys(env_key))
        else:
            source, hints = "", []
        test = db.get_setting(conn, f"ai_test:{name}") or {}
        rows.append({"name": name, "label": label, "note": note, "needs_key": needs_key, "test": test,
                     "in_chain": name in eff.llm_chain, "source": source, "hints": hints,
                     "unreadable": bool(saved.get("keys")) and app_keys is None,
                     "model": saved.get("model", ""), "env_model": env_model,
                     "base_url": saved.get("base_url", ""), "default_url": default_url})
    return rows


def save_from_form(settings: Settings, conn, form) -> list[str]:
    """Apply the AI providers form. Blank key field keeps saved keys. Returns problems to show."""
    problems = []
    ui = _load_ui(conn)
    providers = ui.get("providers") if isinstance(ui.get("providers"), dict) else {}
    names = [n.strip().lower() for n in str(form.get("chain", "")).replace("\n", ",").split(",") if n.strip()]
    unknown = [n for n in names if n not in PROVIDERS]
    if unknown:
        problems.append("Unknown providers ignored: " + ", ".join(unknown[:5]))
    ui["chain"] = list(dict.fromkeys(n for n in names if n in PROVIDERS))
    for name in PROVIDERS:
        cfg = dict(providers.get(name) or {})
        if form.get(f"{name}_clear"):
            cfg.pop("keys", None)
        elif split_keys(str(form.get(f"{name}_keys", ""))):
            cfg["keys"] = seal(settings, split_keys(str(form.get(f"{name}_keys", ""))))
        cfg["model"] = str(form.get(f"{name}_model", "")).strip()[:200]
        base = str(form.get(f"{name}_base_url", "")).strip()
        if base and not safe_url(base):
            problems.append(f"{PROVIDERS[name][0]}: base URL must start with http:// or https://")
            base = cfg.get("base_url", "")
        cfg["base_url"] = base[:300]
        providers[name] = {k: v for k, v in cfg.items() if v}
    ui["providers"] = {k: v for k, v in providers.items() if v}
    db.set_setting(conn, UI_SETTING, ui)
    return problems


# ---- automatic model choice ---------------------------------------------------------------

# Families to prefer, best first, per provider. Matched against the model id; ties go to the newest.
FAMILIES = {
    "anthropic": [r"sonnet", r"opus", r"haiku"],
    "openai": [r"^gpt-\d", r"^o\d"],
    "gemini": [r"gemini-[\d.]+-flash(?!-lite)", r"gemini-[\d.]+-pro", r"gemini"],   # flash: best free-tier quota
    "xai": [r"^grok-\d"],
    "deepseek": [r"deepseek-chat", r"deepseek-v", r"deepseek"],
    "qwen": [r"qwen-?max", r"qwen3", r"qwen-plus", r"qwen"],
    "openrouter": [r"qwen", r"deepseek", r"llama", r"gemini", r"gpt-oss", r"mistral", r"glm", r"kimi"],
    "groq": [r"llama-3\.3-70b|llama-4", r"gpt-oss-120b", r"qwen", r"deepseek", r"llama"],
    "ollama_cloud": [r"qwen", r"deepseek", r"gpt-oss", r"llama", r"glm", r"kimi"],
    "ollama": [r"qwen", r"deepseek", r"gpt-oss", r"llama", r"mistral", r"gemma"],
}
_NOT_CHAT = re.compile(r"embed|whisper|tts|transcri|dall-?e|image|imagen|audio|realtime|moderation|search|"
                       r"guard|rerank|speech|ocr|veo|lyria|computer-use|davinci|babbage|aqa|learnlm|"
                       r"vision-preview|instruct$|-thinking-exp", re.I)
_SMALL = re.compile(r"mini|nano|lite|small|tiny|haiku|flash-8b|(?<![\d.])[1-9](\.\d)?b\b", re.I)
_cache: dict[tuple, tuple[float, str]] = {}
CACHE_SECONDS = 24 * 3600


def list_models(http: httpx.Client, p: Provider) -> list[dict]:
    """The provider's model list: [{'id', 'created', 'free'}]."""
    if p.name == "anthropic":
        r = http.get("https://api.anthropic.com/v1/models", params={"limit": 100},
                     headers={"x-api-key": p.key, "anthropic-version": "2023-06-01"})
    else:
        r = http.get(f"{p.base_url}/models", headers={"Authorization": f"Bearer {p.key}"} if p.key else {})
    r.raise_for_status()
    data = r.json()
    items = data.get("data") if isinstance(data, dict) else data
    out = []
    for m in items or []:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        mid = str(m["id"]).removeprefix("models/")
        created = m.get("created") or 0
        if isinstance(m.get("created_at"), str):
            created = int(re.sub(r"\D", "", m["created_at"])[:14] or 0)
        pricing = m.get("pricing") or {}
        # OpenRouter: free only when every listed price is exactly zero (a ':free' id alone is not enough)
        free = all_zero(pricing) if p.name == "openrouter" else (mid.endswith(":free") or all_zero(pricing))
        out.append({"id": mid, "created": created if isinstance(created, (int, float)) else 0, "free": free})
    return out


def _version_key(mid: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", mid)[:4])


# The free-ai-kit model scout (sibling folder) scores free models on small coding tasks. SCOUT_RESULTS points at
# its scout/models.json ("off" disables); unset means the kit's default path when that file exists.
KIT_SCOUT_DIR = Path(__file__).resolve().parents[2] / "free-ai-kit" / "scout"
_SCOUT_LIVE = ("probation", "active", "strong")


def scout_file(env: str, name: str) -> Path | None:
    raw = os.environ.get(env)
    if raw is None:
        path = KIT_SCOUT_DIR / name
    elif raw.strip().lower() in ("", "0", "off", "none"):
        return None
    else:
        path = Path(raw.strip()).expanduser()
    return path if path.is_file() else None


def scout_results(name: str) -> tuple[dict[str, float], frozenset, float]:
    """({model: score} of free models the scout keeps in its router, models it removed, file mtime) for a provider."""
    path = scout_file("SCOUT_RESULTS", "models.json")
    if not path:
        return {}, frozenset(), 0.0
    try:
        data, mtime = json.loads(path.read_text()), path.stat().st_mtime
    except (OSError, ValueError):
        return {}, frozenset(), 0.0
    scores, removed = {}, set()
    for e in data.get("models") or [] if isinstance(data, dict) else []:
        if not isinstance(e, dict) or e.get("provider") != name or not e.get("model"):
            continue
        mid = str(e["model"]).removeprefix("models/")
        score = (e.get("scores") or {}).get("score")
        if e.get("status") == "removed":
            removed.add(mid)
        elif e.get("status") in _SCOUT_LIVE and isinstance(score, (int, float)):
            scores[mid] = float(score)
    return scores, frozenset(removed), mtime


def pick_model(name: str, models: list[dict], scout: tuple | None = None) -> str | None:
    """Best chat model for tailoring: the scout's best-scoring model when one is listed, else preferred family,
    full-size over mini/lite, newest first. OpenRouter only ever picks free models."""
    scores, removed, _ = scout if scout is not None else scout_results(name)
    cands = [m for m in models if not _NOT_CHAT.search(m["id"]) and m["id"] not in removed]
    if name == "openrouter":
        cands = [m for m in cands if m["free"]]
    if not cands:
        return None
    families = FAMILIES.get(name, [])

    def rank(m: dict) -> tuple:
        fam = next((i for i, rx in enumerate(families) if re.search(rx, m["id"], re.I)), len(families))
        return (fam, 1 if _SMALL.search(m["id"]) else 0, -float(m["created"] or 0),
                tuple(-n for n in _version_key(m["id"])), m["id"])

    scored = [m for m in cands if m["id"] in scores]
    if scored:
        return sorted(scored, key=lambda m: (-scores[m["id"]], rank(m)))[0]["id"]
    return sorted(cands, key=rank)[0]["id"]


def resolve_auto(http: httpx.Client, p: Provider) -> Provider:
    """Provider with a concrete model. Auto choices are cached for a day per provider, key and scout file, except
    OpenRouter: its list is fetched on every resolve so the price is re-checked to be exactly zero each time."""
    if p.model != AUTO:
        return p
    scout = scout_results(p.name)
    ck = (p.name, hashlib.sha256(p.key.encode()).hexdigest()[:16], scout[2])
    hit = _cache.get(ck)
    if hit and time.time() - hit[0] < CACHE_SECONDS and p.name != "openrouter":
        return replace(p, model=hit[1])
    picked = pick_model(p.name, list_models(http, p), scout)
    if not picked:
        raise LookupError("no suitable model in the provider's list; set one on the AI providers page")
    _cache[ck] = (time.time(), picked)
    return replace(p, model=picked)


class _Tested(Exception):
    def __init__(self, result: dict):
        super().__init__("tested")
        self.result = result


def test_provider(settings: Settings, conn, http: httpx.Client, name: str) -> dict:
    """Check the first key of a provider and show which model would be used. Never stores key values."""
    providers = [p for p in _resolve(effective(settings, conn), name)[0]]
    if not providers:
        result = {"ok": False, "detail": _resolve(effective(settings, conn), name)[1] or "not configured"}
    else:
        p = providers[0]
        try:
            if name in DEFAULT_MODELS:             # no model list (Bedrock): send a tiny real request instead
                r = http.post(f"{p.base_url}/chat/completions", headers={"Authorization": f"Bearer {p.key}"},
                              json={"model": p.model, "max_completion_tokens": 256,
                                    "messages": [{"role": "user", "content": "Reply with OK."}]})
                r.raise_for_status()
                raise _Tested({"ok": True, "model": p.model, "count": 1, "auto": False, "detail": ""})
            models = list_models(http, p)
            chosen = p.model if p.model != AUTO else pick_model(name, models)
            available = p.model == AUTO or any(m["id"] == p.model for m in models)
            result = {"ok": bool(chosen), "model": chosen or "", "count": len(models), "auto": p.model == AUTO,
                      "detail": "" if available else f"'{p.model}' is not in this key's model list"}
        except _Tested as done:
            result = done.result
        except Exception as exc:  # noqa: BLE001 - shown to the user, secret-free
            from .tailor import describe_failure
            result = {"ok": False, "detail": describe_failure(exc)}
    result["at"] = db.now_iso()
    db.set_setting(conn, f"ai_test:{name}", result)
    return result
