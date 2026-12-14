"""Unified free-tier LLM client for PACA.

Enforces the free-model allowlist, discovers numbered API keys and account labels
from the environment, paces requests per account/org (RPM/TPM), enforces daily
request/token caps, rotates keys on 429/quota errors, caches responses on disk by
content-addressed SHA-256 keys, and logs every call to ``llm.jsonl``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Mapping, Protocol, Sequence
import uuid

import anthropic
from dotenv import load_dotenv
from openai import APIError, APIStatusError, OpenAI, RateLimitError

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

GROQ_MODELS: frozenset[str] = frozenset(
    {
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3.8-27b",
    }
)

OPENROUTER_MODELS: frozenset[str] = frozenset(
    {
        "meta/muse-ember-1.1:free",
        "recursive/flint-v1.1:free",
        "nvidia/nemotron-3.5-super-vl:free",
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "google/gemma-4-31b-it:free",
        "liquid/lfm-3-1.7b:free",
    }
)

PACA_SPEND_FILE_DEFAULT: str = str(Path.home() / ".paca_spend.json")


PROVIDER_ALLOWLIST: dict[str, frozenset[str]] = {
    "groq": GROQ_MODELS,
    "openrouter": OPENROUTER_MODELS,
    "anthropic": frozenset({"claude-sonnet-5-5"}),
}

# USD per 1M (input, output) tokens for paid providers.
ANTHROPIC_PRICE_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-sonnet-5-5": (2.00, 10.00),
}

_ENV_KEY_RE = re.compile(r"^(OPENROUTER|GROQ|GEMINI|NVIDIA|ANTHROPIC)_API_KEY_(\d+)$")
_ENV_PREFIX_TO_PROVIDER: dict[str, str] = {
    "OPENROUTER": "openrouter",
    "GROQ": "groq",
    "GEMINI": "gemini",
    "NVIDIA": "nvidia",
    "ANTHROPIC": "anthropic",
}


class LLMError(RuntimeError):
    """Base error raised by the PACA LLM client."""


class ModelNotAllowedError(LLMError, ValueError):
    """Raised when a model is not on the pinned free-model allowlist."""


class MissingAPIKeyError(LLMError):
    """Raised when no API keys are configured for the requested provider."""


class DailyCapReachedError(LLMError):
    """Raised when all accounts for a provider/model hit their daily cap."""


class RateLimitExhaustedError(LLMError):
    """Raised when all available keys fail due to 429 / quota errors."""


class BudgetExceededError(LLMError):
    """Raised when a paid provider call would exceed the configured USD budget."""


class ProviderRateLimitError(LLMError):
    """Internal/transport error signaling a 429 or quota failure from a provider."""

    def __init__(self, message: str, *, is_daily_quota: bool = False) -> None:
        super().__init__(message)
        self.is_daily_quota = is_daily_quota


@dataclass(frozen=True)
class ProviderLimits:
    """Rate and daily quota limits for a provider."""

    rpm: int
    rpd: int
    tpm: int | None = None
    tpd: int | None = None
    scope: str = "account_model"  # "account_model" or "account"


DEFAULT_LIMITS: dict[str, ProviderLimits] = {
    "groq": ProviderLimits(
        rpm=30,
        rpd=1000,
        tpm=8000,
        tpd=200_000,
        scope="account_model",
    ),
    "openrouter": ProviderLimits(
        rpm=20,
        rpd=50,
        tpm=None,
        tpd=None,
        scope="account",
    ),
    "anthropic": ProviderLimits(
        rpm=1000,
        rpd=100_000,
        tpm=None,
        tpd=None,
        scope="account_model",
    ),
}


@dataclass(frozen=True)
class KeyEntry:
    """Discovered API key metadata (secret never included in repr or logs)."""

    provider: str
    env_name: str
    index: int
    account: str
    _api_key: str = field(repr=False)


@dataclass(frozen=True)
class TransportResult:
    """Normalized raw output from an OpenAI-compatible chat completion call."""

    text: str
    model_version: str
    tokens_in: int
    tokens_out: int
    finish_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class Transport(Protocol):
    """Protocol for executing a single raw chat-completion request."""

    def __call__(
        self,
        *,
        provider: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        seed: int | None,
    ) -> TransportResult: ...


@dataclass(frozen=True)
class LLMResponse:
    """Structured response returned by ``LLMClient.chat``."""

    call_id: str
    provider: str
    model: str
    model_version: str
    text: str
    tokens_in: int
    tokens_out: int
    cached: bool
    cache_key: str
    account: str | None
    key_id: str | None
    finish_reason: str | None
    latency_ms: float
    estimated_cost_usd: float = 0.0


def validate_model_and_provider(model: str, provider: str | None = None) -> str:
    """Validate ``model`` against the pinned free allowlist and return provider."""
    if not isinstance(model, str) or not model.strip():
        raise ModelNotAllowedError("Model id must be a non-empty string.")
    if model == "openrouter/free":
        raise ModelNotAllowedError(
            "Refusing 'openrouter/free': unpinned routing breaks provenance/attribution."
        )

    if provider is not None:
        norm_provider = provider.strip().lower()
        allowed = PROVIDER_ALLOWLIST.get(norm_provider)
        if allowed is None:
            raise ModelNotAllowedError(
                f"Provider {provider!r} has no allowlisted free models."
            )
        if model not in allowed:
            raise ModelNotAllowedError(
                f"Model {model!r} is not on the allowlist for provider {norm_provider!r}."
            )
        return norm_provider

    for prov, allowed in PROVIDER_ALLOWLIST.items():
        if model in allowed:
            return prov

    raise ModelNotAllowedError(
        f"Model {model!r} is not on the PACA free-model allowlist."
    )


def discover_keys(
    env: Mapping[str, str] | None = None,
    *,
    load_env: bool = True,
    dotenv_path: str | Path | None = None,
) -> list[KeyEntry]:
    """Discover numbered API keys and optional account labels from environment."""
    source_env: Mapping[str, str]
    if env is None:
        if load_env:
            load_dotenv(dotenv_path=dotenv_path, override=False)
        source_env = os.environ
    else:
        source_env = env

    discovered: list[KeyEntry] = []
    numbered: set[str] = set()
    for var_name, raw_val in source_env.items():
        match = _ENV_KEY_RE.match(var_name)
        if not match:
            continue
        secret = raw_val.strip()
        if not secret:
            continue
        prefix, idx_str = match.group(1), match.group(2)
        provider = _ENV_PREFIX_TO_PROVIDER[prefix]
        account_val = source_env.get(f"{var_name}_ACCOUNT", "").strip()
        account = account_val if account_val else f"{provider}:{var_name}"
        numbered.add(var_name)
        discovered.append(
            KeyEntry(
                provider=provider,
                env_name=var_name,
                index=int(idx_str),
                account=account,
                _api_key=secret,
            )
        )

    # A single unnumbered key (e.g. GROQ_API_KEY) also works, unless key 1 is set.
    for prefix, provider in _ENV_PREFIX_TO_PROVIDER.items():
        plain_name = f"{prefix}_API_KEY"
        plain = source_env.get(plain_name, "").strip()
        if plain and f"{plain_name}_1" not in numbered:
            account_val = source_env.get(f"{plain_name}_ACCOUNT", "").strip()
            discovered.append(
                KeyEntry(
                    provider=provider,
                    env_name=plain_name,
                    index=1,
                    account=account_val if account_val else f"{provider}:{plain_name}",
                    _api_key=plain,
                )
            )

    discovered.sort(key=lambda item: (item.provider, item.index))
    return discovered


def normalize_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Convert messages to canonical JSON-serializable dicts."""
    normalized: list[dict[str, Any]] = []
    for msg in messages:
        if "role" not in msg or "content" not in msg:
            raise ValueError("Each message must contain 'role' and 'content'.")
        item: dict[str, Any] = {"role": str(msg["role"]), "content": msg["content"]}
        for extra_k in sorted(msg.keys()):
            if extra_k not in ("role", "content") and msg[extra_k] is not None:
                item[extra_k] = msg[extra_k]
        normalized.append(item)
    return normalized


def normalize_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize generation parameters for deterministic hashing and API calls."""
    if not params:
        return {}
    return {str(k): v for k, v in sorted(params.items()) if v is not None}


def compute_cache_key(
    *,
    provider: str,
    model: str,
    messages: Sequence[Mapping[str, Any]],
    params: Mapping[str, Any] | None = None,
    seed: int | None = None,
) -> str:
    """Compute SHA-256 disk-cache key from (provider, model, messages, params, seed)."""
    payload = {
        "provider": provider,
        "model": model,
        "messages": normalize_messages(messages),
        "params": normalize_params(params),
        "seed": seed,
    }
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _estimate_request_tokens(
    messages: Sequence[Mapping[str, Any]],
    params: Mapping[str, Any],
) -> int:
    """Conservative prompt + max_tokens estimate for client-side TPM pacing."""
    prompt_chars = sum(len(json.dumps(m, ensure_ascii=True)) for m in messages)
    est_in = max(1, (prompt_chars + 3) // 4)
    max_tokens = params.get("max_tokens")
    est_out = int(max_tokens) if isinstance(max_tokens, int) and max_tokens > 0 else 256
    return est_in + est_out


def _estimate_input_tokens(messages: Sequence[Mapping[str, Any]]) -> int:
    """Conservative prompt-only token estimate (mirrors pacing heuristic)."""
    prompt_chars = sum(len(json.dumps(m, ensure_ascii=True)) for m in messages)
    return max(1, (prompt_chars + 3) // 4)


def estimate_cost_usd(
    provider: str, model: str, tokens_in: int, tokens_out: int
) -> float:
    """Return estimated USD cost of a call from real token usage (0 for free)."""
    if provider != "anthropic":
        return 0.0
    prices = ANTHROPIC_PRICE_USD_PER_MTOK.get(model)
    if prices is None:
        return 0.0
    in_price, out_price = prices
    return (tokens_in * in_price + tokens_out * out_price) / 1_000_000.0


def _worst_case_anthropic_cost(
    model: str, messages: Sequence[Mapping[str, Any]], params: Mapping[str, Any]
) -> float:
    """Upper-bound cost: estimated input tokens plus max_tokens output."""
    prices = ANTHROPIC_PRICE_USD_PER_MTOK.get(model)
    if prices is None:
        return 0.0
    max_tokens = params.get("max_tokens", 1024)
    est_out = int(max_tokens) if isinstance(max_tokens, int) and max_tokens > 0 else 1024
    in_price, out_price = prices
    est_in = _estimate_input_tokens(messages)
    return (est_in * in_price + est_out * out_price) / 1_000_000.0


def _is_daily_quota_message(msg: str) -> bool:
    lowered = msg.lower()
    return any(
        marker in lowered
        for marker in (
            "tokens per day",
            "requests per day",
            "daily",
            "tpd",
            "rpd",
            "insufficient_quota",
            "quota exceeded",
        )
    )


def _openai_transport(
    *,
    provider: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    params: dict[str, Any],
    seed: int | None,
) -> TransportResult:
    """Execute a live OpenAI-compatible chat completion against Groq or OpenRouter."""
    if provider == "groq":
        base_url = GROQ_BASE_URL
    elif provider == "openrouter":
        base_url = OPENROUTER_BASE_URL
    else:
        raise ModelNotAllowedError(f"Unsupported live provider {provider!r}.")

    client = OpenAI(api_key=api_key, base_url=base_url)
    kwargs: dict[str, Any] = dict(params)
    if seed is not None:
        kwargs["seed"] = seed

    try:
        completion = client.chat.completions.create(
            model=model,
            messages=messages,  # type: ignore[arg-type]
            **kwargs,
        )
    except RateLimitError as exc:
        msg = str(exc)
        raise ProviderRateLimitError(
            msg, is_daily_quota=_is_daily_quota_message(msg)
        ) from exc
    except APIStatusError as exc:
        msg = str(exc)
        if exc.status_code == 429 or _is_daily_quota_message(msg):
            raise ProviderRateLimitError(
                msg, is_daily_quota=_is_daily_quota_message(msg)
            ) from exc
        raise LLMError(f"Provider API error ({exc.status_code}): {msg}") from exc
    except APIError as exc:
        raise LLMError(f"Provider API error: {exc}") from exc

    choice = completion.choices[0]
    text = choice.message.content or ""
    usage = completion.usage
    tokens_in = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
    tokens_out = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
    model_version = getattr(completion, "model", None) or model
    finish_reason = getattr(choice, "finish_reason", None)
    raw = {
        "id": getattr(completion, "id", None),
        "model": model_version,
        "finish_reason": finish_reason,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }
    reasoning = getattr(choice.message, "reasoning", None)
    if reasoning is not None:
        raw["reasoning"] = reasoning

    return TransportResult(
        text=text,
        model_version=model_version,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        finish_reason=finish_reason,
        raw=raw,
    )


def _anthropic_transport(
    *,
    provider: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    params: dict[str, Any],
    seed: int | None,
) -> TransportResult:
    """Execute a live Anthropic Messages API call (sampling params not sent)."""
    if provider != "anthropic":
        raise ModelNotAllowedError(f"Unsupported Anthropic provider {provider!r}.")

    client = anthropic.Anthropic(api_key=api_key)

    system_parts = [
        str(m.get("content", "")) for m in messages if m.get("role") == "system"
    ]
    conversation = [
        {"role": str(m["role"]), "content": m["content"]}
        for m in messages
        if m.get("role") != "system"
    ]

    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": int(params.get("max_tokens", 1024)),
        "messages": conversation,
        "output_config": {"effort": params.get("effort", "low")},
    }
    if system_parts:
        kwargs["system"] = "\n\n".join(system_parts)

    try:
        response = client.messages.create(**kwargs)
    except anthropic.RateLimitError as exc:
        raise ProviderRateLimitError(str(exc), is_daily_quota=False) from exc
    except anthropic.APIStatusError as exc:
        raise LLMError(f"Anthropic API error ({exc.status_code}): {exc}") from exc

    finish_reason = getattr(response, "stop_reason", None)
    model_version = getattr(response, "model", None) or model
    usage = getattr(response, "usage", None)
    tokens_in = int(getattr(usage, "input_tokens", 0) or 0) if usage else 0
    tokens_out = int(getattr(usage, "output_tokens", 0) or 0) if usage else 0

    text = "".join(
        getattr(block, "text", "") or ""
        for block in (getattr(response, "content", None) or [])
        if getattr(block, "type", None) == "text"
    )
    raw: dict[str, Any] = {
        "id": getattr(response, "id", None),
        "model": model_version,
        "finish_reason": finish_reason,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }
    if finish_reason == "refusal":
        text = ""
        stop_details = getattr(response, "stop_details", None)
        category = getattr(stop_details, "category", None) if stop_details else None
        if category:
            raw["refusal_category"] = category

    return TransportResult(
        text=text,
        model_version=model_version,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        finish_reason=finish_reason,
        raw=raw,
    )


def _default_transport(
    *,
    provider: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    params: dict[str, Any],
    seed: int | None,
) -> TransportResult:
    """Route a live call to the provider-specific transport."""
    if provider == "anthropic":
        return _anthropic_transport(
            provider=provider,
            api_key=api_key,
            model=model,
            messages=messages,
            params=params,
            seed=seed,
        )
    return _openai_transport(
        provider=provider,
        api_key=api_key,
        model=model,
        messages=messages,
        params=params,
        seed=seed,
    )


class LLMClient:
    """Single provenance-logged, cached, rate-paced, allowlisted LLM client."""

    def __init__(
        self,
        *,
        cache_dir: str | Path = ".cache/paca_llm",
        log_path: str | Path | None = None,
        usage_path: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        load_env: bool = True,
        dotenv_path: str | Path | None = None,
        limits: Mapping[str, ProviderLimits] | None = None,
        transport: Transport | None = None,
        time_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        cooldown_seconds: float = 60.0,
        spend_file: str | Path | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.responses_dir = self.cache_dir / "responses"
        self.usage_path = Path(usage_path) if usage_path else self.cache_dir / "usage.json"
        self.log_path = Path(log_path) if log_path else None
        self.limits: dict[str, ProviderLimits] = dict(DEFAULT_LIMITS)
        if limits:
            self.limits.update(limits)
        self._transport: Transport = transport or _default_transport
        self._time_fn: Callable[[], float] = time_fn or time.time
        self._sleep_fn: Callable[[float], None] = sleep_fn or time.sleep
        self._cooldown_seconds = cooldown_seconds
        self._keys: list[KeyEntry] = discover_keys(
            env=env, load_env=load_env, dotenv_path=dotenv_path
        )
        # Determine spend file: env mapping override > os.environ > default
        if env is not None and "PACA_SPEND_FILE" in env:
            self._spend_file: Path = Path(env["PACA_SPEND_FILE"])
        else:
            raw = os.environ.get("PACA_SPEND_FILE", PACA_SPEND_FILE_DEFAULT)
            self._spend_file: Path = Path(raw)
        budget_source: Mapping[str, str] = env if env is not None else os.environ
        raw_budget = budget_source.get("PACA_ANTHROPIC_BUDGET_USD", "").strip()
        self._anthropic_budget_usd = float(raw_budget) if raw_budget else 5.0
        self._lock = threading.Lock()
        self._rpm_windows: dict[str, list[tuple[float, int]]] = {}
        self._key_cooldown_until: dict[str, float] = {}
        self._account_daily_exhausted_day: dict[str, str] = {}
        self._rr_cursor: dict[str, int] = {}

    def keys_for(self, provider: str) -> list[KeyEntry]:
        """Return discovered key entries (without secrets in repr) for ``provider``."""
        return [k for k in self._keys if k.provider == provider]

    def _today_utc(self) -> str:
        now = self._time_fn()
        return datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")

    def _load_usage(self) -> dict[str, Any]:
        if not self.usage_path.exists():
            return {"days": {}}
        try:
            data = json.loads(self.usage_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LLMError(
                f"Corrupted usage state file at {self.usage_path}: {exc}"
            ) from exc
        if not isinstance(data, dict) or "days" not in data:
            return {"days": {}}
        return data

    def _save_usage(self, data: dict[str, Any]) -> None:
        self.usage_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.usage_path.with_suffix(f".tmp.{os.getpid()}.{uuid.uuid4().hex}")
        tmp_path.write_text(
            json.dumps(data, indent=2, sort_keys=True), encoding="utf-8"
        )
        os.replace(tmp_path, self.usage_path)

    def _update_spend_usd(self, amount: float) -> None:
        """Add ``amount`` to the global spend file under fcntl.flock(LOCK_EX)."""
        self._spend_file.parent.mkdir(parents=True, exist_ok=True)
        # create file with 0.0 if it doesn't exist yet
        if not self._spend_file.exists():
            self._spend_file.write_text("0.0", encoding="utf-8")
        with open(self._spend_file, "r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                content = f.read().strip()
                current = float(content) if content else 0.0
                current += amount
                f.seek(0)
                f.truncate()
                f.write(f"{current}")
                f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _read_spend_usd(self) -> float:
        """Read the total Anthropic spend from the global file under fcntl.flock(LOCK_EX)."""
        if not self._spend_file.exists():
            return 0.0
        with open(self._spend_file, "r") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                content = f.read().strip()
                return float(content) if content else 0.0
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def get_daily_usage(self, day: str | None = None) -> dict[str, Any]:
        """Return tracked daily requests/tokens per account, account+model, and key+model."""
        target_day = day or self._today_utc()
        with self._lock:
            usage = self._load_usage()
            return dict(
                usage["days"].get(
                    target_day,
                    {"by_account": {}, "by_account_model": {}, "by_key_model": {}},
                )
            )

    def _limit_bucket_key(
        self, provider: str, account: str, model: str, limits: ProviderLimits
    ) -> str:
        if limits.scope == "account":
            return f"{provider}:{account}"
        return f"{provider}:{account}:{model}"

    def _check_daily_cap(
        self,
        usage_day: dict[str, Any],
        provider: str,
        account: str,
        model: str,
        limits: ProviderLimits,
        day: str,
    ) -> str | None:
        bucket_key = self._limit_bucket_key(provider, account, model, limits)
        if self._account_daily_exhausted_day.get(bucket_key) == day:
            return f"account {account!r} marked daily-exhausted by provider"

        table_name = (
            "by_account" if limits.scope == "account" else "by_account_model"
        )
        entry = usage_day.get(table_name, {}).get(bucket_key, {})
        reqs = int(entry.get("requests", 0))
        toks = int(entry.get("tokens_total", 0))
        if reqs >= limits.rpd:
            return (
                f"account {account!r} reached daily request cap "
                f"({reqs}/{limits.rpd} reqs)"
            )
        if limits.tpd is not None and toks >= limits.tpd:
            return (
                f"account {account!r} reached daily token cap "
                f"({toks}/{limits.tpd} tokens)"
            )
        return None

    def _prune_window(self, bucket_key: str, now: float) -> list[tuple[float, int]]:
        cutoff = now - 60.0
        entries = self._rpm_windows.get(bucket_key, [])
        pruned = [item for item in entries if item[0] > cutoff]
        self._rpm_windows[bucket_key] = pruned
        return pruned

    def _compute_wait_seconds(
        self,
        bucket_key: str,
        limits: ProviderLimits,
        est_tokens: int,
        now: float,
    ) -> float:
        window = self._prune_window(bucket_key, now)
        wait = 0.0
        if limits.rpm > 0 and len(window) >= limits.rpm:
            oldest_ts = window[0][0]
            wait = max(wait, oldest_ts + 60.0 - now)

        if limits.tpm is not None and limits.tpm > 0:
            total_tok = sum(tok for _, tok in window)
            if total_tok + est_tokens > limits.tpm and window:
                excess = total_tok + est_tokens - limits.tpm
                freed = 0
                for ts, tok in window:
                    freed += tok
                    if freed >= excess:
                        wait = max(wait, ts + 60.0 - now)
                        break
                else:
                    wait = max(wait, window[-1][0] + 60.0 - now)
        return max(0.0, wait)

    def _record_usage(
        self,
        *,
        key: KeyEntry,
        model: str,
        tokens_in: int,
        tokens_out: int,
        day: str,
        cost_usd: float = 0.0,
    ) -> None:
        total = tokens_in + tokens_out
        usage = self._load_usage()
        days = usage.setdefault("days", {})
        day_rec = days.setdefault(
            day, {"by_account": {}, "by_account_model": {}, "by_key_model": {}}
        )

        def _bump(section: str, k: str) -> None:
            rec = day_rec.setdefault(section, {}).setdefault(
                k, {"requests": 0, "tokens_in": 0, "tokens_out": 0, "tokens_total": 0}
            )
            rec["requests"] += 1
            rec["tokens_in"] += tokens_in
            rec["tokens_out"] += tokens_out
            rec["tokens_total"] += total

        _bump("by_account", f"{key.provider}:{key.account}")
        _bump("by_account_model", f"{key.provider}:{key.account}:{model}")
        _bump("by_key_model", f"{key.env_name}:{model}")
        if cost_usd:
            self._update_spend_usd(cost_usd)
        self._save_usage(usage)

    def _check_anthropic_budget(
        self,
        model: str,
        messages: Sequence[Mapping[str, Any]],
        params: Mapping[str, Any],
    ) -> None:
        """Refuse an uncached paid call whose worst-case cost exceeds the budget."""
        if model not in ANTHROPIC_PRICE_USD_PER_MTOK:
            return
        with self._lock:
            spent = self._read_spend_usd()
        worst = _worst_case_anthropic_cost(model, messages, params)
        if spent + worst > self._anthropic_budget_usd:
            raise BudgetExceededError(
                f"Anthropic budget exceeded: spent ${spent:.4f} + worst-case "
                f"${worst:.4f} > budget ${self._anthropic_budget_usd:.2f}."
            )

    def _read_cache(self, cache_key: str) -> dict[str, Any] | None:
        cache_path = self.responses_dir / f"{cache_key}.json"
        if not cache_path.exists():
            return None
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LLMError(f"Corrupted cache file {cache_path}: {exc}") from exc
        if not isinstance(data, dict) or "text" not in data:
            raise LLMError(f"Invalid cache payload in {cache_path}")
        return data

    def _write_cache(self, cache_key: str, payload: dict[str, Any]) -> None:
        self.responses_dir.mkdir(parents=True, exist_ok=True)
        cache_path = self.responses_dir / f"{cache_key}.json"
        tmp_path = self.responses_dir / f"{cache_key}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
        tmp_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp_path, cache_path)

    def _append_log(
        self,
        *,
        target_log: Path | None,
        record: dict[str, Any],
    ) -> None:
        if target_log is None:
            return
        target_log.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with target_log.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()

    def _select_candidate_order(
        self,
        *,
        provider: str,
        model: str,
        limits: ProviderLimits,
        est_tokens: int,
        exclude_keys: set[str],
        failed_accounts: set[str],
    ) -> tuple[KeyEntry, float]:
        provider_keys = [
            k for k in self.keys_for(provider) if k.env_name not in exclude_keys
        ]
        if not provider_keys:
            raise RateLimitExhaustedError(
                f"No remaining keys to try for {provider!r} ({model})."
            )

        day = self._today_utc()
        now = self._time_fn()
        usage_day = self._load_usage()["days"].get(day, {})

        cap_reasons: list[str] = []
        eligible: list[tuple[int, float, int, KeyEntry]] = []
        start_idx = self._rr_cursor.get(provider, 0) % len(provider_keys)
        ordered = provider_keys[start_idx:] + provider_keys[:start_idx]

        for offset, key in enumerate(ordered):
            cap_reason = self._check_daily_cap(
                usage_day, provider, key.account, model, limits, day
            )
            if cap_reason is not None:
                cap_reasons.append(cap_reason)
                continue

            cooldown_until = self._key_cooldown_until.get(key.env_name, 0.0)
            cooldown_wait = max(0.0, cooldown_until - now)
            bucket_key = self._limit_bucket_key(provider, key.account, model, limits)
            pace_wait = self._compute_wait_seconds(bucket_key, limits, est_tokens, now)
            total_wait = max(cooldown_wait, pace_wait)
            same_failed_account = 1 if key.account in failed_accounts else 0
            eligible.append((same_failed_account, total_wait, offset, key))

        if not eligible:
            unique_reasons = "; ".join(dict.fromkeys(cap_reasons))
            raise DailyCapReachedError(
                f"Daily cap reached for {provider}/{model} on {day}: {unique_reasons}"
            )

        eligible.sort(key=lambda item: (item[0], item[1], item[2]))
        _, wait_s, _, chosen = eligible[0]
        self._rr_cursor[provider] = (
            provider_keys.index(chosen) + 1
        ) % len(provider_keys)
        return chosen, wait_s

    def chat(
        self,
        *,
        model: str,
        messages: Sequence[Mapping[str, Any]],
        provider: str | None = None,
        seed: int | None = None,
        log_path: str | Path | None = None,
        use_cache: bool = True,
        **params: Any,
    ) -> LLMResponse:
        """Send a chat completion through allowlist, cache, pacing, and rotation."""
        resolved_provider = validate_model_and_provider(model, provider)
        norm_messages = normalize_messages(messages)
        norm_params = normalize_params(params)
        cache_key = compute_cache_key(
            provider=resolved_provider,
            model=model,
            messages=norm_messages,
            params=norm_params,
            seed=seed,
        )
        call_id = f"llm:{uuid.uuid4().hex[:12]}"
        target_log = Path(log_path) if log_path is not None else self.log_path
        t_start = self._time_fn()

        if use_cache:
            with self._lock:
                cached_data = self._read_cache(cache_key)
            if cached_data is not None:
                latency_ms = max(0.0, (self._time_fn() - t_start) * 1000.0)
                response = LLMResponse(
                    call_id=call_id,
                    provider=resolved_provider,
                    model=model,
                    model_version=str(cached_data.get("model_version", model)),
                    text=str(cached_data["text"]),
                    tokens_in=int(cached_data.get("tokens_in", 0)),
                    tokens_out=int(cached_data.get("tokens_out", 0)),
                    cached=True,
                    cache_key=cache_key,
                    account=cached_data.get("account"),
                    key_id=cached_data.get("key_id"),
                    finish_reason=cached_data.get("finish_reason"),
                    latency_ms=latency_ms,
                    estimated_cost_usd=0.0,
                )
                self._append_log(
                    target_log=target_log,
                    record={
                        "ts": datetime.fromtimestamp(
                            self._time_fn(), tz=timezone.utc
                        ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "call_id": call_id,
                        "provider": resolved_provider,
                        "model": model,
                        "model_version": response.model_version,
                        "messages": norm_messages,
                        "params": norm_params,
                        "seed": seed,
                        "cache_key": cache_key,
                        "cached": True,
                        "account": response.account,
                        "key_id": response.key_id,
                        "response_text": response.text,
                        "finish_reason": response.finish_reason,
                        "tokens_in": response.tokens_in,
                        "tokens_out": response.tokens_out,
                        "estimated_cost_usd": 0.0,
                        "latency_ms": round(latency_ms, 3),
                    },
                )
                return response

        if not self.keys_for(resolved_provider):
            prefix = resolved_provider.upper()
            raise MissingAPIKeyError(
                f"No API keys configured for provider {resolved_provider!r}. "
                f"Set {prefix}_API_KEY in .env or the environment "
                f"(or numbered {prefix}_API_KEY_1..n for more throughput)."
            )

        limits = self.limits[resolved_provider]
        if resolved_provider == "anthropic":
            self._check_anthropic_budget(model, norm_messages, norm_params)
        est_tokens = _estimate_request_tokens(norm_messages, norm_params)
        exclude_keys: set[str] = set()
        failed_accounts: set[str] = set()
        rate_limit_errors: list[str] = []

        while True:
            with self._lock:
                try:
                    chosen_key, wait_s = self._select_candidate_order(
                        provider=resolved_provider,
                        model=model,
                        limits=limits,
                        est_tokens=est_tokens,
                        exclude_keys=exclude_keys,
                        failed_accounts=failed_accounts,
                    )
                except RateLimitExhaustedError as exc:
                    if rate_limit_errors:
                        raise RateLimitExhaustedError(
                            f"All keys for {resolved_provider}/{model} failed with rate/quota errors: "
                            + "; ".join(rate_limit_errors)
                        ) from exc
                    raise

            if wait_s > 0.0:
                self._sleep_fn(wait_s)

            with self._lock:
                now = self._time_fn()
                bucket_key = self._limit_bucket_key(
                    resolved_provider, chosen_key.account, model, limits
                )
                window = self._prune_window(bucket_key, now)
                window.append((now, est_tokens))

            try:
                result = self._transport(
                    provider=resolved_provider,
                    api_key=chosen_key._api_key,
                    model=model,
                    messages=norm_messages,
                    params=norm_params,
                    seed=seed,
                )
            except ProviderRateLimitError as exc:
                with self._lock:
                    now_err = self._time_fn()
                    self._key_cooldown_until[chosen_key.env_name] = (
                        now_err + self._cooldown_seconds
                    )
                    if exc.is_daily_quota:
                        bucket_key = self._limit_bucket_key(
                            resolved_provider, chosen_key.account, model, limits
                        )
                        self._account_daily_exhausted_day[bucket_key] = (
                            self._today_utc()
                        )
                exclude_keys.add(chosen_key.env_name)
                failed_accounts.add(chosen_key.account)
                rate_limit_errors.append(
                    f"{chosen_key.env_name} (account={chosen_key.account})"
                )
                continue

            latency_ms = max(0.0, (self._time_fn() - t_start) * 1000.0)
            cost_usd = estimate_cost_usd(
                resolved_provider, model, result.tokens_in, result.tokens_out
            )
            with self._lock:
                day = self._today_utc()
                self._record_usage(
                    key=chosen_key,
                    model=model,
                    tokens_in=result.tokens_in,
                    tokens_out=result.tokens_out,
                    day=day,
                    cost_usd=cost_usd,
                )
                bucket_key = self._limit_bucket_key(
                    resolved_provider, chosen_key.account, model, limits
                )
                if self._rpm_windows.get(bucket_key):
                    actual_total = result.tokens_in + result.tokens_out
                    if actual_total > 0:
                        last_ts, _ = self._rpm_windows[bucket_key][-1]
                        self._rpm_windows[bucket_key][-1] = (last_ts, actual_total)

                if use_cache:
                    self._write_cache(
                        cache_key,
                        {
                            "provider": resolved_provider,
                            "model": model,
                            "model_version": result.model_version,
                            "text": result.text,
                            "tokens_in": result.tokens_in,
                            "tokens_out": result.tokens_out,
                            "finish_reason": result.finish_reason,
                            "account": chosen_key.account,
                            "key_id": chosen_key.env_name,
                            "raw": result.raw,
                        },
                    )

                self._append_log(
                    target_log=target_log,
                    record={
                        "ts": datetime.fromtimestamp(
                            self._time_fn(), tz=timezone.utc
                        ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "call_id": call_id,
                        "provider": resolved_provider,
                        "model": model,
                        "model_version": result.model_version,
                        "messages": norm_messages,
                        "params": norm_params,
                        "seed": seed,
                        "cache_key": cache_key,
                        "cached": False,
                        "account": chosen_key.account,
                        "key_id": chosen_key.env_name,
                        "response_text": result.text,
                        "finish_reason": result.finish_reason,
                        "tokens_in": result.tokens_in,
                        "tokens_out": result.tokens_out,
                        "estimated_cost_usd": cost_usd,
                        "latency_ms": round(latency_ms, 3),
                    },
                )

            return LLMResponse(
                call_id=call_id,
                provider=resolved_provider,
                model=model,
                model_version=result.model_version,
                text=result.text,
                tokens_in=result.tokens_in,
                tokens_out=result.tokens_out,
                cached=False,
                cache_key=cache_key,
                account=chosen_key.account,
                key_id=chosen_key.env_name,
                finish_reason=result.finish_reason,
                latency_ms=latency_ms,
                estimated_cost_usd=cost_usd,
            )


__all__ = [
    "ANTHROPIC_PRICE_USD_PER_MTOK",
    "BudgetExceededError",
    "DEFAULT_LIMITS",
    "DailyCapReachedError",
    "GROQ_BASE_URL",
    "GROQ_MODELS",
    "KeyEntry",
    "LLMClient",
    "LLMError",
    "LLMResponse",
    "MissingAPIKeyError",
    "ModelNotAllowedError",
    "OPENROUTER_BASE_URL",
    "OPENROUTER_MODELS",
    "PROVIDER_ALLOWLIST",
    "ProviderLimits",
    "ProviderRateLimitError",
    "RateLimitExhaustedError",
    "Transport",
    "TransportResult",
    "compute_cache_key",
    "discover_keys",
    "estimate_cost_usd",
    "validate_model_and_provider",
]
