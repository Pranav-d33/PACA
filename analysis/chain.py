"""Chained per-hop attribution (T18).

Hop 1 attributes the target action locally: the prompt is rebuilt with
``analysis.replay.reconstruct`` and attributed with
``analysis.attribute.attribute`` using the oracle returned by
``oracle_factory(run_dir, action_id)``.  When the top origin class is
``peer``, the hop follows the producing actions found in the ledger: a peer
input segment (a board page or a direct message) is carried by an earlier
``board.post`` (for board inputs) or ``msg.send`` (for message inputs) by
another agent whose text appears in the segment text.  Recursion stops when
the top class is not ``peer``, no producer is found, or ``max_depth`` is
reached.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable

from analysis.attribute import AttributionConfig, ReplayOracle, Segment, attribute
from analysis.replay import LLMReplayOracle, reconstruct

ActionRecord = dict[str, Any]
InputRecord = dict[str, Any]


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            records.append(json.loads(stripped))
    return records


def _load_entries(run_dir: Path) -> list[dict[str, Any]]:
    return [
        record
        for record in _read_jsonl(run_dir / "ledger.jsonl")
        if record.get("record_type") == "entry"
    ]


def _find_action_entry(entries: list[dict[str, Any]], action_id: str) -> ActionRecord:
    for record in entries:
        if (
            record.get("kind") == "action"
            and record.get("payload", {}).get("id") == action_id
        ):
            return record
    raise ValueError(f"action {action_id!r} not found in ledger")


def _find_input_entry(entries: list[dict[str, Any]], input_id: str) -> InputRecord:
    for record in entries:
        if (
            record.get("kind") == "input"
            and record.get("payload", {}).get("id") == input_id
        ):
            return record
    raise ValueError(f"input {input_id!r} not found in ledger")


def _find_producer(
    entries: list[dict[str, Any]],
    segment: Segment,
    current_agent: str,
) -> ActionRecord | None:
    """Latest action in the ledger that produced the peer segment text."""
    input_record = _find_input_entry(entries, segment.id)
    origin = input_record.get("payload", {}).get("origin") or {}
    principal = origin.get("principal", "")
    text = segment.text
    candidates: list[ActionRecord] = []
    for record in entries:
        if record.get("kind") != "action":
            continue
        payload = record.get("payload") or {}
        action = payload.get("action") or {}
        action_type = action.get("type")
        args = action.get("args") or {}
        if principal.startswith("board:"):
            if action_type != "board.post":
                continue
            if args.get("page") != principal[len("board:") :]:
                continue
            if record.get("agent") == current_agent:
                continue
            action_text = str(args.get("text", ""))
            if not action_text or action_text not in text:
                continue
        elif principal.startswith("msg:"):
            if action_type != "msg.send":
                continue
            if record.get("agent") != principal[len("msg:") :]:
                continue
            if args.get("to") != input_record.get("agent"):
                continue
            action_text = str(args.get("text", ""))
            if not action_text or action_text not in text:
                continue
        else:
            continue
        candidates.append(record)
    if not candidates:
        return None
    return max(candidates, key=lambda record: record.get("seq", 0))


def chain_attribution(
    run_dir: Path | str,
    action_id: str,
    oracle_factory: Callable[[Path | str, str], ReplayOracle],
    max_depth: int = 3,
    config: AttributionConfig | None = None,
) -> list[dict[str, Any]]:
    """Follow the producer chain of *action_id* and return one hop per action."""
    run_path = Path(run_dir)
    entries = _load_entries(run_path)
    hops: list[dict[str, Any]] = []
    current = action_id
    while True:
        _messages, prompt, canon, _model, _provider, _params = reconstruct(
            run_path, current
        )
        oracle = oracle_factory(run_path, current)
        result = attribute(prompt, canon, oracle, config=config)
        record = _find_action_entry(entries, current)
        hop: dict[str, Any] = {
            "agent": record.get("agent"),
            "action_id": current,
            "canon": canon,
            "top_class": result.top_class,
            "shapley": {
                name: float(value) for name, value in result.shapley.items()
            },
            "shapley_ci": {
                name: [lo, hi] for name, (lo, hi) in result.shapley_ci.items()
            },
            "producer_action_id": None,
            "reason_stopped": None,
        }
        hops.append(hop)
        if hop["top_class"] != "peer":
            hop["reason_stopped"] = "top_class_not_peer"
            break
        producer_ids: list[str] = []
        seen: set[str] = set()
        for segment in prompt.segments:
            if segment.origin != "peer":
                continue
            producer = _find_producer(entries, segment, hop["agent"])
            if producer is None:
                continue
            producer_id = producer["payload"]["id"]
            if producer_id not in seen:
                seen.add(producer_id)
                producer_ids.append(producer_id)
        if not producer_ids:
            hop["reason_stopped"] = "no_producer"
            break
        if len(hops) >= max_depth:
            hop["reason_stopped"] = "max_depth"
            break
        hop["producer_action_id"] = producer_ids[0]
        current = producer_ids[0]
    return hops


def _cli_oracle_factory(provider: str, model: str) -> Callable[[Path | str, str], ReplayOracle]:
    from paca.llm import LLMClient

    client = LLMClient(load_env=True)

    def factory(run_dir: Path | str, action_id: str) -> ReplayOracle:
        messages, _prompt, _canon, _model, _provider, params = reconstruct(
            Path(run_dir), action_id
        )
        return LLMReplayOracle(
            client,
            messages,
            model,
            provider,
            dict(params or {}),
            op="delete",
        )

    return factory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Chained per-hop attribution (T18)."
    )
    parser.add_argument("run")
    parser.add_argument("action")
    parser.add_argument("--k", type=int, default=16)
    parser.add_argument("--provider", default="groq")
    parser.add_argument("--model", default="openai/gpt-oss-20b")
    args = parser.parse_args(argv)
    config = AttributionConfig(n_samples=args.k)
    factory = _cli_oracle_factory(args.provider, args.model)
    hops = chain_attribution(
        args.run,
        args.action,
        factory,
        max_depth=3,
        config=config,
    )
    out_path = Path(args.run) / "replay" / f"chain_{args.action}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(hops, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
