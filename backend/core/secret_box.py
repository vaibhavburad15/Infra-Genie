"""Symmetric encryption for secrets kept in the database (GitHub tokens).

The key is derived from SECRET_KEY, so rotating SECRET_KEY makes stored
secrets unreadable: users then reconnect GitHub. Values are Fernet tokens
(AES-128-CBC + HMAC-SHA256), so tampering is detected on decrypt.
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from core.config import settings


def _fernet() -> Fernet:
    digest = hashlib.sha256(b"infragenie-secret-box:" + settings.secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    """Raises ValueError when the value cannot be decrypted (key rotated or tampered)."""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("Stored secret can no longer be decrypted") from exc
