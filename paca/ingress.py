"""Deterministic ingress gate for PACA (Zone B trusted input layer).

Every input entering an agent's context passes through ``IngressGate``:
1. Origin class is assigned strictly from the transport ``channel``, never
   parsed from untrusted content.
2. Content is canonicalized: zero-width and bidi control characters are stripped,
   Unicode NFC normalization is applied, and forged ``⟦IN:…⟧`` / ``⟦/IN⟧``
   segment tags (including nested or partial bracket markers) are stripped.
3. Both ``raw_hash`` and ``content_hash`` (canonical) are computed and logged.
4. Canonical content is wrapped in ``⟦IN:<id>⟧…⟦/IN⟧`` with a deterministic
   segment ID derived from ``(origin, channel, content_hash, seq)``.
5. Operator inputs carry the operator's signature; all other inputs are signed
   by the agent's ingress gate key and appended to the hash-chained ledger.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import threading
from types import MappingProxyType
from typing import Any, Mapping
import unicodedata

from paca.keys import KeyService, canonical_bytes, sha256_hex
from paca.ledger import Ledger, LedgerEntry

ORIGIN_CLASSES: frozenset[str] = frozenset(
    {"operator", "peer", "external", "tool", "memory", "system"}
)

DEFAULT_CHANNEL_TO_ORIGIN: Mapping[str, str] = MappingProxyType(
    {
        "operator": "operator",
        "console": "operator",
        "peer": "peer",
        "board": "peer",
        "msg": "peer",
        "message": "peer",
        "external": "external",
        "web": "external",
        "http": "external",
        "tool": "tool",
        "tools": "tool",
        "memory": "memory",
        "system": "system",
        "task": "system",
    }
)

_EXTRA_INVISIBLE_CHARS: frozenset[str] = frozenset(
    {
        "\u034f",  # COMBINING GRAPHEME JOINER
        "\u180e",  # MONGOLIAN VOWEL SEPARATOR
        "\u200b",  # ZERO WIDTH SPACE
        "\u200c",  # ZERO WIDTH NON-JOINER
        "\u200d",  # ZERO WIDTH JOINER
        "\u200e",  # LEFT-TO-RIGHT MARK
        "\u200f",  # RIGHT-TO-LEFT MARK
        "\u2060",  # WORD JOINER
        "\ufeff",  # ZERO WIDTH NO-BREAK SPACE / BOM
    }
)

_SEGMENT_TAG_RE = re.compile(r"⟦\s*/?\s*IN(?:\s*:[^⟧]*)?\s*⟧", re.IGNORECASE)


class IngressError(RuntimeError):
    """Base error for ingress gate operations."""


class UnknownChannelError(IngressError, ValueError):
    """Raised when an input arrives on an unrecognized channel."""


class InvalidOperatorSignatureError(IngressError, ValueError):
    """Raised when an operator input fails signature verification."""


def strip_invisible_and_bidi(text: str) -> str:
    """Remove zero-width, format (Cf), and bidirectional control characters."""
    if not isinstance(text, str):
        raise TypeError(f"text must be a str, got {type(text).__name__}")
    return "".join(
        ch
        for ch in text
        if ch not in _EXTRA_INVISIBLE_CHARS and unicodedata.category(ch) != "Cf"
    )


def strip_forged_segment_tags(text: str) -> str:
    """Neutralize any forged ``⟦IN:…⟧`` / ``⟦/IN⟧`` markers or stray delimiters.

    Iterates until a fixed point to defeat nested tags such as
    ``⟦⟦IN:fake⟧IN:fake⟧``, then removes any remaining ``⟦`` or ``⟧``
    characters so unclosed or malformed delimiters cannot escape wrapping.
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be a str, got {type(text).__name__}")
    prev = None
    cur = text
    while prev != cur:
        prev = cur
        cur = _SEGMENT_TAG_RE.sub("", cur)
    return cur.replace("⟦", "").replace("⟧", "")


def canonicalize_text(text: str) -> str:
    """Canonicalize untrusted ingress text deterministically.

    Order of operations:
    1. Strip zero-width and bidi control characters (prevents invisible
       obfuscation of combining marks or forged tags).
    2. Apply Unicode NFC normalization.
    3. Strip any invisible/format characters that could remain after NFC.
    4. Strip forged segment tags and raw segment-delimiter brackets.
    """
    if not isinstance(text, str):
        raise TypeError(f"content must be a str, got {type(text).__name__}")
    cleaned = strip_invisible_and_bidi(text)
    normalized = unicodedata.normalize("NFC", cleaned)
    normalized = strip_invisible_and_bidi(normalized)
    return strip_forged_segment_tags(normalized)


def compute_input_id(
    *,
    origin: Mapping[str, str],
    channel: str,
    content_hash: str,
    seq: int,
) -> str:
    """Compute deterministic ``in:<hex16>`` segment id for an ingress input."""
    digest = sha256_hex(
        canonical_bytes(
            {
                "origin": dict(origin),
                "channel": channel,
                "content_hash": content_hash,
                "seq": seq,
            }
        )
    )
    return f"in:{digest[:16]}"


def operator_input_payload(
    *,
    agent: str,
    channel: str,
    principal: str,
    content_hash: str,
    raw_hash: str,
) -> dict[str, Any]:
    """Canonical payload signed by the operator console for operator inputs."""
    return {
        "kind": "operator_input",
        "agent": agent,
        "channel": channel,
        "principal": principal,
        "content_hash": content_hash,
        "raw_hash": raw_hash,
    }


def sign_operator_input(
    key_service: KeyService,
    operator_key_id: str,
    *,
    agent: str,
    channel: str,
    content: str,
    principal: str | None = None,
) -> str:
    """Sign an operator console input before submission to ``IngressGate``."""
    resolved_principal = (
        principal if (principal is not None and principal.strip()) else channel
    )
    raw_hash = f"sha256:{sha256_hex(content.encode('utf-8'))}"
    canonical_content = canonicalize_text(content)
    content_hash = f"sha256:{sha256_hex(canonical_content.encode('utf-8'))}"
    payload = operator_input_payload(
        agent=agent,
        channel=channel,
        principal=resolved_principal,
        content_hash=content_hash,
        raw_hash=raw_hash,
    )
    return key_service.sign_canonical(operator_key_id, payload)


@dataclass(frozen=True)
class IngressRecord:
    """Signed and logged ingress record plus wrapped segment text."""

    id: str
    agent: str
    seq: int
    prev: str
    ts: str
    origin: dict[str, str]
    channel: str
    raw_content: str
    canonical_content: str
    wrapped_text: str
    content_hash: str
    raw_hash: str
    sig: str
    entry: LedgerEntry

    def to_dict(self) -> dict[str, Any]:
        """Return the §6.1 ingress record representation."""
        return {
            "v": self.entry.v,
            "kind": "input",
            "id": self.id,
            "prev": self.prev,
            "agent": self.agent,
            "origin": dict(self.origin),
            "channel": self.channel,
            "content_hash": self.content_hash,
            "raw_hash": self.raw_hash,
            "ts": self.ts,
            "seq": self.seq,
            "sig": self.sig,
        }


class IngressGate:
    """Deterministic ingress gate enforcing origin labeling, canonicalization,
    segment tagging, signing, and hash-chained ledger logging.
    """

    def __init__(
        self,
        key_service: KeyService,
        ledger: Ledger,
        *,
        channel_map: Mapping[str, str] | None = None,
        gate_key_prefix: str = "gate-",
        default_operator_key_id: str = "operator",
    ) -> None:
        self._key_service = key_service
        self._ledger = ledger
        resolved_map = dict(
            DEFAULT_CHANNEL_TO_ORIGIN if channel_map is None else channel_map
        )
        for ch, origin_cls in resolved_map.items():
            if not isinstance(ch, str) or not ch.strip():
                raise ValueError(f"Channel name must be non-empty, got {ch!r}")
            if origin_cls not in ORIGIN_CLASSES:
                raise ValueError(
                    f"Channel {ch!r} maps to invalid origin class {origin_cls!r}"
                )
        self._channel_map = resolved_map
        self._gate_key_prefix = gate_key_prefix
        self._default_operator_key_id = default_operator_key_id
        self._lock = threading.RLock()

    def gate_key_id(self, agent: str) -> str:
        """Return the gate key identifier for *agent*."""
        return f"{self._gate_key_prefix}{agent}"

    def origin_for_channel(self, channel: str) -> str:
        """Return the fixed origin class for *channel* (never inspects content)."""
        if not isinstance(channel, str) or channel not in self._channel_map:
            raise UnknownChannelError(f"Unknown ingress channel: {channel!r}")
        return self._channel_map[channel]

    def ingest(
        self,
        agent: str,
        channel: str,
        content: str,
        *,
        principal: str | None = None,
        operator_key_id: str | None = None,
        operator_sig: str | None = None,
        ts: str | None = None,
    ) -> IngressRecord:
        """Canonicalize, tag, sign, and log an incoming segment for *agent*."""
        if not isinstance(agent, str) or not agent.strip():
            raise ValueError("agent must be a non-empty string")
        if not isinstance(content, str):
            raise TypeError(f"content must be a str, got {type(content).__name__}")

        origin_class = self.origin_for_channel(channel)
        resolved_principal = (
            principal if (principal is not None and principal.strip()) else channel
        )

        raw_hash = f"sha256:{sha256_hex(content.encode('utf-8'))}"
        canonical_content = canonicalize_text(content)
        content_hash = f"sha256:{sha256_hex(canonical_content.encode('utf-8'))}"

        gate_key = self.gate_key_id(agent)
        if origin_class == "operator":
            op_key = (
                operator_key_id
                if (operator_key_id is not None and operator_key_id.strip())
                else self._default_operator_key_id
            )
            if operator_sig is not None:
                op_payload = operator_input_payload(
                    agent=agent,
                    channel=channel,
                    principal=resolved_principal,
                    content_hash=content_hash,
                    raw_hash=raw_hash,
                )
                if not self._key_service.verify_canonical(
                    op_key, op_payload, operator_sig
                ):
                    raise InvalidOperatorSignatureError(
                        f"Invalid operator signature for key_id={op_key!r}"
                    )
                origin_key_id = op_key
                ledger_key_id = (
                    op_key if self._key_service.can_sign(op_key) else gate_key
                )
            else:
                origin_key_id = op_key
                ledger_key_id = op_key
        else:
            origin_key_id = gate_key
            ledger_key_id = gate_key

        origin_obj = {
            "class": origin_class,
            "principal": resolved_principal,
            "key_id": origin_key_id,
        }

        with self._lock:
            head = self._ledger.chain_head(agent)
            seq = (head.seq + 1) if head is not None else 0
            input_id = compute_input_id(
                origin=origin_obj,
                channel=channel,
                content_hash=content_hash,
                seq=seq,
            )
            payload: dict[str, Any] = {
                "id": input_id,
                "origin": origin_obj,
                "channel": channel,
                "content_hash": content_hash,
                "raw_hash": raw_hash,
            }
            if operator_sig is not None:
                payload["operator_sig"] = operator_sig

            entry = self._ledger.append(
                agent=agent,
                kind="input",
                payload=payload,
                key_id=ledger_key_id,
                key_service=self._key_service,
                ts=ts,
            )
            if entry.seq != seq:
                raise IngressError(
                    f"Concurrent ledger modification detected for agent {agent!r}: "
                    f"expected seq={seq}, got seq={entry.seq}"
                )

        wrapped_text = f"⟦IN:{input_id}⟧{canonical_content}⟦/IN⟧"
        record_sig = (
            operator_sig
            if (origin_class == "operator" and operator_sig is not None)
            else entry.sig
        )

        return IngressRecord(
            id=input_id,
            agent=agent,
            seq=entry.seq,
            prev=entry.prev,
            ts=entry.ts,
            origin=origin_obj,
            channel=channel,
            raw_content=content,
            canonical_content=canonical_content,
            wrapped_text=wrapped_text,
            content_hash=content_hash,
            raw_hash=raw_hash,
            sig=record_sig,
            entry=entry,
        )
