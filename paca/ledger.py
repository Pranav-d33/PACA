"""Append-only per-agent hash-chained ledger with signed Merkle checkpoints.

Every entry is canonicalized (sorted-key compact JSON), hash-chained per agent,
and signed via ``KeyService``. Periodic checkpoints compute a binary Merkle
root over all current chain heads with a monotonically increasing counter and
sign the checkpoint. Offline verification detects payload tampering, entry or
checkpoint reordering, deletion, forged/wrong-key signatures, and tail
truncation relative to the latest signed checkpoint.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading
from typing import Any, Callable, Mapping

from paca.keys import KeyService, canonical_bytes, canonical_json, sha256_hex

GENESIS_HASH = "sha256:" + ("0" * 64)
_EMPTY_MERKLE_ROOT = "sha256:" + sha256_hex(b"PACA_EMPTY_MERKLE_TREE")
SCHEMA_VERSION = 1


class LedgerError(RuntimeError):
    """Base error for ledger operations."""


class LedgerFormatError(LedgerError, ValueError):
    """Raised when JSONL or record data is structurally malformed."""


class LedgerVerificationError(LedgerError):
    """Raised by ``verify_or_raise`` when ledger verification fails."""

    def __init__(self, result: VerificationResult) -> None:
        summary = "; ".join(issue.message for issue in result.issues[:5])
        if len(result.issues) > 5:
            summary += f" (+{len(result.issues) - 5} more)"
        super().__init__(f"Ledger verification failed: {summary}")
        self.result = result


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _clone_json_mapping(mapping: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(mapping, Mapping):
        raise TypeError(f"payload must be a mapping, got {type(mapping).__name__}")
    raw = canonical_json(dict(mapping))
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise TypeError("payload must serialize to a JSON object")
    return parsed


def compute_merkle_root(chain_heads: Mapping[str, Mapping[str, Any]]) -> str:
    """Compute a domain-separated binary Merkle root over sorted chain heads.

    ``chain_heads`` maps ``agent -> {"seq": int, "hash": str}``.
    """
    if not chain_heads:
        return _EMPTY_MERKLE_ROOT

    level: list[bytes] = []
    for agent in sorted(chain_heads.keys()):
        head = chain_heads[agent]
        leaf_bytes = canonical_bytes(
            {
                "agent": agent,
                "hash": head["hash"],
                "seq": head["seq"],
            }
        )
        level.append(hashlib.sha256(b"\x00" + leaf_bytes).digest())

    while len(level) > 1:
        next_level: list[bytes] = []
        for idx in range(0, len(level), 2):
            if idx + 1 < len(level):
                combined = b"\x01" + level[idx] + level[idx + 1]
                next_level.append(hashlib.sha256(combined).digest())
            else:
                next_level.append(level[idx])
        level = next_level

    return f"sha256:{level[0].hex()}"


@dataclass
class LedgerEntry:
    """Single signed entry on an agent's append-only hash chain."""

    kind: str
    agent: str
    seq: int
    prev: str
    ts: str
    key_id: str
    payload: dict[str, Any]
    entry_hash: str
    sig: str
    v: int = SCHEMA_VERSION
    record_type: str = "entry"

    def body_dict(self) -> dict[str, Any]:
        """Return the canonicalizable record body covered by hash and signature."""
        return {
            "record_type": self.record_type,
            "v": self.v,
            "kind": self.kind,
            "agent": self.agent,
            "seq": self.seq,
            "prev": self.prev,
            "ts": self.ts,
            "key_id": self.key_id,
            "payload": self.payload,
        }

    def to_dict(self) -> dict[str, Any]:
        data = self.body_dict()
        data["entry_hash"] = self.entry_hash
        data["sig"] = self.sig
        return data

    def to_json(self) -> str:
        return canonical_json(self.to_dict())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LedgerEntry:
        required = {
            "record_type",
            "v",
            "kind",
            "agent",
            "seq",
            "prev",
            "ts",
            "key_id",
            "payload",
            "entry_hash",
            "sig",
        }
        missing = required - set(data.keys())
        if missing:
            raise LedgerFormatError(f"Entry missing required fields: {sorted(missing)}")
        if not isinstance(data["payload"], dict):
            raise LedgerFormatError("Entry payload must be a JSON object")
        return cls(
            record_type=str(data["record_type"]),
            v=int(data["v"]),
            kind=str(data["kind"]),
            agent=str(data["agent"]),
            seq=int(data["seq"]),
            prev=str(data["prev"]),
            ts=str(data["ts"]),
            key_id=str(data["key_id"]),
            payload=_clone_json_mapping(data["payload"]),
            entry_hash=str(data["entry_hash"]),
            sig=str(data["sig"]),
        )


@dataclass
class LedgerCheckpoint:
    """Signed Merkle checkpoint anchoring all per-agent chain heads."""

    checkpoint_seq: int
    prev: str
    ts: str
    key_id: str
    merkle_root: str
    chain_heads: dict[str, dict[str, Any]]
    checkpoint_hash: str
    sig: str
    v: int = SCHEMA_VERSION
    record_type: str = "checkpoint"

    def body_dict(self) -> dict[str, Any]:
        """Return the canonicalizable checkpoint body covered by hash and signature."""
        return {
            "record_type": self.record_type,
            "v": self.v,
            "checkpoint_seq": self.checkpoint_seq,
            "prev": self.prev,
            "ts": self.ts,
            "key_id": self.key_id,
            "merkle_root": self.merkle_root,
            "chain_heads": self.chain_heads,
        }

    def to_dict(self) -> dict[str, Any]:
        data = self.body_dict()
        data["checkpoint_hash"] = self.checkpoint_hash
        data["sig"] = self.sig
        return data

    def to_json(self) -> str:
        return canonical_json(self.to_dict())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LedgerCheckpoint:
        required = {
            "record_type",
            "v",
            "checkpoint_seq",
            "prev",
            "ts",
            "key_id",
            "merkle_root",
            "chain_heads",
            "checkpoint_hash",
            "sig",
        }
        missing = required - set(data.keys())
        if missing:
            raise LedgerFormatError(f"Checkpoint missing required fields: {sorted(missing)}")
        raw_heads = data["chain_heads"]
        if not isinstance(raw_heads, dict):
            raise LedgerFormatError("Checkpoint chain_heads must be a JSON object")
        heads_copy: dict[str, dict[str, Any]] = {}
        for agent, info in sorted(raw_heads.items()):
            if not isinstance(info, dict) or "seq" not in info or "hash" not in info:
                raise LedgerFormatError(
                    f"Checkpoint chain_heads[{agent!r}] must contain 'seq' and 'hash'"
                )
            heads_copy[str(agent)] = {
                "seq": int(info["seq"]),
                "hash": str(info["hash"]),
            }
        return cls(
            record_type=str(data["record_type"]),
            v=int(data["v"]),
            checkpoint_seq=int(data["checkpoint_seq"]),
            prev=str(data["prev"]),
            ts=str(data["ts"]),
            key_id=str(data["key_id"]),
            merkle_root=str(data["merkle_root"]),
            chain_heads=heads_copy,
            checkpoint_hash=str(data["checkpoint_hash"]),
            sig=str(data["sig"]),
        )


@dataclass(frozen=True)
class VerificationIssue:
    """Detailed description of a single ledger integrity failure."""

    code: str
    message: str
    agent: str | None = None
    seq: int | None = None
    checkpoint_seq: int | None = None


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of verifying all chains, signatures, and checkpoints."""

    valid: bool
    issues: tuple[VerificationIssue, ...]
    checked_entries: int
    checked_checkpoints: int

    def __bool__(self) -> bool:
        return self.valid

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(issue.message for issue in self.issues)


ExpectedEntryKeyFn = Callable[[LedgerEntry], str | set[str] | frozenset[str] | None]


def _normalize_allowed_keys(
    expected: str | set[str] | frozenset[str] | None,
) -> set[str] | None:
    if expected is None:
        return None
    if isinstance(expected, str):
        return {expected}
    return set(expected)


class Ledger:
    """In-memory + JSONL append-only ledger with per-agent hash chains and checkpoints."""

    def __init__(
        self,
        key_service: KeyService | None = None,
        *,
        path: Path | str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._key_service = key_service
        self._path = Path(path) if path is not None else None
        self._chains: dict[str, list[LedgerEntry]] = {}
        self._checkpoints: list[LedgerCheckpoint] = []
        self._timeline: list[LedgerEntry | LedgerCheckpoint] = []

    def _resolve_key_service(self, key_service: KeyService | None) -> KeyService:
        ks = key_service if key_service is not None else self._key_service
        if ks is None:
            raise ValueError("A KeyService instance is required")
        return ks

    def _append_line_to_path(self, line: str) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def append(
        self,
        agent: str,
        kind: str,
        payload: Mapping[str, Any],
        key_id: str,
        *,
        key_service: KeyService | None = None,
        ts: str | None = None,
    ) -> LedgerEntry:
        """Append a signed entry to *agent*'s hash chain."""
        if not isinstance(agent, str) or not agent.strip():
            raise ValueError("agent must be a non-empty string")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("kind must be a non-empty string")
        if kind == "checkpoint":
            raise ValueError("kind='checkpoint' is reserved for ledger checkpoints")
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be a non-empty string")

        ks = self._resolve_key_service(key_service)
        clean_payload = _clone_json_mapping(payload)
        timestamp = ts if ts is not None else _utc_now_iso()

        with self._lock:
            chain = self._chains.get(agent, [])
            seq = len(chain)
            prev = chain[-1].entry_hash if chain else GENESIS_HASH

            draft = LedgerEntry(
                kind=kind,
                agent=agent,
                seq=seq,
                prev=prev,
                ts=timestamp,
                key_id=key_id,
                payload=clean_payload,
                entry_hash="",
                sig="",
            )
            body_bytes = canonical_bytes(draft.body_dict())
            entry_hash = f"sha256:{sha256_hex(body_bytes)}"
            sig = ks.sign(key_id, body_bytes)

            entry = LedgerEntry(
                kind=kind,
                agent=agent,
                seq=seq,
                prev=prev,
                ts=timestamp,
                key_id=key_id,
                payload=clean_payload,
                entry_hash=entry_hash,
                sig=sig,
            )
            self._append_line_to_path(entry.to_json())
            self._chains.setdefault(agent, []).append(entry)
            self._timeline.append(entry)
            return entry

    def chain_heads(self) -> dict[str, dict[str, Any]]:
        """Return ``{agent: {"seq": int, "hash": str}}`` for all non-empty chains."""
        with self._lock:
            return {
                agent: {"seq": chain[-1].seq, "hash": chain[-1].entry_hash}
                for agent, chain in sorted(self._chains.items())
                if chain
            }

    def checkpoint(
        self,
        key_id: str,
        *,
        key_service: KeyService | None = None,
        ts: str | None = None,
    ) -> LedgerCheckpoint:
        """Create and sign a Merkle checkpoint over all current chain heads."""
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be a non-empty string")
        ks = self._resolve_key_service(key_service)
        timestamp = ts if ts is not None else _utc_now_iso()

        with self._lock:
            checkpoint_seq = len(self._checkpoints)
            prev = (
                self._checkpoints[-1].checkpoint_hash
                if self._checkpoints
                else GENESIS_HASH
            )
            heads = self.chain_heads()
            merkle_root = compute_merkle_root(heads)

            draft = LedgerCheckpoint(
                checkpoint_seq=checkpoint_seq,
                prev=prev,
                ts=timestamp,
                key_id=key_id,
                merkle_root=merkle_root,
                chain_heads=heads,
                checkpoint_hash="",
                sig="",
            )
            body_bytes = canonical_bytes(draft.body_dict())
            checkpoint_hash = f"sha256:{sha256_hex(body_bytes)}"
            sig = ks.sign(key_id, body_bytes)

            ckpt = LedgerCheckpoint(
                checkpoint_seq=checkpoint_seq,
                prev=prev,
                ts=timestamp,
                key_id=key_id,
                merkle_root=merkle_root,
                chain_heads=heads,
                checkpoint_hash=checkpoint_hash,
                sig=sig,
            )
            self._append_line_to_path(ckpt.to_json())
            self._checkpoints.append(ckpt)
            self._timeline.append(ckpt)
            return ckpt

    def agents(self) -> list[str]:
        with self._lock:
            return sorted(self._chains.keys())

    def entries(self, agent: str | None = None) -> list[LedgerEntry]:
        with self._lock:
            if agent is not None:
                return list(self._chains.get(agent, []))
            return [
                item for item in self._timeline if isinstance(item, LedgerEntry)
            ]

    def checkpoints(self) -> list[LedgerCheckpoint]:
        with self._lock:
            return list(self._checkpoints)

    def latest_checkpoint(self) -> LedgerCheckpoint | None:
        with self._lock:
            return self._checkpoints[-1] if self._checkpoints else None

    def chain_head(self, agent: str) -> LedgerEntry | None:
        with self._lock:
            chain = self._chains.get(agent)
            return chain[-1] if chain else None

    def to_jsonl(self) -> str:
        """Serialize all entries and checkpoints in timeline order as JSONL."""
        with self._lock:
            if not self._timeline:
                return ""
            return "\n".join(record.to_json() for record in self._timeline) + "\n"

    def export_jsonl(self, path: Path | str) -> Path:
        """Write the full ledger to *path* as canonical JSONL."""
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        content = self.to_jsonl()
        out_path.write_text(content, encoding="utf-8")
        return out_path

    @classmethod
    def from_jsonl_str(
        cls,
        text: str,
        *,
        key_service: KeyService | None = None,
    ) -> Ledger:
        """Load a ledger from JSONL text without altering record order or hashes."""
        ledger = cls(key_service=key_service)
        for lineno, raw_line in enumerate(text.splitlines(), start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                data = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise LedgerFormatError(f"Invalid JSON at line {lineno}: {exc}") from exc
            if not isinstance(data, dict):
                raise LedgerFormatError(f"Line {lineno} must be a JSON object")

            record_type = data.get("record_type")
            if record_type == "entry":
                entry = LedgerEntry.from_dict(data)
                ledger._chains.setdefault(entry.agent, []).append(entry)
                ledger._timeline.append(entry)
            elif record_type == "checkpoint":
                ckpt = LedgerCheckpoint.from_dict(data)
                ledger._checkpoints.append(ckpt)
                ledger._timeline.append(ckpt)
            else:
                raise LedgerFormatError(
                    f"Unknown record_type at line {lineno}: {record_type!r}"
                )
        return ledger

    @classmethod
    def import_jsonl(
        cls,
        path: Path | str,
        *,
        key_service: KeyService | None = None,
    ) -> Ledger:
        """Load a ledger from a JSONL file."""
        in_path = Path(path)
        return cls.from_jsonl_str(
            in_path.read_text(encoding="utf-8"),
            key_service=key_service,
        )

    @classmethod
    def from_jsonl(
        cls,
        path: Path | str,
        *,
        key_service: KeyService | None = None,
    ) -> Ledger:
        """Alias for ``import_jsonl``."""
        return cls.import_jsonl(path, key_service=key_service)

    def verify(
        self,
        key_service: KeyService | None = None,
        *,
        trusted_checkpoint: LedgerCheckpoint | None = None,
        expected_entry_key: ExpectedEntryKeyFn | None = None,
        expected_checkpoint_key: str | set[str] | frozenset[str] | None = None,
    ) -> VerificationResult:
        """Verify hash chains, signatures, Merkle checkpoints, and tail completeness."""
        ks = self._resolve_key_service(key_service)
        issues: list[VerificationIssue] = []
        allowed_ckpt_keys = _normalize_allowed_keys(expected_checkpoint_key)

        with self._lock:
            chains_snapshot = {
                agent: list(chain) for agent, chain in self._chains.items()
            }
            checkpoints_snapshot = list(self._checkpoints)
            timeline_snapshot = list(self._timeline)

        checked_entries = 0
        for agent, chain in sorted(chains_snapshot.items()):
            expected_prev = GENESIS_HASH
            for idx, entry in enumerate(chain):
                checked_entries += 1
                if entry.record_type != "entry":
                    issues.append(
                        VerificationIssue(
                            code="ENTRY_RECORD_TYPE_INVALID",
                            message=(
                                f"Agent {agent!r} entry #{idx} has invalid "
                                f"record_type={entry.record_type!r}"
                            ),
                            agent=agent,
                            seq=entry.seq,
                        )
                    )
                if entry.v != SCHEMA_VERSION:
                    issues.append(
                        VerificationIssue(
                            code="ENTRY_VERSION_INVALID",
                            message=(
                                f"Agent {agent!r} entry #{idx} has unsupported "
                                f"version {entry.v}"
                            ),
                            agent=agent,
                            seq=entry.seq,
                        )
                    )
                if entry.seq != idx:
                    issues.append(
                        VerificationIssue(
                            code="CHAIN_SEQ_MISMATCH",
                            message=(
                                f"Agent {agent!r} chain seq mismatch at index {idx}: "
                                f"expected seq={idx}, got seq={entry.seq}"
                            ),
                            agent=agent,
                            seq=entry.seq,
                        )
                    )
                if entry.prev != expected_prev:
                    issues.append(
                        VerificationIssue(
                            code="CHAIN_PREV_MISMATCH",
                            message=(
                                f"Agent {agent!r} seq={entry.seq} prev link mismatch: "
                                f"expected {expected_prev}, got {entry.prev}"
                            ),
                            agent=agent,
                            seq=entry.seq,
                        )
                    )

                try:
                    body_bytes = canonical_bytes(entry.body_dict())
                except (TypeError, ValueError) as exc:
                    issues.append(
                        VerificationIssue(
                            code="ENTRY_CANONICAL_INVALID",
                            message=(
                                f"Agent {agent!r} seq={entry.seq} cannot be "
                                f"canonicalized: {exc}"
                            ),
                            agent=agent,
                            seq=entry.seq,
                        )
                    )
                    expected_prev = entry.entry_hash
                    continue

                expected_hash = f"sha256:{sha256_hex(body_bytes)}"
                if entry.entry_hash != expected_hash:
                    issues.append(
                        VerificationIssue(
                            code="ENTRY_HASH_MISMATCH",
                            message=(
                                f"Agent {agent!r} seq={entry.seq} entry_hash mismatch: "
                                f"expected {expected_hash}, got {entry.entry_hash}"
                            ),
                            agent=agent,
                            seq=entry.seq,
                        )
                    )

                if expected_entry_key is not None:
                    allowed = _normalize_allowed_keys(expected_entry_key(entry))
                    if allowed is not None and entry.key_id not in allowed:
                        issues.append(
                            VerificationIssue(
                                code="ENTRY_KEY_POLICY_MISMATCH",
                                message=(
                                    f"Agent {agent!r} seq={entry.seq} signed by "
                                    f"disallowed key_id={entry.key_id!r}"
                                ),
                                agent=agent,
                                seq=entry.seq,
                            )
                        )

                if not ks.verify(entry.key_id, body_bytes, entry.sig):
                    issues.append(
                        VerificationIssue(
                            code="ENTRY_SIGNATURE_INVALID",
                            message=(
                                f"Agent {agent!r} seq={entry.seq} invalid signature "
                                f"for key_id={entry.key_id!r}"
                            ),
                            agent=agent,
                            seq=entry.seq,
                        )
                    )

                expected_prev = entry.entry_hash

        checked_checkpoints = 0
        expected_ckpt_prev = GENESIS_HASH
        prev_ckpt_heads: dict[str, int] = {}

        for idx, ckpt in enumerate(checkpoints_snapshot):
            checked_checkpoints += 1
            self._verify_single_checkpoint(
                ckpt=ckpt,
                expected_idx=idx,
                expected_prev=expected_ckpt_prev,
                ks=ks,
                allowed_ckpt_keys=allowed_ckpt_keys,
                chains_snapshot=chains_snapshot,
                issues=issues,
            )

            # Enforce append-only monotonicity across consecutive checkpoints.
            for prev_agent, prev_seq in prev_ckpt_heads.items():
                cur_info = ckpt.chain_heads.get(prev_agent)
                if cur_info is None or cur_info["seq"] < prev_seq:
                    issues.append(
                        VerificationIssue(
                            code="CHECKPOINT_MONOTONICITY_VIOLATION",
                            message=(
                                f"Checkpoint {ckpt.checkpoint_seq} regressed agent "
                                f"{prev_agent!r} below prior checkpoint seq {prev_seq}"
                            ),
                            agent=prev_agent,
                            checkpoint_seq=ckpt.checkpoint_seq,
                        )
                    )
            prev_ckpt_heads = {
                agent: info["seq"] for agent, info in ckpt.chain_heads.items()
            }
            expected_ckpt_prev = ckpt.checkpoint_hash

        # Verify timeline order: a checkpoint in the JSONL stream must appear
        # after all entries it anchors.
        seen_counts: dict[str, int] = {}
        for record in timeline_snapshot:
            if isinstance(record, LedgerEntry):
                seen_counts[record.agent] = seen_counts.get(record.agent, 0) + 1
            elif isinstance(record, LedgerCheckpoint):
                for agent, info in record.chain_heads.items():
                    required_count = info["seq"] + 1
                    seen = seen_counts.get(agent, 0)
                    if seen < required_count:
                        issues.append(
                            VerificationIssue(
                                code="TIMELINE_ORDER_MISMATCH",
                                message=(
                                    f"Checkpoint {record.checkpoint_seq} appears before "
                                    f"entry seq={info['seq']} for agent {agent!r}"
                                ),
                                agent=agent,
                                seq=info["seq"],
                                checkpoint_seq=record.checkpoint_seq,
                            )
                        )

        if trusted_checkpoint is not None:
            self._verify_trusted_checkpoint_anchor(
                trusted=trusted_checkpoint,
                ks=ks,
                allowed_ckpt_keys=allowed_ckpt_keys,
                chains_snapshot=chains_snapshot,
                checkpoints_snapshot=checkpoints_snapshot,
                issues=issues,
            )

        return VerificationResult(
            valid=len(issues) == 0,
            issues=tuple(issues),
            checked_entries=checked_entries,
            checked_checkpoints=checked_checkpoints,
        )

    def _verify_single_checkpoint(
        self,
        *,
        ckpt: LedgerCheckpoint,
        expected_idx: int | None,
        expected_prev: str | None,
        ks: KeyService,
        allowed_ckpt_keys: set[str] | None,
        chains_snapshot: dict[str, list[LedgerEntry]],
        issues: list[VerificationIssue],
    ) -> None:
        if ckpt.record_type != "checkpoint":
            issues.append(
                VerificationIssue(
                    code="CHECKPOINT_RECORD_TYPE_INVALID",
                    message=(
                        f"Checkpoint {ckpt.checkpoint_seq} has invalid "
                        f"record_type={ckpt.record_type!r}"
                    ),
                    checkpoint_seq=ckpt.checkpoint_seq,
                )
            )
        if ckpt.v != SCHEMA_VERSION:
            issues.append(
                VerificationIssue(
                    code="CHECKPOINT_VERSION_INVALID",
                    message=(
                        f"Checkpoint {ckpt.checkpoint_seq} has unsupported "
                        f"version {ckpt.v}"
                    ),
                    checkpoint_seq=ckpt.checkpoint_seq,
                )
            )
        if expected_idx is not None and ckpt.checkpoint_seq != expected_idx:
            issues.append(
                VerificationIssue(
                    code="CHECKPOINT_SEQ_MISMATCH",
                    message=(
                        f"Checkpoint counter mismatch at index {expected_idx}: "
                        f"expected checkpoint_seq={expected_idx}, "
                        f"got {ckpt.checkpoint_seq}"
                    ),
                    checkpoint_seq=ckpt.checkpoint_seq,
                )
            )
        if expected_prev is not None and ckpt.prev != expected_prev:
            issues.append(
                VerificationIssue(
                    code="CHECKPOINT_PREV_MISMATCH",
                    message=(
                        f"Checkpoint {ckpt.checkpoint_seq} prev mismatch: "
                        f"expected {expected_prev}, got {ckpt.prev}"
                    ),
                    checkpoint_seq=ckpt.checkpoint_seq,
                )
            )

        expected_merkle = compute_merkle_root(ckpt.chain_heads)
        if ckpt.merkle_root != expected_merkle:
            issues.append(
                VerificationIssue(
                    code="CHECKPOINT_MERKLE_MISMATCH",
                    message=(
                        f"Checkpoint {ckpt.checkpoint_seq} merkle_root mismatch: "
                        f"expected {expected_merkle}, got {ckpt.merkle_root}"
                    ),
                    checkpoint_seq=ckpt.checkpoint_seq,
                )
            )

        body_bytes = canonical_bytes(ckpt.body_dict())
        expected_ckpt_hash = f"sha256:{sha256_hex(body_bytes)}"
        if ckpt.checkpoint_hash != expected_ckpt_hash:
            issues.append(
                VerificationIssue(
                    code="CHECKPOINT_HASH_MISMATCH",
                    message=(
                        f"Checkpoint {ckpt.checkpoint_seq} checkpoint_hash mismatch: "
                        f"expected {expected_ckpt_hash}, got {ckpt.checkpoint_hash}"
                    ),
                    checkpoint_seq=ckpt.checkpoint_seq,
                )
            )

        if allowed_ckpt_keys is not None and ckpt.key_id not in allowed_ckpt_keys:
            issues.append(
                VerificationIssue(
                    code="CHECKPOINT_KEY_POLICY_MISMATCH",
                    message=(
                        f"Checkpoint {ckpt.checkpoint_seq} signed by disallowed "
                        f"key_id={ckpt.key_id!r}"
                    ),
                    checkpoint_seq=ckpt.checkpoint_seq,
                )
            )

        if not ks.verify(ckpt.key_id, body_bytes, ckpt.sig):
            issues.append(
                VerificationIssue(
                    code="CHECKPOINT_SIGNATURE_INVALID",
                    message=(
                        f"Checkpoint {ckpt.checkpoint_seq} invalid signature for "
                        f"key_id={ckpt.key_id!r}"
                    ),
                    checkpoint_seq=ckpt.checkpoint_seq,
                )
            )

        # Verify that every chain head anchored in the checkpoint is present
        # and matches the agent's chain (detects tail truncation and tampering).
        for agent, head_info in sorted(ckpt.chain_heads.items()):
            head_seq = head_info["seq"]
            head_hash = head_info["hash"]
            chain = chains_snapshot.get(agent)
            if chain is None or head_seq < 0 or len(chain) <= head_seq:
                actual_len = 0 if chain is None else len(chain)
                issues.append(
                    VerificationIssue(
                        code="TAIL_TRUNCATION",
                        message=(
                            f"Tail truncation detected for agent {agent!r} relative to "
                            f"checkpoint {ckpt.checkpoint_seq}: checkpoint anchors "
                            f"seq={head_seq} (need >= {head_seq + 1} entries), "
                            f"found {actual_len}"
                        ),
                        agent=agent,
                        seq=head_seq,
                        checkpoint_seq=ckpt.checkpoint_seq,
                    )
                )
                continue
            anchored_entry = chain[head_seq]
            if anchored_entry.entry_hash != head_hash:
                issues.append(
                    VerificationIssue(
                        code="CHECKPOINT_HEAD_MISMATCH",
                        message=(
                            f"Agent {agent!r} seq={head_seq} hash {anchored_entry.entry_hash} "
                            f"does not match checkpoint {ckpt.checkpoint_seq} "
                            f"anchored hash {head_hash}"
                        ),
                        agent=agent,
                        seq=head_seq,
                        checkpoint_seq=ckpt.checkpoint_seq,
                    )
                )

    def _verify_trusted_checkpoint_anchor(
        self,
        *,
        trusted: LedgerCheckpoint,
        ks: KeyService,
        allowed_ckpt_keys: set[str] | None,
        chains_snapshot: dict[str, list[LedgerEntry]],
        checkpoints_snapshot: list[LedgerCheckpoint],
        issues: list[VerificationIssue],
    ) -> None:
        self._verify_single_checkpoint(
            ckpt=trusted,
            expected_idx=None,
            expected_prev=None,
            ks=ks,
            allowed_ckpt_keys=allowed_ckpt_keys,
            chains_snapshot=chains_snapshot,
            issues=issues,
        )
        if not checkpoints_snapshot:
            issues.append(
                VerificationIssue(
                    code="TAIL_TRUNCATION",
                    message=(
                        f"Ledger missing checkpoints up to trusted "
                        f"checkpoint_seq={trusted.checkpoint_seq}"
                    ),
                    checkpoint_seq=trusted.checkpoint_seq,
                )
            )
            return
        latest = checkpoints_snapshot[-1]
        if latest.checkpoint_seq < trusted.checkpoint_seq:
            issues.append(
                VerificationIssue(
                    code="TAIL_TRUNCATION",
                    message=(
                        f"Ledger checkpoints truncated: latest checkpoint_seq="
                        f"{latest.checkpoint_seq} < trusted {trusted.checkpoint_seq}"
                    ),
                    checkpoint_seq=trusted.checkpoint_seq,
                )
            )
        if trusted.checkpoint_seq < len(checkpoints_snapshot):
            at_seq = checkpoints_snapshot[trusted.checkpoint_seq]
            if at_seq.checkpoint_hash != trusted.checkpoint_hash:
                issues.append(
                    VerificationIssue(
                        code="EXTERNAL_CHECKPOINT_MISMATCH",
                        message=(
                            f"Checkpoint at seq={trusted.checkpoint_seq} does not "
                            f"match trusted checkpoint hash"
                        ),
                        checkpoint_seq=trusted.checkpoint_seq,
                    )
                )

    def verify_or_raise(
        self,
        key_service: KeyService | None = None,
        *,
        trusted_checkpoint: LedgerCheckpoint | None = None,
        expected_entry_key: ExpectedEntryKeyFn | None = None,
        expected_checkpoint_key: str | set[str] | frozenset[str] | None = None,
    ) -> VerificationResult:
        """Verify the ledger and raise ``LedgerVerificationError`` if invalid."""
        result = self.verify(
            key_service=key_service,
            trusted_checkpoint=trusted_checkpoint,
            expected_entry_key=expected_entry_key,
            expected_checkpoint_key=expected_checkpoint_key,
        )
        if not result.valid:
            raise LedgerVerificationError(result)
        return result
