"""Field encryption for bank account numbers (audit T3-4, SEC: AES-256 field encryption).

AES-256-GCM with the key in CRMS_BANK_KEY (32 random bytes, base64). The key never goes in the
database or in a database backup: keep a copy of it somewhere safe and separate. Without it the
numbers can't be read back.

Make a key once with:  python scripts/encrypt_bank_numbers.py --new-key
"""

import base64
import hashlib
import hmac
import os
import re
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

AAD = b"crms-bank-v1"
NUMBER_RE = re.compile(r"\d{8,20}")


class BankKeyMissing(RuntimeError):
    pass


def load_key(value: Optional[str] = None) -> bytes:
    value = value if value is not None else os.environ.get("CRMS_BANK_KEY", "")
    if not value.strip():
        raise BankKeyMissing("CRMS_BANK_KEY is not set")
    key = base64.urlsafe_b64decode(value.strip() + "=" * (-len(value.strip()) % 4))
    if len(key) != 32:
        raise BankKeyMissing("CRMS_BANK_KEY must be 32 bytes, base64")
    return key


def new_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def clean_number(raw: str) -> str:
    """Digits only; spaces and dashes typed by people are dropped. ValueError if it isn't a number."""
    number = re.sub(r"[\s-]", "", raw or "")
    if not NUMBER_RE.fullmatch(number):
        raise ValueError("An account number is 8 to 20 digits")
    return number


def encrypt(key: bytes, number: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, number.encode(), AAD)


def decrypt(key: bytes, blob: bytes) -> str:
    blob = bytes(blob)
    return AESGCM(key).decrypt(blob[:12], blob[12:], AAD).decode()


def lookup_hash(key: bytes, number: str) -> str:
    """Same number -> same hash, so shared accounts can be found without decrypting everything."""
    return hmac.new(key, b"acct:" + number.encode(), hashlib.sha256).hexdigest()


def sealed(key: bytes, number: str) -> tuple[bytes, str, str]:
    """(encrypted, last 4 digits, lookup hash) for one number."""
    return encrypt(key, number), number[-4:], lookup_hash(key, number)


def masked(last4: Optional[str]) -> Optional[str]:
    return f"****{last4}" if last4 else None


def encrypt_plaintext(conn, key: bytes) -> int:
    """Encrypt every plain-text number still in bank_accounts and empty the plain column.

    conn is a psycopg connection of the database owner; the caller commits. Returns rows changed."""
    rows = conn.execute(
        "SELECT account_id, current_number, proposed_number, current_number_enc IS NOT NULL FROM bank_accounts "
        "WHERE current_number IS NOT NULL OR proposed_number IS NOT NULL").fetchall()
    for account_id, current, proposed, has_encrypted in rows:
        sets, args = ["current_number = NULL", "proposed_number = NULL"], []
        if current and not has_encrypted:  # an encrypted number is newer (the Import Excel screen writes only that)
            enc, last4, digest = sealed(key, current)
            sets += ["current_number_enc = %s", "current_last4 = %s", "current_number_hash = %s"]
            args += [enc, last4, digest]
        if proposed:
            enc, last4, _ = sealed(key, proposed)
            sets += ["proposed_number_enc = %s", "proposed_last4 = %s"]
            args += [enc, last4]
        conn.execute(f"UPDATE bank_accounts SET {', '.join(sets)} WHERE account_id = %s", (*args, account_id))
    return len(rows)
