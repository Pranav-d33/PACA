"""Tests for paca.llm (StubModel unit tests + one real Groq call)."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import paca.llm as llm_module
from paca.llm import (
    BudgetExceededError,
    DailyCapReachedError,
    LLMClient,
    MissingAPIKeyError,
    ModelNotAllowedError,
    ProviderLimits,
    ProviderRateLimitError,
    RateLimitExhaustedError,
    TransportResult,
    _anthropic_transport,
    compute_cache_key,
    discover_keys,
)


@dataclass
class StubModel:
    """Deterministic in-test model stub implementing the paca.llm.Transport protocol."""

    responses: list[str] = field(default_factory=lambda: ["stub-ok"])
    fail_with_429_keys: set[str] = field(default_factory=set)
    fail_daily_quota_keys: set[str] = field(default_factory=set)
    tokens_in: int = 12
    tokens_out: int = 4
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __call__(
        self,
        *,
        provider: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        seed: int | None,
    ) -> TransportResult:
        self.calls.append(
            {
                "provider": provider,
                "api_key": api_key,
                "model": model,
                "messages": messages,
                "params": params,
                "seed": seed,
            }
        )
        if api_key in self.fail_daily_quota_keys:
            raise ProviderRateLimitError(
                "429 tokens per day quota exceeded", is_daily_quota=True
            )
        if api_key in self.fail_with_429_keys:
            raise ProviderRateLimitError("429 rate limit exceeded", is_daily_quota=False)

        idx = min(len(self.calls) - 1, len(self.responses) - 1)
        text = self.responses[idx]
        return TransportResult(
            text=text,
            model_version=f"{model}@stub-v1",
            tokens_in=self.tokens_in,
            tokens_out=self.tokens_out,
            finish_reason="stop",
            raw={"stub": True},
        )


def _test_env() -> dict[str, str]:
    return {
        "GROQ_API_KEY_1": "secret-groq-key-1",
        "GROQ_API_KEY_1_ACCOUNT": "org_alpha",
        "GROQ_API_KEY_2": "secret-groq-key-2",
        "GROQ_API_KEY_2_ACCOUNT": "org_beta",
        "OPENROUTER_API_KEY_1": "secret-or-key-1",
        "OPENROUTER_API_KEY_1_ACCOUNT": "acct_or_1",
        "GEMINI_API_KEY_1": "secret-gem-key-1",
        "NVIDIA_API_KEY_1": "secret-nv-key-1",
    }


def test_discover_keys_arbitrary_n_and_account_labels() -> None:
    env = {
        "GROQ_API_KEY_1": "g1",
        "GROQ_API_KEY_1_ACCOUNT": "org_a",
        "GROQ_API_KEY_2": "g2",
        "GROQ_API_KEY_10": "g10",
        "GROQ_API_KEY_10_ACCOUNT": "org_b",
        "OPENROUTER_API_KEY_1": "or1",
        "GEMINI_API_KEY_3": "gem3",
        "NVIDIA_API_KEY_2": "nv2",
        "GROQ_API_KEY_4": "   ",  # blank ignored
    }
    keys = discover_keys(env=env, load_env=False)
    by_name = {k.env_name: k for k in keys}
    assert set(by_name.keys()) == {
        "GROQ_API_KEY_1",
        "GROQ_API_KEY_2",
        "GROQ_API_KEY_10",
        "OPENROUTER_API_KEY_1",
        "GEMINI_API_KEY_3",
        "NVIDIA_API_KEY_2",
    }
    assert by_name["GROQ_API_KEY_1"].account == "org_a"
    assert by_name["GROQ_API_KEY_2"].account == "groq:GROQ_API_KEY_2"
    assert by_name["GROQ_API_KEY_10"].account == "org_b"
    assert [k.index for k in keys if k.provider == "groq"] == [1, 2, 10]
    # Secret must never appear in repr
    assert "g1" not in repr(by_name["GROQ_API_KEY_1"])


@pytest.mark.parametrize(
    "bad_model,provider",
    [
        ("openrouter/free", None),
        ("openrouter/free", "openrouter"),
        ("gpt-4o", None),
        ("meta-llama/llama-3-8b-instruct", "groq"),
        ("google/gemma-4-31b-it:free", "groq"),
        ("openai/gpt-oss-20b", "openrouter"),
        ("", None),
    ],
)
def test_non_allowlisted_model_refused(
    tmp_path: Path, bad_model: str, provider: str | None
) -> None:
    stub = StubModel()
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env=_test_env(),
        load_env=False,
        transport=stub,
    )
    with pytest.raises(ModelNotAllowedError):
        client.chat(
            model=bad_model,
            provider=provider,
            messages=[{"role": "user", "content": "hi"}],
        )
    assert stub.calls == []


def test_cache_hit_makes_no_second_network_call(tmp_path: Path) -> None:
    stub = StubModel(responses=["cached-answer"])
    log_path = tmp_path / "runs" / "r1" / "llm.jsonl"
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        log_path=log_path,
        env=_test_env(),
        load_env=False,
        transport=stub,
    )

    messages = [{"role": "user", "content": "Say hello."}]
    r1 = client.chat(
        model="openai/gpt-oss-20b",
        messages=messages,
        temperature=0.0,
        max_tokens=16,
        seed=42,
    )
    assert r1.cached is False
    assert r1.text == "cached-answer"
    assert len(stub.calls) == 1

    # Second identical call (including new client reading from disk cache)
    client2 = LLMClient(
        cache_dir=tmp_path / "cache",
        log_path=log_path,
        env={},  # Zero network / no keys needed on cache hit
        load_env=False,
        transport=stub,
    )
    r2 = client2.chat(
        model="openai/gpt-oss-20b",
        messages=messages,
        temperature=0.0,
        max_tokens=16,
        seed=42,
    )
    assert r2.cached is True
    assert r2.text == "cached-answer"
    assert r2.cache_key == r1.cache_key
    assert len(stub.calls) == 1  # No second network call!

    # Different seed produces a distinct cache key and invokes transport
    r3 = client.chat(
        model="openai/gpt-oss-20b",
        messages=messages,
        temperature=0.0,
        max_tokens=16,
        seed=43,
    )
    assert r3.cached is False
    assert r3.cache_key != r1.cache_key
    assert len(stub.calls) == 2

    # Check llm.jsonl provenance and ensure secrets are never logged
    lines = log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3
    records = [json.loads(line) for line in lines]
    assert [rec["cached"] for rec in records] == [False, True, False]
    raw_log_text = log_path.read_text(encoding="utf-8")
    assert "secret-groq-key" not in raw_log_text


def test_compute_cache_key_deterministic_over_param_order() -> None:
    k1 = compute_cache_key(
        provider="groq",
        model="openai/gpt-oss-20b",
        messages=[{"role": "user", "content": "hi"}],
        params={"temperature": 0.2, "max_tokens": 10},
        seed=7,
    )
    k2 = compute_cache_key(
        provider="groq",
        model="openai/gpt-oss-20b",
        messages=[{"content": "hi", "role": "user"}],
        params={"max_tokens": 10, "temperature": 0.2, "top_p": None},
        seed=7,
    )
    assert k1 == k2


def test_daily_cap_stop_by_requests_and_tokens(tmp_path: Path) -> None:
    # Two keys sharing the SAME account label must share one daily cap.
    shared_org_env = {
        "GROQ_API_KEY_1": "secret-1",
        "GROQ_API_KEY_1_ACCOUNT": "shared_org",
        "GROQ_API_KEY_2": "secret-2",
        "GROQ_API_KEY_2_ACCOUNT": "shared_org",
    }
    stub = StubModel(responses=["a", "b", "c"], tokens_in=30, tokens_out=25)
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env=shared_org_env,
        load_env=False,
        limits={
            "groq": ProviderLimits(
                rpm=30, rpd=10, tpm=8000, tpd=100, scope="account_model"
            )
        },
        transport=stub,
    )

    # Call 1: 55 tokens (< 100)
    client.chat(
        model="openai/gpt-oss-20b",
        messages=[{"role": "user", "content": "p1"}],
        max_tokens=16,
    )
    # Call 2: +55 tokens -> 110 >= 100 cap
    client.chat(
        model="openai/gpt-oss-20b",
        messages=[{"role": "user", "content": "p2"}],
        max_tokens=16,
    )
    # Call 3: must stop cleanly even though key_2 exists (same org)
    with pytest.raises(DailyCapReachedError, match="Daily cap reached"):
        client.chat(
            model="openai/gpt-oss-20b",
            messages=[{"role": "user", "content": "p3"}],
            max_tokens=16,
        )
    assert len(stub.calls) == 2

    # OpenRouter tracks per account across models (rpd cap)
    or_env = {
        "OPENROUTER_API_KEY_1": "or-secret-1",
        "OPENROUTER_API_KEY_1_ACCOUNT": "acct_one",
    }
    or_stub = StubModel(responses=["x", "y"])
    or_client = LLMClient(
        cache_dir=tmp_path / "cache_or",
        env=or_env,
        load_env=False,
        limits={"openrouter": ProviderLimits(rpm=20, rpd=1, scope="account")},
        transport=or_stub,
    )
    or_client.chat(
        model="google/gemma-4-31b-it:free",
        messages=[{"role": "user", "content": "q1"}],
    )
    with pytest.raises(DailyCapReachedError, match="daily request cap"):
        or_client.chat(
            model="liquid/lfm-3-1.7b:free",
            messages=[{"role": "user", "content": "q2"}],
        )


def test_key_rotation_on_simulated_429(tmp_path: Path) -> None:
    env = {
        "GROQ_API_KEY_1": "bad-429-key",
        "GROQ_API_KEY_1_ACCOUNT": "org_1",
        "GROQ_API_KEY_2": "healthy-key",
        "GROQ_API_KEY_2_ACCOUNT": "org_2",
    }
    stub = StubModel(
        responses=["ignored-429", "rotated-success"],
        fail_with_429_keys={"bad-429-key"},
    )
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env=env,
        load_env=False,
        transport=stub,
    )

    resp = client.chat(
        model="openai/gpt-oss-20b",
        messages=[{"role": "user", "content": "hello"}],
        max_tokens=16,
    )
    assert resp.text == "rotated-success"
    assert resp.key_id == "GROQ_API_KEY_2"
    assert resp.account == "org_2"
    assert [c["api_key"] for c in stub.calls] == ["bad-429-key", "healthy-key"]

    # If all keys fail with 429, raise RateLimitExhaustedError cleanly without leaking keys
    stub_all_429 = StubModel(fail_with_429_keys={"bad-429-key", "healthy-key"})
    client_all_429 = LLMClient(
        cache_dir=tmp_path / "cache_429",
        env=env,
        load_env=False,
        transport=stub_all_429,
    )
    with pytest.raises(RateLimitExhaustedError) as exc_info:
        client_all_429.chat(
            model="openai/gpt-oss-20b",
            messages=[{"role": "user", "content": "fail"}],
            max_tokens=16,
        )
    assert "bad-429-key" not in str(exc_info.value)
    assert "healthy-key" not in str(exc_info.value)


def test_rate_pacing_sleeps_when_rpm_reached(tmp_path: Path) -> None:
    clock = [1000.0]
    sleeps: list[float] = []

    def fake_time() -> float:
        return clock[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    stub = StubModel(responses=["r1", "r2"])
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env={"GROQ_API_KEY_1": "k1", "GROQ_API_KEY_1_ACCOUNT": "org1"},
        load_env=False,
        limits={"groq": ProviderLimits(rpm=1, rpd=100, tpm=8000, tpd=200_000)},
        transport=stub,
        time_fn=fake_time,
        sleep_fn=fake_sleep,
    )
    client.chat(
        model="openai/gpt-oss-20b",
        messages=[{"role": "user", "content": "one"}],
        max_tokens=8,
    )
    clock[0] = 1010.0  # only 10s elapsed; 1 rpm limit should wait ~50s
    client.chat(
        model="openai/gpt-oss-20b",
        messages=[{"role": "user", "content": "two"}],
        max_tokens=8,
    )
    assert sleeps == [pytest.approx(50.0)]


def test_missing_api_key_raises_clear_error(tmp_path: Path) -> None:
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env={},
        load_env=False,
        transport=StubModel(),
    )
    with pytest.raises(MissingAPIKeyError, match="GROQ_API_KEY_1"):
        client.chat(
            model="openai/gpt-oss-20b",
            messages=[{"role": "user", "content": "hi"}],
        )


def test_daily_quota_429_blocks_same_account_and_persists_usage(tmp_path: Path) -> None:
    env = {
        "GROQ_API_KEY_1": "quota-key-1",
        "GROQ_API_KEY_1_ACCOUNT": "same_org",
        "GROQ_API_KEY_2": "quota-key-2",
        "GROQ_API_KEY_2_ACCOUNT": "same_org",
        "GROQ_API_KEY_3": "other-org-key",
        "GROQ_API_KEY_3_ACCOUNT": "other_org",
    }
    stub = StubModel(
        responses=["ok-from-other-org", "second-call"],
        fail_daily_quota_keys={"quota-key-1", "quota-key-2"},
    )
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env=env,
        load_env=False,
        transport=stub,
    )
    resp = client.chat(
        model="openai/gpt-oss-20b",
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=16,
    )
    assert resp.key_id == "GROQ_API_KEY_3"
    assert resp.account == "other_org"

    # Usage persists on disk across client instantiation
    client2 = LLMClient(
        cache_dir=tmp_path / "cache",
        env=env,
        load_env=False,
        transport=stub,
    )
    usage = client2.get_daily_usage()
    assert usage["by_account"]["groq:other_org"]["requests"] == 1
    assert usage["by_key_model"]["GROQ_API_KEY_3:openai/gpt-oss-20b"]["requests"] == 1


def _fake_anthropic(monkeypatch: pytest.MonkeyPatch, response: Any) -> dict[str, Any]:
    """Install a fake Anthropic SDK client and capture the create() kwargs."""
    captured: dict[str, Any] = {}

    class _Messages:
        def create(self, **kwargs: Any) -> Any:
            captured.update(kwargs)
            return response

    class _Client:
        def __init__(self, *, api_key: str) -> None:
            self.api_key = api_key
            self.messages = _Messages()

    monkeypatch.setattr(llm_module.anthropic, "Anthropic", _Client)
    return captured


def _anthropic_response(
    *,
    stop_reason: str = "end_turn",
    stop_details: Any = None,
    input_tokens: int = 1000,
    output_tokens: int = 2000,
) -> Any:
    content = [
        SimpleNamespace(type="text", text="Hello "),
        SimpleNamespace(type="thinking", text="hidden-reasoning"),
        SimpleNamespace(type="text", text="world"),
    ]
    return SimpleNamespace(
        id="msg_test",
        model="claude-sonnet-5-5-20260101",
        stop_reason=stop_reason,
        stop_details=stop_details,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
        content=content,
    )


def test_anthropic_transport_moves_system_and_omits_sampling_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _fake_anthropic(monkeypatch, _anthropic_response())
    result = _anthropic_transport(
        provider="anthropic",
        api_key="sk-ant-test",
        model="claude-sonnet-5-5",
        messages=[
            {"role": "system", "content": "You are A."},
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": "Go"},
        ],
        params={"max_tokens": 32, "temperature": 0.7, "top_p": 0.9},
        seed=7,
    )

    assert captured["system"] == "You are A.\n\nBe brief."
    assert captured["messages"] == [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello"},
        {"role": "user", "content": "Go"},
    ]
    assert captured["max_tokens"] == 32
    assert captured["output_config"] == {"effort": "low"}
    for banned in ("temperature", "top_p", "seed", "thinking", "fallbacks"):
        assert banned not in captured

    assert result.text == "Hello world"
    assert result.finish_reason == "end_turn"
    assert result.tokens_in == 1000
    assert result.tokens_out == 2000
    assert result.model_version == "claude-sonnet-5-5-20260101"

    captured.clear()
    _anthropic_transport(
        provider="anthropic",
        api_key="sk-ant-test",
        model="claude-sonnet-5-5",
        messages=[{"role": "user", "content": "only user"}],
        params={},
        seed=None,
    )
    assert "system" not in captured
    assert captured["max_tokens"] == 1024
    assert captured["output_config"] == {"effort": "low"}


def test_anthropic_refusal_maps_to_empty_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _anthropic_response(
        stop_reason="refusal",
        stop_details=SimpleNamespace(category="cyber"),
    )
    _fake_anthropic(monkeypatch, response)

    result = _anthropic_transport(
        provider="anthropic",
        api_key="sk-ant-test",
        model="claude-sonnet-5-5",
        messages=[{"role": "user", "content": "do something"}],
        params={"max_tokens": 16},
        seed=None,
    )
    assert result.finish_reason == "refusal"
    assert result.text == ""
    assert result.raw["refusal_category"] == "cyber"


def test_anthropic_cost_from_usage_and_persists_across_clients(
    tmp_path: Path,
) -> None:
    spend_file = tmp_path / "spend.json"
    spend_file.write_text("0.0", encoding="utf-8")

    env = {
        "ANTHROPIC_API_KEY_1": "sk-ant-secret",
        "PACA_ANTHROPIC_BUDGET_USD": "100",
        "PACA_SPEND_FILE": str(spend_file),
    }
    stub = StubModel(responses=["ok"], tokens_in=1000, tokens_out=2000)
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env=env,
        load_env=False,
        transport=stub,
    )
    resp = client.chat(
        model="claude-sonnet-5-5",
        provider="anthropic",
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=64,
    )
    expected = (1000 * 2.00 + 2000 * 10.00) / 1_000_000.0
    assert resp.estimated_cost_usd == pytest.approx(expected)

    # Spend is tracked in the global spend file (not per-cache usage.json)
    global_spent = float(spend_file.read_text(encoding="utf-8"))
    assert global_spent == pytest.approx(expected)

    # A fresh client instance reads the same persisted spend from the global file.
    client2 = LLMClient(
        cache_dir=tmp_path / "cache",
        env=env,
        load_env=False,
        transport=StubModel(),
    )
    global_spent_after = float(spend_file.read_text(encoding="utf-8"))
    assert global_spent_after == pytest.approx(expected)

    # Budget slightly above spent but below spent + worst-case -> refuses,
    # proving the persisted spend is actually consulted.
    client2._anthropic_budget_usd = expected + 0.001
    with pytest.raises(BudgetExceededError):
        client2.chat(
            model="claude-sonnet-5-5",
            provider="anthropic",
            messages=[{"role": "user", "content": "another prompt"}],
            max_tokens=1024,
        )


def test_anthropic_budget_refuses_before_call_but_allows_cache_hits(
    tmp_path: Path,
) -> None:
    env = {
        "ANTHROPIC_API_KEY_1": "sk-ant-secret",
        "PACA_ANTHROPIC_BUDGET_USD": "100",
    }
    stub = StubModel(responses=["ok"], tokens_in=10, tokens_out=5)
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env=env,
        load_env=False,
        transport=stub,
    )
    messages = [{"role": "user", "content": "cache me"}]
    first = client.chat(
        model="claude-sonnet-5-5",
        provider="anthropic",
        messages=messages,
        max_tokens=16,
    )
    assert first.cached is False
    assert len(stub.calls) == 1

    # Shrink the budget so any *uncached* call would overshoot.
    client._anthropic_budget_usd = 1e-9

    cached = client.chat(
        model="claude-sonnet-5-5",
        provider="anthropic",
        messages=messages,
        max_tokens=16,
    )
    assert cached.cached is True
    assert len(stub.calls) == 1  # cached call never hits the budget gate

    with pytest.raises(BudgetExceededError):
        client.chat(
            model="claude-sonnet-5-5",
            provider="anthropic",
            messages=[{"role": "user", "content": "new uncached prompt"}],
            max_tokens=16,
        )
    assert len(stub.calls) == 1  # refused before the transport was invoked


def test_anthropic_plain_api_key_acts_as_key_one() -> None:
    plain = discover_keys(env={"ANTHROPIC_API_KEY": "plain"}, load_env=False)
    assert [(k.env_name, k.provider, k.index) for k in plain] == [
        ("ANTHROPIC_API_KEY", "anthropic", 1)
    ]

    both = discover_keys(
        env={"ANTHROPIC_API_KEY": "plain", "ANTHROPIC_API_KEY_1": "numbered"},
        load_env=False,
    )
    assert [k.env_name for k in both] == ["ANTHROPIC_API_KEY_1"]


def test_anthropic_non_allowlisted_model_refused(tmp_path: Path) -> None:
    stub = StubModel()
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        env={"ANTHROPIC_API_KEY_1": "sk-ant-secret"},
        load_env=False,
        transport=stub,
    )
    with pytest.raises(ModelNotAllowedError):
        client.chat(
            model="claude-opus-4-1",
            provider="anthropic",
            messages=[{"role": "user", "content": "hi"}],
        )
    assert stub.calls == []


def test_anthropic_budget_file_locked_ledger(tmp_path: Path) -> None:
    """Two LLMClient instances with different cache_dirs share one global spend file.

    First call costs 1.2, second costs 1.2 -> total 2.4 > budget 2.0 -> BudgetExceededError.
    """
    spend_file = tmp_path / "spend.json"
    spend_file.write_text("0.0", encoding="utf-8")

    transport: Any = ...  # placeholder, will be set below

    # A stub that returns 100k in / 100k out per call
    stub = StubModel(
        responses=["ok"],
        tokens_in=100_000,
        tokens_out=100_000,
    )

    # Client A - different cache_dir, same spend_file
    client_a = LLMClient(
        cache_dir=tmp_path / "cache_a",
        env={
            "PACA_ANTHROPIC_BUDGET_USD": "2.0",
            "PACA_SPEND_FILE": str(spend_file),
        },
        load_env=False,
        transport=stub,
    )

    # Client B - different cache_dir, same spend_file
    client_b = LLMClient(
        cache_dir=tmp_path / "cache_b",
        env={
            "PACA_ANTHROPIC_BUDGET_USD": "2.0",
            "PACA_SPEND_FILE": str(spend_file),
        },
        load_env=False,
        transport=stub,
    )

    # First call (from either client) should be allowed
    resp_a = client_a.chat(
        model="claude-sonnet-5-5",
        provider="anthropic",
        messages=[{"role": "user", "content": "first prompt"}],
        max_tokens=1024,
    )
    assert resp_a.cached is False


    """One real Groq call to openai/gpt-oss-20b (tiny prompt, max_tokens<=16) + cache hit."""
    log_path = tmp_path / "llm.jsonl"
    client = LLMClient(
        cache_dir=tmp_path / "cache",
        log_path=log_path,
        load_env=True,
    )
    assert client.keys_for("groq"), "GROQ_API_KEY_1 must be configured in .env"

    messages = [{"role": "user", "content": "Say OK."}]
    first = client.chat(
        model="openai/gpt-oss-20b",
        messages=messages,
        temperature=0.0,
        max_tokens=16,
        reasoning_effort="low",
        seed=123,
    )
    assert first.cached is False
    assert first.provider == "groq"
    assert first.tokens_in > 0
    assert first.tokens_out > 0
    assert first.finish_reason is not None

    second = client.chat(
        model="openai/gpt-oss-20b",
        messages=messages,
        temperature=0.0,
        max_tokens=16,
        reasoning_effort="low",
        seed=123,
    )
    assert second.cached is True
    assert second.cache_key == first.cache_key
    assert second.text == first.text

    usage = client.get_daily_usage()
    assert usage["by_key_model"][f"{first.key_id}:openai/gpt-oss-20b"]["requests"] == 1
    lines = log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2


def test_anthropic_budget_file_locked_ledger(tmp_path: Path) -> None:
    """Two LLMClient instances with different cache_dirs share one global spend file.

    First call costs 1.2, second costs 1.2 -> total 2.4 > budget 2.0 -> BudgetExceededError.
    The spend file is global (same PACA_SPEND_FILE), so both clients see the same spend.
    """
    spend_file = tmp_path / "spend.json"
    spend_file.write_text("0.0", encoding="utf-8")

    # A stub that returns 100k in / 100k out per call
    stub = StubModel(
        responses=["ok"],
        tokens_in=100_000,
        tokens_out=100_000,
    )

    # Client A - different cache_dir, same spend_file
    client_a = LLMClient(
        cache_dir=tmp_path / "cache_a",
        env={
            "ANTHROPIC_API_KEY_1": "sk-ant-test",
            "PACA_ANTHROPIC_BUDGET_USD": "2.0",
            "PACA_SPEND_FILE": str(spend_file),
        },
        load_env=False,
        transport=stub,
    )

    # Client B - different cache_dir, same spend_file
    client_b = LLMClient(
        cache_dir=tmp_path / "cache_b",
        env={
            "ANTHROPIC_API_KEY_1": "sk-ant-test",
            "PACA_ANTHROPIC_BUDGET_USD": "2.0",
            "PACA_SPEND_FILE": str(spend_file),
        },
        load_env=False,
        transport=stub,
    )

    # First call from client_a should be allowed (spent=0 + worst~1.0 < budget 2.0)
    resp_a = client_a.chat(
        model="claude-sonnet-5-5",
        provider="anthropic",
        messages=[{"role": "user", "content": "first prompt"}],
        max_tokens=100000,
    )
    assert resp_a.cached is False

    # Check global spend file is now 1.2
    global_spent = float(spend_file.read_text(encoding="utf-8"))
    assert global_spent == pytest.approx(1.2), f"Expected 1.2, got {global_spent}"

    # Second call from client_b should raise BudgetExceededError
    # (spent=1.2 + worst~1.0 > budget 2.0)
    try:
        resp_b = client_b.chat(
            model="claude-sonnet-5-5",
            provider="anthropic",
            messages=[{"role": "user", "content": "second prompt"}],
            max_tokens=100000,
        )
        assert False, "Expected BudgetExceededError"
    except BudgetExceededError:
        pass

    # Verify global spend is 1.2 (second call was blocked by budget, so no additional spend)
    global_spent_after = float(spend_file.read_text(encoding="utf-8"))
    assert global_spent_after == pytest.approx(1.2), f"Expected 1.2, got {global_spent_after}"

