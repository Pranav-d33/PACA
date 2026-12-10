"""Ed25519 key management and canonical JSON signing service for PACA.

Private signing keys are held exclusively inside ``KeyService`` and are never
returned or serialized by any method, ensuring untrusted agents cannot access
key material. Public verify keys may be exported for offline verification.
"""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Mapping

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

SIGNATURE_PREFIX = "ed25519:"
PUBLIC_KEY_PREFIX = "ed25519-pk:"


class KeyServiceError(RuntimeError):
    """Base exception for key service operations."""


class UnknownKeyError(KeyServiceError, KeyError):
    """Raised when a requested key_id is not registered."""


class SigningKeyUnavailableError(KeyServiceError):
    """Raised when signing is requested for a verify-only key."""


def canonical_json(obj: Any) -> str:
    """Serialize *obj* to canonical JSON (sorted keys, compact separators)."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def canonical_bytes(obj: Any) -> bytes:
    """Encode canonical JSON of *obj* as UTF-8 bytes."""
    return canonical_json(obj).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    """Return lowercase hex SHA-256 digest of *data*."""
    return hashlib.sha256(data).hexdigest()


def _parse_public_key(public_key: str | bytes) -> VerifyKey:
    if isinstance(public_key, bytes):
        raw = public_key
    elif isinstance(public_key, str):
        token = public_key.strip()
        if token.startswith(PUBLIC_KEY_PREFIX):
            token = token[len(PUBLIC_KEY_PREFIX) :]
        try:
            raw = bytes.fromhex(token)
        except ValueError as exc:
            raise ValueError("Invalid hex public key format") from exc
    else:
        raise TypeError(f"Expected str or bytes for public_key, got {type(public_key).__name__}")

    if len(raw) != 32:
        raise ValueError(f"Ed25519 public key must be 32 bytes, got {len(raw)}")
    return VerifyKey(raw)


def _format_public_key(verify_key: VerifyKey) -> str:
    return f"{PUBLIC_KEY_PREFIX}{bytes(verify_key).hex()}"


class KeyService:
    """Trusted Ed25519 key registry and sign/verify service.

    Private ``SigningKey`` objects stay encapsulated inside this service and
    are never exposed through any public method or representation.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._signing_keys: dict[str, SigningKey] = {}
        self._verify_keys: dict[str, VerifyKey] = {}

    def __repr__(self) -> str:
        with self._lock:
            return f"<KeyService keys={len(self._verify_keys)}>"

    def generate_key(self, key_id: str, *, overwrite: bool = False) -> str:
        """Generate a new Ed25519 keypair for *key_id* and return its public key."""
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be a non-empty string")
        with self._lock:
            if not overwrite and key_id in self._verify_keys:
                raise ValueError(f"Key already exists: {key_id!r}")
            signing_key = SigningKey.generate()
            verify_key = signing_key.verify_key
            self._signing_keys[key_id] = signing_key
            self._verify_keys[key_id] = verify_key
            return _format_public_key(verify_key)

    def ensure_key(self, key_id: str) -> str:
        """Return existing public key for *key_id*, generating a keypair if absent."""
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be a non-empty string")
        with self._lock:
            if key_id in self._verify_keys:
                return _format_public_key(self._verify_keys[key_id])
            return self.generate_key(key_id)

    def register_public_key(
        self,
        key_id: str,
        public_key: str | bytes,
        *,
        overwrite: bool = False,
    ) -> str:
        """Register an external Ed25519 public key (verify-only, no signing key)."""
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be a non-empty string")
        verify_key = _parse_public_key(public_key)
        with self._lock:
            if not overwrite and key_id in self._verify_keys:
                raise ValueError(f"Key already exists: {key_id!r}")
            self._signing_keys.pop(key_id, None)
            self._verify_keys[key_id] = verify_key
            return _format_public_key(verify_key)

    def has_key(self, key_id: str) -> bool:
        """Return True if a public verify key is registered for *key_id*."""
        with self._lock:
            return key_id in self._verify_keys

    def can_sign(self, key_id: str) -> bool:
        """Return True if a private signing key is held for *key_id*."""
        with self._lock:
            return key_id in self._signing_keys

    def list_key_ids(self) -> list[str]:
        """Return sorted list of registered key identifiers."""
        with self._lock:
            return sorted(self._verify_keys.keys())

    def get_public_key(self, key_id: str) -> str:
        """Return the formatted Ed25519 public key for *key_id*."""
        with self._lock:
            verify_key = self._verify_keys.get(key_id)
            if verify_key is None:
                raise UnknownKeyError(f"Unknown key_id: {key_id!r}")
            return _format_public_key(verify_key)

    def export_public_keys(self) -> dict[str, str]:
        """Export a mapping of ``key_id -> public_key`` (never private keys)."""
        with self._lock:
            return {
                key_id: _format_public_key(verify_key)
                for key_id, verify_key in sorted(self._verify_keys.items())
            }

    def import_public_keys(
        self,
        public_keys: Mapping[str, str | bytes],
        *,
        overwrite: bool = False,
    ) -> None:
        """Import verify-only public keys from a mapping."""
        with self._lock:
            for key_id, pub in public_keys.items():
                self.register_public_key(key_id, pub, overwrite=overwrite)

    def sign(self, key_id: str, message: bytes) -> str:
        """Sign *message* bytes with *key_id* and return ``ed25519:<hex>``."""
        if not isinstance(message, (bytes, bytearray)):
            raise TypeError(f"message must be bytes, got {type(message).__name__}")
        with self._lock:
            if key_id not in self._verify_keys:
                raise UnknownKeyError(f"Unknown key_id: {key_id!r}")
            signing_key = self._signing_keys.get(key_id)
            if signing_key is None:
                raise SigningKeyUnavailableError(
                    f"No signing key available for verify-only key_id: {key_id!r}"
                )
            signature = signing_key.sign(bytes(message)).signature
            return f"{SIGNATURE_PREFIX}{signature.hex()}"

    def sign_canonical(self, key_id: str, payload: Any) -> str:
        """Sign the canonical JSON representation of *payload*."""
        return self.sign(key_id, canonical_bytes(payload))

    def verify(self, key_id: str, message: bytes, signature: str) -> bool:
        """Verify an ``ed25519:<hex>`` signature against *key_id* and *message*."""
        if not isinstance(message, (bytes, bytearray)):
            return False
        if not isinstance(signature, str) or not signature.startswith(SIGNATURE_PREFIX):
            return False
        hex_sig = signature[len(SIGNATURE_PREFIX) :]
        if len(hex_sig) != 128:
            return False
        try:
            sig_bytes = bytes.fromhex(hex_sig)
        except ValueError:
            return False

        with self._lock:
            verify_key = self._verify_keys.get(key_id)
        if verify_key is None:
            return False

        try:
            verify_key.verify(bytes(message), sig_bytes)
            return True
        except BadSignatureError:
            return False

    def verify_canonical(self, key_id: str, payload: Any, signature: str) -> bool:
        """Verify *signature* against the canonical JSON bytes of *payload*."""
        try:
            data = canonical_bytes(payload)
        except (TypeError, ValueError):
            return False
        return self.verify(key_id, data, signature)
