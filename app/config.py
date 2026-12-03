"""Runtime configuration, read from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


# Tailoring providers, tried in this order unless LLM_CHAIN says otherwise.
LLM_PROVIDERS = ("anthropic", "openai", "gemini", "xai", "bedrock", "deepseek", "qwen", "openrouter", "groq",
                 "ollama_cloud", "ollama")


def _llm_env() -> dict[str, dict[str, str]]:
    """Per provider: <NAME>_API_KEY, <NAME>_MODEL, <NAME>_BASE_URL."""
    out = {}
    for name in LLM_PROVIDERS:
        up = name.upper()
        out[name] = {"key": os.environ.get(f"{up}_API_KEY", "").strip(),
                     "model": os.environ.get(f"{up}_MODEL", "").strip(),
                     "base_url": os.environ.get(f"{up}_BASE_URL", "").strip()}
    # AWS's own name for a Bedrock API key works too
    out["bedrock"]["key"] = out["bedrock"]["key"] or os.environ.get("AWS_BEARER_TOKEN_BEDROCK", "").strip()
    return out


def _chain() -> tuple[str, ...]:
    raw = os.environ.get("LLM_CHAIN", "")
    names = [n.strip().lower() for n in raw.split(",") if n.strip()] or list(LLM_PROVIDERS)
    return tuple(dict.fromkeys(n for n in names if n in LLM_PROVIDERS))


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Settings:
    data_dir: str
    secret_key: str
    app_password: str
    anthropic_api_key: str
    anthropic_model: str
    adzuna_app_id: str
    adzuna_app_key: str
    max_tailors_per_day: int
    contact_email: str
    cookie_secure: bool
    auto_refresh_hours: int
    llm_chain: tuple[str, ...] = LLM_PROVIDERS
    llm: dict = field(default_factory=dict)
    # Off by default: single-user app on your own computer, no login page. Requests from other machines
    # are refused instead. Set REQUIRE_LOGIN=1 only when hosting it somewhere others could reach.
    require_login: bool = False


def get_settings() -> Settings:
    """Read settings at call time so tests can change the environment."""
    return Settings(
        data_dir=os.environ.get("DATA_DIR", "./data"),
        secret_key=os.environ.get("SECRET_KEY", ""),
        app_password=os.environ.get("APP_PASSWORD", ""),
        anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
        anthropic_model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
        adzuna_app_id=os.environ.get("ADZUNA_APP_ID", ""),
        adzuna_app_key=os.environ.get("ADZUNA_APP_KEY", ""),
        max_tailors_per_day=_int("MAX_TAILORS_PER_DAY", 30),
        contact_email=os.environ.get("CONTACT_EMAIL", ""),
        cookie_secure=os.environ.get("COOKIE_SECURE", "1") != "0",
        auto_refresh_hours=_int("AUTO_REFRESH_HOURS", 0),
        llm_chain=_chain(),
        llm=_llm_env(),
        require_login=os.environ.get("REQUIRE_LOGIN", "0") == "1",
    )


def validate_for_serving(s: Settings) -> None:
    """Refuse to start an internet-facing app with weak or missing secrets."""
    problems = []
    if len(s.secret_key) < 32:
        problems.append("SECRET_KEY must be set to a random string of at least 32 characters")
    if s.require_login and len(s.app_password) < 12:
        problems.append("REQUIRE_LOGIN=1 needs APP_PASSWORD set to at least 12 characters")
    if problems:
        raise RuntimeError("Invalid configuration: " + "; ".join(problems))
