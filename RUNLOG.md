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

## T2 — Keys + ledger (2026-12-10)
- **What changed:**
  - Added `pynacl>=1.5.0` to `requirements.txt`.
  - Implemented `paca/keys.py` (`KeyService`, `canonical_json`, `canonical_bytes`, `sha256_hex`):
    - Generates and stores Ed25519 keypairs via PyNaCl; private `SigningKey` objects remain encapsulated in `KeyService` and are never returned by any public method or representation.
    - Exposes `sign`, `sign_canonical`, `verify`, `verify_canonical`, and public-key export/import (`export_public_keys`, `import_public_keys`) for verify-only offline verification.
  - Implemented `paca/ledger.py` (`Ledger`, `LedgerEntry`, `LedgerCheckpoint`, `compute_merkle_root`, `VerificationResult`, `VerificationIssue`):
    - Per-agent append-only SHA-256 hash chains over canonical JSON (sorted keys, compact separators) signed via `KeyService`.
    - Signed binary Merkle checkpoints over all active chain heads with a strictly monotonically increasing `checkpoint_seq` counter and checkpoint chaining.
    - `Ledger.verify(...)` detects payload/header tampering, entry or checkpoint reordering, entry or checkpoint deletion, forged or wrong-key signatures (plus optional key-policy checks), and tail truncation relative to the latest signed checkpoint (and optional external `trusted_checkpoint`).
    - Supports JSONL export/import round-trip (`to_jsonl`, `export_jsonl`, `from_jsonl_str`, `import_jsonl`, `from_jsonl`) and optional incremental JSONL file streaming via `Ledger(ks, path=...)`.
  - Added `tests/test_keys_ledger.py` covering canonical JSON, key isolation, multi-agent hash chains, Merkle checkpoints, offline public-key verification, JSONL round-trip, tamper, reorder, deletion, forged/wrong-key signatures, and tail truncation.
  - Marked T2 `[x]` in `TASKS.md` and listed `paca/keys.py, paca/ledger.py and tests (T2)` under `Preexisting` in `README.md`.
- **Test command & output:**
  ```
  $ .venv/bin/pytest -v tests/test_keys_ledger.py
  ============================= test session starts ==============================
  platform linux -- Python 3.14.0, pytest-9.2.0, pluggy-1.7.0 -- /home/pranav/my_projects/paca/.venv/bin/python
  cachedir: .pytest_cache
  rootdir: /home/pranav/my_projects/paca
  configfile: pyproject.toml
  plugins: anyio-4.16.0
  collecting ... 
  collected 11 items                                                             

  tests/test_keys_ledger.py::test_canonical_json_sorted_compact_and_rejects_nan PASSED [  9%]
  tests/test_keys_ledger.py::test_key_service_sign_verify_and_private_key_isolation PASSED [ 18%]
  tests/test_keys_ledger.py::test_per_agent_hash_chains_and_checkpoints_verify_with_public_keys_only PASSED [ 27%]
  tests/test_keys_ledger.py::test_jsonl_export_import_round_trip_and_incremental_path PASSED [ 36%]
  tests/test_keys_ledger.py::test_detects_payload_tamper PASSED            [ 45%]
  tests/test_keys_ledger.py::test_detects_reorder_entries_and_checkpoints PASSED [ 54%]
  tests/test_keys_ledger.py::test_detects_deletion_of_entries_and_checkpoints PASSED [ 63%]
  tests/test_keys_ledger.py::test_detects_forged_and_wrong_key_signatures PASSED [ 72%]
  tests/test_keys_ledger.py::test_detects_tail_truncation_relative_to_latest_checkpoint PASSED [ 81%]
  tests/test_keys_ledger.py::test_malformed_jsonl_raises_ledger_format_error PASSED [ 90%]
  tests/test_keys_ledger.py::test_merkle_root_deterministic_and_detects_checkpoint_tamper PASSED [100%]

  ============================== 11 passed in 0.05s ==============================
  ```
- **Open issues / notes:**
  - None.

## T2 verification (Claude, independent)
- Re-ran: 27 passed (T1+T2). Hidden attacks via edited JSONL: payload edit, cross-agent key forgery and tail+checkpoint truncation with an externally held trusted checkpoint are all DETECTED; clean ledger verifies; JSONL round-trip identical; no private key in public outputs or API.
- REQUIREMENT A (inherent, not a bug): if an attacker deletes the tail AND the latest checkpoint from the file, verify() without trusted_checkpoint cannot detect it. The runner must keep the latest signed checkpoint OUTSIDE the agent-writable ledger file (for example runs/<id>/checkpoints/ written only by the key-service process) and always pass trusted_checkpoint when verifying.
- REQUIREMENT B: KeyService is in-process; Python cannot hide _signing_keys from same-process code. Agents (and their scaffolds) must run in a separate process or container from the KeyService and gates (plan section 6.3); never import paca.keys inside agent code.

## SPRINT START: 2026-12-11 17:00 UTC
Everything committed after this line is sprint work. Commits before it (T1, T2, scaffold) are preexisting.
