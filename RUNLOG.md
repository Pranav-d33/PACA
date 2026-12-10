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
