"""The one-time setup code that lets someone take over the unclaimed household.

On a standalone install the entrypoint creates a household before anyone has an
account (auth.claim_synthetic_household). Whoever registers into it becomes
instance administrator and gets whatever it already holds, so that registration
needs a code only the operator can read: generated once, kept in
``<DATA_DIR>/.setup_code`` (0600) and printed to the container's output at
startup. Using it
deletes it.

The code is permission only. Which of two registrations wins is decided by the
database, because two containers sharing one Postgres have a code each.

Modelled on HomeHoard's module of the same name.
"""
from __future__ import annotations

import glob
import hashlib
import hmac
import os
import secrets

from flask import current_app

FILENAME = ".setup_code"
# No 0/O, 1/I/L: read off a log and typed by hand. 16 of 31 symbols ≈ 79 bits.
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_LENGTH = 16


def path() -> str:
    return os.path.join(current_app.config["DATA_DIR"], FILENAME)


def _normalise(code: str) -> str:
    return "".join(c for c in code.upper() if c.isalnum())


def _read() -> str:
    try:
        with open(path(), encoding="utf-8") as fh:
            return _normalise(fh.read())
    except OSError:
        return ""


def tidy() -> None:
    """At startup: remove codes a crash left mid-registration (nothing accepts
    them), and make the current one private again."""
    for dead in glob.glob(glob.escape(path()) + ".*.claimed"):
        discard(dead)
    try:
        os.chmod(path(), 0o600)
    except OSError:
        pass  # no code yet, or a mount without permissions


def ensure() -> str:
    """The current code, as shown to people; generated the first time. Raises
    OSError if it cannot be stored. Startup calls this under the schema lock, so
    two workers cannot each write one."""
    code = _read()
    if not code:
        code = "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))
        # O_EXCL and the mode at creation: never briefly world-readable. An empty
        # leftover (a crash mid-write) would otherwise block every later start.
        discard()
        fd = os.open(path(), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(code + "\n")
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def matches(supplied) -> bool:
    """Constant-time comparison (of digests, so the length isn't timed either).
    Spaces, dashes and case don't matter. False when there is no code."""
    expected = _read()
    if not expected or not isinstance(supplied, str):
        return False
    return hmac.compare_digest(
        hashlib.sha256(_normalise(supplied).encode()).digest(),
        hashlib.sha256(expected.encode()).digest())


def take() -> str | None:
    """Take the code for one registration, by atomic rename; None if another
    request just did, OSError if the data dir refuses. Then discard(taken) once committed, or release(taken)."""
    taken = f"{path()}.{secrets.token_hex(6)}.claimed"
    try:
        os.rename(path(), taken)
    except FileNotFoundError:
        return None
    return taken


def release(taken: str) -> None:
    try:
        os.rename(taken, path())
    except OSError:
        pass  # the next start makes a new code


def discard(taken: str | None = None) -> None:
    try:
        os.unlink(taken or path())
    except OSError:
        pass
