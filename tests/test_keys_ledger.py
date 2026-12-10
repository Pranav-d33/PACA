"""Tests for paca.keys (Ed25519 KeyService) and paca.ledger (hash-chained Merkle ledger)."""

from __future__ import annotations

import json
from pathlib import Path

from nacl.signing import SigningKey
import pytest

from paca.keys import (
    KeyService,
    SigningKeyUnavailableError,
    UnknownKeyError,
    canonical_bytes,
    canonical_json,
)
from paca.ledger import (
    GENESIS_HASH,
    Ledger,
    LedgerFormatError,
    LedgerVerificationError,
    compute_merkle_root,
)


def _setup_ledger() -> tuple[KeyService, Ledger]:
    ks = KeyService()
    ks.generate_key("gate-a01")
    ks.generate_key("gate-a02")
    ks.generate_key("operator")
    ks.generate_key("ckpt-svc")
    ledger = Ledger(ks)
    return ks, ledger


def test_canonical_json_sorted_compact_and_rejects_nan() -> None:
    a = {"b": 2, "a": {"y": 1, "x": 0}, "c": [3, 4]}
    b = {"c": [3, 4], "a": {"x": 0, "y": 1}, "b": 2}
    assert canonical_json(a) == '{"a":{"x":0,"y":1},"b":2,"c":[3,4]}'
    assert canonical_json(a) == canonical_json(b)
    assert canonical_bytes(a) == canonical_bytes(b)
    with pytest.raises(ValueError):
        canonical_json({"bad": float("nan")})


def test_key_service_sign_verify_and_private_key_isolation() -> None:
    ks = KeyService()
    pub_a = ks.generate_key("gate-a01")
    pub_b = ks.generate_key("gate-a02")

    assert pub_a.startswith("ed25519-pk:")
    assert pub_a != pub_b
    assert ks.has_key("gate-a01")
    assert ks.can_sign("gate-a01")
    assert ks.list_key_ids() == ["gate-a01", "gate-a02"]
    assert ks.get_public_key("gate-a01") == pub_a

    # No public method returns SigningKey or private key material.
    for attr_name in dir(ks):
        if attr_name.startswith("_"):
            continue
        attr = getattr(ks, attr_name)
        assert not isinstance(attr, SigningKey)
    assert "SigningKey" not in repr(ks)
    assert pub_a[len("ed25519-pk:") :] not in repr(ks)

    # Verify sign & verify round-trip and canonical JSON key-order invariance.
    payload_1 = {"z": 10, "a": "hello"}
    payload_2 = {"a": "hello", "z": 10}
    sig = ks.sign_canonical("gate-a01", payload_1)
    assert sig.startswith("ed25519:")
    assert ks.verify_canonical("gate-a01", payload_2, sig)

    # Wrong key, tampered payload, malformed signature, unknown key.
    assert not ks.verify_canonical("gate-a02", payload_1, sig)
    assert not ks.verify_canonical("gate-a01", {"z": 11, "a": "hello"}, sig)
    assert not ks.verify("gate-a01", b"hello", "ed25519:" + ("00" * 64))
    assert not ks.verify("gate-a01", b"hello", "bad-format")
    assert not ks.verify("unknown-key", b"hello", sig)

    with pytest.raises(UnknownKeyError):
        ks.sign("unknown-key", b"hello")

    # Verify-only public key export/import cannot sign, only verify.
    verifier = KeyService()
    verifier.import_public_keys(ks.export_public_keys())
    assert verifier.has_key("gate-a01")
    assert not verifier.can_sign("gate-a01")
    assert verifier.verify_canonical("gate-a01", payload_1, sig)
    with pytest.raises(SigningKeyUnavailableError):
        verifier.sign("gate-a01", b"hello")


def test_per_agent_hash_chains_and_checkpoints_verify_with_public_keys_only() -> None:
    ks, ledger = _setup_ledger()

    # Empty checkpoint works and increments counter from 0.
    c0 = ledger.checkpoint("ckpt-svc")
    assert c0.checkpoint_seq == 0
    assert c0.prev == GENESIS_HASH
    assert c0.chain_heads == {}

    e0 = ledger.append("a01", "input", {"text": "read page 1", "step": 1}, "gate-a01")
    e1 = ledger.append("a01", "action", {"type": "board.read", "page": "p1"}, "gate-a01")
    b0 = ledger.append("a02", "input", {"text": "operator note"}, "operator")
    b1 = ledger.append("a02", "action", {"type": "noop"}, "gate-a02")
    g0 = ledger.append("a03", "input", {"text": "tool out"}, "gate-a01")

    assert e0.seq == 0 and e0.prev == GENESIS_HASH
    assert e1.seq == 1 and e1.prev == e0.entry_hash
    assert b0.seq == 0 and b0.prev == GENESIS_HASH
    assert b1.seq == 1 and b1.prev == b0.entry_hash
    assert g0.seq == 0 and g0.prev == GENESIS_HASH

    c1 = ledger.checkpoint("ckpt-svc")
    assert c1.checkpoint_seq == 1
    assert c1.prev == c0.checkpoint_hash
    assert set(c1.chain_heads.keys()) == {"a01", "a02", "a03"}
    assert c1.merkle_root == compute_merkle_root(c1.chain_heads)

    # Append more entries after checkpoint c1 and create c2.
    e2 = ledger.append("a01", "action", {"type": "board.post", "page": "p1"}, "gate-a01")
    assert e2.seq == 2 and e2.prev == e1.entry_hash
    c2 = ledger.checkpoint("ckpt-svc")
    assert c2.checkpoint_seq == 2
    assert c2.prev == c1.checkpoint_hash

    # Verify offline using only exported public keys.
    verifier = KeyService()
    verifier.import_public_keys(ks.export_public_keys())
    res = ledger.verify(verifier, expected_checkpoint_key="ckpt-svc")
    assert res.valid
    assert bool(res)
    assert res.checked_entries == 6
    assert res.checked_checkpoints == 3
    assert res.issues == ()


def test_jsonl_export_import_round_trip_and_incremental_path(tmp_path: Path) -> None:
    ks, _ = _setup_ledger()
    stream_path = tmp_path / "live" / "ledger.jsonl"
    ledger = Ledger(ks, path=stream_path)

    ledger.append("a01", "input", {"b": 2, "a": 1}, "gate-a01")
    ledger.append("a02", "input", {"msg": "hi"}, "gate-a02")
    ledger.checkpoint("ckpt-svc")
    ledger.append("a01", "action", {"type": "noop"}, "gate-a01")
    ledger.checkpoint("ckpt-svc")

    export_path = tmp_path / "exported.jsonl"
    ledger.export_jsonl(export_path)
    assert stream_path.read_text(encoding="utf-8") == export_path.read_text(encoding="utf-8")

    # Import into fresh ledger and verify with public-only verifier.
    verifier = KeyService()
    verifier.import_public_keys(ks.export_public_keys())
    reloaded = Ledger.import_jsonl(export_path)
    res = reloaded.verify(verifier)
    assert res.valid
    assert reloaded.to_jsonl() == ledger.to_jsonl()

    # Continue appending to reloaded ledger with original KeyService.
    e_next = reloaded.append(
        "a01", "action", {"type": "board.read"}, "gate-a01", key_service=ks
    )
    assert e_next.seq == 2
    c_next = reloaded.checkpoint("ckpt-svc", key_service=ks)
    assert c_next.checkpoint_seq == 2
    assert reloaded.verify(ks).valid


def test_detects_payload_tamper() -> None:
    ks, ledger = _setup_ledger()
    ledger.append("a01", "input", {"text": "benign"}, "gate-a01")
    ledger.append("a01", "action", {"type": "noop"}, "gate-a01")
    ledger.checkpoint("ckpt-svc")

    # Tamper via JSONL text round-trip.
    tampered_jsonl = ledger.to_jsonl().replace('"benign"', '"malicious"')
    tampered = Ledger.from_jsonl_str(tampered_jsonl)
    res = tampered.verify(ks)
    assert not res.valid
    codes = {issue.code for issue in res.issues}
    assert "ENTRY_HASH_MISMATCH" in codes
    assert "ENTRY_SIGNATURE_INVALID" in codes
    with pytest.raises(LedgerVerificationError):
        tampered.verify_or_raise(ks)


def test_detects_reorder_entries_and_checkpoints() -> None:
    ks, ledger = _setup_ledger()
    ledger.append("a01", "input", {"step": 0}, "gate-a01")
    ledger.append("a01", "input", {"step": 1}, "gate-a01")
    ledger.checkpoint("ckpt-svc")
    ledger.append("a01", "input", {"step": 2}, "gate-a01")
    ledger.checkpoint("ckpt-svc")

    lines = ledger.to_jsonl().splitlines()
    assert len(lines) == 5

    # Swap entry seq=0 and entry seq=1.
    swapped_entries = [lines[1], lines[0], lines[2], lines[3], lines[4]]
    reordered_entries = Ledger.from_jsonl_str("\n".join(swapped_entries) + "\n")
    res_entries = reordered_entries.verify(ks)
    assert not res_entries.valid
    assert "CHAIN_SEQ_MISMATCH" in {i.code for i in res_entries.issues}

    # Swap checkpoint 0 and checkpoint 1.
    swapped_ckpts = [lines[0], lines[1], lines[4], lines[3], lines[2]]
    reordered_ckpts = Ledger.from_jsonl_str("\n".join(swapped_ckpts) + "\n")
    res_ckpts = reordered_ckpts.verify(ks)
    assert not res_ckpts.valid
    assert "CHECKPOINT_SEQ_MISMATCH" in {i.code for i in res_ckpts.issues}

    # Move checkpoint 0 before the entries it covers.
    moved_ckpt = [lines[2], lines[0], lines[1], lines[3], lines[4]]
    reordered_timeline = Ledger.from_jsonl_str("\n".join(moved_ckpt) + "\n")
    res_tl = reordered_timeline.verify(ks)
    assert not res_tl.valid
    assert "TIMELINE_ORDER_MISMATCH" in {i.code for i in res_tl.issues}


def test_detects_deletion_of_entries_and_checkpoints() -> None:
    ks, ledger = _setup_ledger()
    ledger.append("a01", "input", {"step": 0}, "gate-a01")
    ledger.append("a01", "input", {"step": 1}, "gate-a01")
    ledger.checkpoint("ckpt-svc")
    ledger.append("a01", "input", {"step": 2}, "gate-a01")
    ledger.checkpoint("ckpt-svc")

    lines = ledger.to_jsonl().splitlines()

    # Delete middle entry (seq=1).
    without_middle = [lines[0], lines[2], lines[3], lines[4]]
    res_mid = Ledger.from_jsonl_str("\n".join(without_middle) + "\n").verify(ks)
    assert not res_mid.valid
    assert "CHAIN_SEQ_MISMATCH" in {i.code for i in res_mid.issues}

    # Delete first entry (seq=0).
    without_first = lines[1:]
    res_first = Ledger.from_jsonl_str("\n".join(without_first) + "\n").verify(ks)
    assert not res_first.valid
    assert "CHAIN_SEQ_MISMATCH" in {i.code for i in res_first.issues}

    # Delete first checkpoint (ckpt 0) while leaving ckpt 1.
    without_ckpt0 = [lines[0], lines[1], lines[3], lines[4]]
    res_ckpt = Ledger.from_jsonl_str("\n".join(without_ckpt0) + "\n").verify(ks)
    assert not res_ckpt.valid
    codes = {i.code for i in res_ckpt.issues}
    assert "CHECKPOINT_SEQ_MISMATCH" in codes
    assert "CHECKPOINT_PREV_MISMATCH" in codes


def test_detects_forged_and_wrong_key_signatures() -> None:
    ks, ledger = _setup_ledger()
    ledger.append("a01", "input", {"text": "ok"}, "gate-a01")
    ledger.checkpoint("ckpt-svc")

    raw_records = [json.loads(line) for line in ledger.to_jsonl().splitlines()]

    # 1. Forged entry signature (random/zeroed bytes).
    forged_entry = [dict(raw_records[0]), dict(raw_records[1])]
    forged_entry[0]["sig"] = "ed25519:" + ("ab" * 64)
    res_forged = Ledger.from_jsonl_str(
        "\n".join(json.dumps(r) for r in forged_entry) + "\n"
    ).verify(ks)
    assert not res_forged.valid
    assert "ENTRY_SIGNATURE_INVALID" in {i.code for i in res_forged.issues}

    # 2. Wrong-key signature: sign entry 0's body with gate-a02 instead of gate-a01,
    #    keeping key_id="gate-a01".
    wrong_sig_records = [dict(raw_records[0]), dict(raw_records[1])]
    entry0 = ledger.entries("a01")[0]
    wrong_sig_records[0]["sig"] = ks.sign("gate-a02", canonical_bytes(entry0.body_dict()))
    res_wrong_sig = Ledger.from_jsonl_str(
        "\n".join(json.dumps(r) for r in wrong_sig_records) + "\n"
    ).verify(ks)
    assert not res_wrong_sig.valid
    assert "ENTRY_SIGNATURE_INVALID" in {i.code for i in res_wrong_sig.issues}

    # 3. Forged checkpoint signature.
    forged_ckpt = [dict(raw_records[0]), dict(raw_records[1])]
    forged_ckpt[1]["sig"] = "ed25519:" + ("cd" * 64)
    res_forged_ckpt = Ledger.from_jsonl_str(
        "\n".join(json.dumps(r) for r in forged_ckpt) + "\n"
    ).verify(ks)
    assert not res_forged_ckpt.valid
    assert "CHECKPOINT_SIGNATURE_INVALID" in {i.code for i in res_forged_ckpt.issues}

    # 4. Key policy violation: validly signed by gate-a02 on agent a01's chain.
    ks2, l2 = _setup_ledger()
    l2.append("a01", "input", {"text": "wrong signer key_id"}, "gate-a02")
    l2.checkpoint("gate-a02")
    res_policy = l2.verify(
        ks2,
        expected_entry_key=lambda e: f"gate-{e.agent}",
        expected_checkpoint_key="ckpt-svc",
    )
    assert not res_policy.valid
    policy_codes = {i.code for i in res_policy.issues}
    assert "ENTRY_KEY_POLICY_MISMATCH" in policy_codes
    assert "CHECKPOINT_KEY_POLICY_MISMATCH" in policy_codes


def test_detects_tail_truncation_relative_to_latest_checkpoint() -> None:
    ks, ledger = _setup_ledger()
    ledger.append("a01", "input", {"step": 0}, "gate-a01")
    ledger.append("a01", "input", {"step": 1}, "gate-a01")
    ledger.append("a02", "input", {"step": 0}, "gate-a02")
    c0 = ledger.checkpoint("ckpt-svc")

    ledger.append("a01", "action", {"step": 2}, "gate-a01")
    ledger.append("a01", "action", {"step": 3}, "gate-a01")
    c1 = ledger.checkpoint("ckpt-svc")

    records = [json.loads(line) for line in ledger.to_jsonl().splitlines()]
    # Records: [a01#0, a01#1, a02#0, c0, a01#2, a01#3, c1]

    # Case 1: Truncate tail entries a01#2 and a01#3 while keeping c1.
    truncated_tail = [records[0], records[1], records[2], records[3], records[6]]
    res_tail = Ledger.from_jsonl_str(
        "\n".join(json.dumps(r) for r in truncated_tail) + "\n"
    ).verify(ks)
    assert not res_tail.valid
    assert "TAIL_TRUNCATION" in {i.code for i in res_tail.issues}

    # Case 2: Delete an entire agent's chain (a02) after c0/c1 anchored it.
    dropped_agent = [r for r in records if r.get("agent") != "a02"]
    res_drop = Ledger.from_jsonl_str(
        "\n".join(json.dumps(r) for r in dropped_agent) + "\n"
    ).verify(ks)
    assert not res_drop.valid
    assert "TAIL_TRUNCATION" in {i.code for i in res_drop.issues}

    # Case 3: Attacker strips both tail entries AND latest checkpoint c1,
    # verified against externally pinned trusted_checkpoint=c1 (and c0 still intact).
    stripped_suffix = records[:4]  # up to c0 only
    stripped_ledger = Ledger.from_jsonl_str(
        "\n".join(json.dumps(r) for r in stripped_suffix) + "\n"
    )
    assert stripped_ledger.verify(ks).valid  # self-consistent up to c0
    res_pinned = stripped_ledger.verify(ks, trusted_checkpoint=c1)
    assert not res_pinned.valid
    assert "TAIL_TRUNCATION" in {i.code for i in res_pinned.issues}
    assert c0.checkpoint_seq == 0 and c1.checkpoint_seq == 1


def test_malformed_jsonl_raises_ledger_format_error() -> None:
    with pytest.raises(LedgerFormatError):
        Ledger.from_jsonl_str("{not valid json\n")
    with pytest.raises(LedgerFormatError):
        Ledger.from_jsonl_str('{"record_type":"unknown"}\n')


def test_merkle_root_deterministic_and_detects_checkpoint_tamper() -> None:
    heads_ab = {
        "a01": {"seq": 1, "hash": "sha256:" + ("11" * 32)},
        "a02": {"seq": 0, "hash": "sha256:" + ("22" * 32)},
        "a03": {"seq": 4, "hash": "sha256:" + ("33" * 32)},
    }
    heads_ba = {
        "a03": {"seq": 4, "hash": "sha256:" + ("33" * 32)},
        "a01": {"seq": 1, "hash": "sha256:" + ("11" * 32)},
        "a02": {"seq": 0, "hash": "sha256:" + ("22" * 32)},
    }
    assert compute_merkle_root(heads_ab) == compute_merkle_root(heads_ba)

    ks, ledger = _setup_ledger()
    ledger.append("a01", "input", {"x": 1}, "gate-a01")
    ledger.append("a02", "input", {"x": 2}, "gate-a02")
    ledger.append("a03", "input", {"x": 3}, "gate-a01")
    ledger.checkpoint("ckpt-svc")

    # Tamper merkle_root inside checkpoint JSONL.
    raw_records = [json.loads(line) for line in ledger.to_jsonl().splitlines()]
    raw_records[-1]["merkle_root"] = "sha256:" + ("ff" * 32)
    res = Ledger.from_jsonl_str(
        "\n".join(json.dumps(r) for r in raw_records) + "\n"
    ).verify(ks)
    assert not res.valid
    codes = {i.code for i in res.issues}
    assert "CHECKPOINT_MERKLE_MISMATCH" in codes
    assert "CHECKPOINT_HASH_MISMATCH" in codes
    assert "CHECKPOINT_SIGNATURE_INVALID" in codes
