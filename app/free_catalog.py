"""Free-model catalogue from public sources, no keys needed. Standard library only (python3.9+).

Kept in two places with the same content (minus the shebang): free-ai-kit/free_catalog.py and the job
portal's app/free_catalog.py. Change both together.

Sources (each checked live on 2026-12-03 with one fetch; all are published for programmatic use):
  openrouter  https://openrouter.ai/api/v1/models  public JSON: pricing, context, supported_parameters.
              It has no data-policy fields (checked /models and /models/<id>/endpoints), so policy is "unknown".
  models.dev  https://models.dev/api.json  open-source catalogue (providers -> models with cost, limit, tool_call).
              Many $0 entries are subscription "coding plans" or local runtimes, so $0 there is not proof of free.
  litellm     BerriAI/litellm model_prices_and_context_window.json on GitHub: used for $0 chat entries + windows.
Not used: github.com/cheahjs/free-llm-api-resources (README returned 404 on 2026-12-03: repo gone or renamed).

Free means one of: "verified $0" (OpenRouter's live price list, every price exactly 0), "documented free tier"
(curated providers in FREE_TIER below), or "listed at $0, unverified" (another catalogue says $0; check before
signing up). Anything with a non-zero price is counted as paid and never listed.
"""
from __future__ import annotations

import json
import re

UA = "free-ai-kit-scout/1 (personal use; one fetch per source per day)"
SOURCES = {
    "openrouter": "https://openrouter.ai/api/v1/models",
    "models.dev": "https://models.dev/api.json",
    "litellm": "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json",
}
CHECKED = "2026-12-03"
# Documented free tiers (kit README, checked 2026-12-03). "match": catalogue provider ids that mean this provider.
# "all": every chat model is on the free tier; otherwise only $0 entries or ids matching "pattern".
FREE_TIER = {
    "gemini": {"label": "Google AI Studio (Gemini)", "match": ["google", "gemini"], "all": False, "pattern": r"flash",
               "signup": "https://aistudio.google.com/apikey", "limits": "Free tier on Flash models; per-model RPM/RPD",
               "policy": "trains", "note": "Free-tier prompts may be used to improve Google products."},
    "groq": {"label": "Groq", "match": ["groq"], "all": True, "signup": "https://console.groq.com/keys",
             "limits": "Free tier; per-model RPM/TPM/RPD", "policy": "unknown", "note": "Check Groq's privacy policy."},
    "openrouter": {"label": "OpenRouter", "match": ["openrouter"], "all": False, "signup": "https://openrouter.ai/keys",
                   "limits": "20 req/min, 50 req/day on :free models", "policy": "unknown",
                   "note": "Many free endpoints log or train; your OpenRouter privacy settings decide which you reach."},
    "cloudflare": {"label": "Cloudflare Workers AI", "match": ["cloudflare-workers-ai", "cloudflare"], "all": True,
                   "signup": "https://dash.cloudflare.com", "limits": "10,000 Neurons/day (free plan)",
                   "policy": "no training", "note": "Stay on the Workers Free plan."},
    "nvidia": {"label": "NVIDIA build.nvidia.com", "match": ["nvidia", "nvidia_nim"], "all": True,
               "signup": "https://build.nvidia.com", "limits": "Trial credits (~1,000), ~40 RPM reported",
               "policy": "unknown", "note": "Trial credits run out; not an unlimited free tier."},
}
# $0 in a catalogue that means "paid some other way" (subscriptions, coding plans) or "runs on your machine".
NOT_FREE_TIER = re.compile(r"plan|subscri|coding|copilot|gitlab|duo|ollama|lmstudio|lemonade|local|vllm|llamafile|"
                           r"llama\.?cpp|sagemaker|vertex|azure|bedrock|opencode|kilo|qvac|-go\b|_go\b", re.I)
NOT_CHAT = re.compile(r"embed|whisper|tts|transcri|dall-?e|image|imagen|audio|realtime|moderation|guard|rerank|"
                      r"speech|ocr|veo|lyria|computer-use|clip|stable-diffusion|flux|sdxl|bge|e5-|parakeet|lora", re.I)
MIN_CONTEXT = 32768


def canonical(provider: str) -> str:
    p = str(provider or "").lower()
    for name, info in FREE_TIER.items():
        if p in info["match"]:
            return name
    return p


def zero(v) -> bool:
    try:
        return float(v) == 0
    except (TypeError, ValueError):
        return False


def all_zero(pricing) -> bool:
    return isinstance(pricing, dict) and bool(pricing) and all(zero(v) for v in pricing.values())


def _ctx(*vals):
    for v in vals:
        if isinstance(v, (int, float)) and v > 0:
            return int(v)
        if isinstance(v, str) and v.isdigit():
            return int(v)
    return None


def from_openrouter(data) -> tuple[list[dict], int]:
    items = data.get("data") if isinstance(data, dict) else data
    out, paid = [], 0
    for m in items or []:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        arch = m.get("architecture") or {}
        if "text" not in (arch.get("output_modalities") or ["text"]) or NOT_CHAT.search(str(m["id"])):
            continue
        if not all_zero(m.get("pricing")):
            paid += 1
            continue
        params = m.get("supported_parameters")
        out.append({"provider": "openrouter", "model": str(m["id"]), "free_basis": "verified $0",
                    "context": _ctx(m.get("context_length"), (m.get("top_provider") or {}).get("context_length")),
                    "tools": ("tools" in params) if isinstance(params, list) else None, "source": "openrouter"})
    return out, paid


def from_models_dev(data) -> tuple[list[dict], int]:
    out, paid = [], 0
    for pid, p in (data or {}).items():
        if not isinstance(p, dict) or canonical(pid) == "openrouter":   # OpenRouter's own live list is authoritative
            continue
        name = canonical(pid)
        tier = FREE_TIER.get(name)
        local = bool(NOT_FREE_TIER.search(pid) or NOT_FREE_TIER.search(str(p.get("name", ""))))
        for mid, m in (p.get("models") or {}).items():
            if not isinstance(m, dict):
                continue
            mods = m.get("modalities") or {}
            if "text" not in (mods.get("output") or ["text"]) or NOT_CHAT.search(str(mid)):
                continue
            cost = m.get("cost") if isinstance(m.get("cost"), dict) else {}
            listed_zero = bool(cost) and zero(cost.get("input")) and zero(cost.get("output"))
            if tier and not local and (tier["all"] or listed_zero or re.search(tier.get("pattern") or "$^", mid, re.I)):
                basis = "documented free tier"
            elif listed_zero and not local and not tier:
                basis = "listed at $0, unverified"
            else:
                paid += 1
                continue
            out.append({"provider": name, "provider_name": p.get("name") or pid, "model": str(m.get("id") or mid),
                        "free_basis": basis, "context": _ctx((m.get("limit") or {}).get("context")),
                        "tools": m.get("tool_call") if isinstance(m.get("tool_call"), bool) else None,
                        "signup": p.get("doc") or "", "source": "models.dev"})
    return out, paid


def from_litellm(data) -> list[dict]:
    out = []
    for key, m in (data or {}).items():
        if key == "sample_spec" or not isinstance(m, dict) or m.get("mode") != "chat":
            continue
        prov = str(m.get("litellm_provider") or "")
        if canonical(prov) == "openrouter" or NOT_FREE_TIER.search(prov) or NOT_CHAT.search(key):
            continue
        if not (zero(m.get("input_cost_per_token")) and zero(m.get("output_cost_per_token"))):
            continue
        name = canonical(prov)
        mid = key.split("/", 1)[1] if key.startswith(prov + "/") else key
        out.append({"provider": name, "model": mid,
                    "free_basis": "documented free tier" if name in FREE_TIER else "listed at $0, unverified",
                    "context": _ctx(m.get("max_input_tokens")), "tools": m.get("supports_function_calling"),
                    "source": "litellm"})
    return out


RANK = {"verified $0": 0, "documented free tier": 1, "listed at $0, unverified": 2}


def build(raw: dict, have_keys, seen: dict, today: str, min_context: int = MIN_CONTEXT) -> tuple[dict, dict]:
    """raw: {source: parsed JSON or None}. have_keys: provider names you hold a key for. seen: {key: first_seen}
    from earlier runs (updated copy returned). NEW = first seen today, except on the very first run."""
    merged: dict[str, dict] = {}
    paid = 0
    parts = []
    if raw.get("openrouter") is not None:
        got, n = from_openrouter(raw["openrouter"])
        parts += got
        paid += n
    if raw.get("models.dev") is not None:
        got, n = from_models_dev(raw["models.dev"])
        parts += got
        paid += n
    if raw.get("litellm") is not None:
        parts += from_litellm(raw["litellm"])
    for c in parts:
        key = f"{c['provider']}/{c['model']}"
        cur = merged.get(key)
        if cur is None:
            merged[key] = dict(c, sources=[c["source"]])
            continue
        cur["sources"] = sorted(set(cur["sources"]) | {c["source"]})
        if RANK[c["free_basis"]] < RANK[cur["free_basis"]]:
            cur["free_basis"] = c["free_basis"]
        cur["context"] = cur.get("context") or c.get("context")
        if cur.get("tools") is None:
            cur["tools"] = c.get("tools")
    first_run = not seen
    seen = dict(seen)
    have = set(have_keys or ())
    rows = []
    for key, c in merged.items():
        if c.get("context") and c["context"] < min_context:
            continue
        tier = FREE_TIER.get(c["provider"], {})
        seen.setdefault(key, today)
        rows.append({
            "key": key, "provider": c["provider"],
            "provider_name": tier.get("label") or c.get("provider_name") or c["provider"],
            "model": c["model"], "free_basis": c["free_basis"], "limits": tier.get("limits", "unknown"),
            "context": c.get("context"), "tools": c.get("tools"),
            "data_policy": tier.get("policy", "unknown"), "policy_note": tier.get("note", ""),
            "signup_url": tier.get("signup") or c.get("signup") or "", "sources": c["sources"],
            "first_seen": seen[key], "new": (not first_run) and seen[key] == today,
            "status": "ready" if c["provider"] in have else "needs sign-up"})
    rows.sort(key=lambda r: (not r["new"], r["status"] != "ready", RANK[r["free_basis"]], r["provider"], r["model"]))
    return {"version": 1, "updated": today, "checked_terms": CHECKED, "paid_filtered": paid, "candidates": rows}, seen
