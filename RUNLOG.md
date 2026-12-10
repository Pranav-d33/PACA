# RUNLOG

## Pre-sprint setup (2026-12-10) — preexisting, not judged
- Repo scaffold: AGENTS.md, TASKS.md, .gitignore, .env.example, docs/ (plan). No PACA code.

## Pre-sprint determinism probe (2026-12-10, throwaway script, Modal L4, vLLM 0.35.0, Qwen/Qwen2.5-7B-Instruct, T=0.7, seed=123)
Run: https://modal.com/apps/pranav-d33/main/ap-HmqHlbHBC2U3QGqW4lFNbu
- Same prompt + same seed, 3 sequential solo calls: NOT identical.
- Same prompt + same seed, 3 calls each batched with 7 unrelated prompts: identical to each other.
- Solo vs batched: differ. 3 different seeds: 3 distinct outputs (seed works).
- The action type was the same (board.post) in both samples; only the free text differed.
- Unconfirmed hypothesis: the first solo call ran without the prefix cache and later calls hit it (numeric drift).
  T7 must re-test with enable_prefix_caching=False and vLLM batch-invariant mode before relying on exact replay;
  otherwise treat replay as statistical (k samples, CIs) and compare on `canon`, not raw text.

## T1 — LLM client (2026-12-10)
- **What changed:**
  - Created `.venv` (Python 3.14) and `requirements.txt` (`openai>=1.50.0`, `python-dotenv>=1.0.1`, `pytest>=8.3.0`), plus `pyproject.toml` (`pythonpath = ["."]`) and `.gitignore` entry for `.cache/`.
  - Implemented `paca/__init__.py` and `paca/llm.py` (`LLMClient`):
    - Enforces the free-model allowlist (`GROQ_MODELS`, `OPENROUTER_MODELS`), refusing `openrouter/free` and any non-allowlisted model via `ModelNotAllowedError`.
    - Discovers numbered keys (`OPENROUTER_API_KEY_1..n`, `GROQ_API_KEY_1..n`, `GEMINI_API_KEY_1..n`, `NVIDIA_API_KEY_1..n`) and `<NAME>_ACCOUNT` labels from env (defaulting missing account labels to per-key isolation).
    - Tracks daily requests and tokens per account/org (and per key+model) in `usage.json`, enforces RPM/TPM pacing per account bucket, stops cleanly with `DailyCapReachedError` on cap, and rotates keys/accounts on 429/quota errors.
    - Disk-caches responses by SHA-256 of `(provider, model, messages, params, seed)` and logs every call (live and cached) to `llm.jsonl` without secrets.
  - Added `tests/test_llm.py` with `StubModel` unit tests and one real Groq call (`openai/gpt-oss-20b`, `max_tokens=16`).
  - Marked T1 `[x]` in `TASKS.md` and listed `paca/llm.py and its tests (T1)` under `Preexisting` in `README.md`.
- **Test command & output:**
  ```
  $ .venv/bin/pytest -v tests/test_llm.py
  ============================= test session starts ==============================
  platform linux -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- /home/pranav/my_projects/paca/.venv/bin/python
  cachedir: .pytest_cache
  rootdir: /home/pranav/my_projects/paca
  configfile: pyproject.toml
  plugins: anyio-4.16.0
  collecting ... 
  collected 16 items                                                             

  tests/test_llm.py::test_discover_keys_arbitrary_n_and_account_labels PASSED [  6%]
  tests/test_llm.py::test_non_allowlisted_model_refused[openrouter/free-None] PASSED [ 12%]
  tests/test_llm.py::test_non_allowlisted_model_refused[openrouter/free-openrouter] PASSED [ 18%]
  tests/test_llm.py::test_non_allowlisted_model_refused[gpt-4o-None] PASSED [ 25%]
  tests/test_llm.py::test_non_allowlisted_model_refused[meta-llama/llama-3-8b-instruct-groq] PASSED [ 31%]
  tests/test_llm.py::test_non_allowlisted_model_refused[google/gemma-4-31b-it:free-groq] PASSED [ 37%]
  tests/test_llm.py::test_non_allowlisted_model_refused[openai/gpt-oss-20b-openrouter] PASSED [ 43%]
  tests/test_llm.py::test_non_allowlisted_model_refused[-None] PASSED      [ 50%]
  tests/test_llm.py::test_cache_hit_makes_no_second_network_call PASSED    [ 56%]
  tests/test_llm.py::test_compute_cache_key_deterministic_over_param_order PASSED [ 62%]
  tests/test_llm.py::test_daily_cap_stop_by_requests_and_tokens PASSED     [ 68%]
  tests/test_llm.py::test_key_rotation_on_simulated_429 PASSED             [ 75%]
  tests/test_llm.py::test_rate_pacing_sleeps_when_rpm_reached PASSED       [ 81%]
  tests/test_llm.py::test_missing_api_key_raises_clear_error PASSED        [ 87%]
  tests/test_llm.py::test_daily_quota_429_blocks_same_account_and_persists_usage PASSED [ 93%]
  tests/test_llm.py::test_real_groq_call_succeeds_and_is_cached PASSED     [100%]

  ============================== 16 passed in 0.88s ==============================
  ```
- **Open issues / notes:**
  - Observed on the real `openai/gpt-oss-20b` call: with `max_tokens=16`, Groq puts output tokens into `reasoning` (`finish_reason="length"`, `response_text=""`). Future tasks (e.g. T6) should use a sufficient `max_tokens` budget (e.g. `>=256`) for reasoning models so final `content` is populated.

## T1 verification (Claude, independent)
- Re-ran tests: 16 passed. Hidden checks (not in repo): cache hit makes no network call; allowlist equals AGENTS.md; refuses openrouter/free, paid and unsuffixed models; rotates to a second account on 429; per-account daily cap (4 ok, 5th refused, no network); no secret in cache, logs, usage or reprs; no real key anywhere in repo outside .env.
- Known: real Groq gpt-oss-20b call at max_tokens=16 returned empty text (reasoning tokens). T6 must budget max_tokens for reasoning.
