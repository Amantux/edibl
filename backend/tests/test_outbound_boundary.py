"""CI structural gate: outbound httpx clients must be built from a ResolvedTarget.

Source-structure check, not a runtime guard: it walks the backend production tree
(``backend/app`` plus ``backend/edibl_mcp.py``) with the ``ast`` module and fails if
any module reaches for an httpx client (``httpx.Client`` / ``httpx.get`` /
``httpx.post`` ...) without resolving + guarding first through the single producer
``app.services.outbound.resolve_and_guard`` (backed by ``client_for``).

The runtime half lives in the guard itself; this test is the CI tripwire that keeps
new call sites honest. It runs in the normal pytest suite (``backend/tests``).
"""
from __future__ import annotations

import ast
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]

# Production outbound surfaces. Tests are deliberately out of scope here — they
# inject transports / monkeypatch the client, they are not outbound call sites.
_PRODUCTION_ROOTS = (BACKEND_ROOT / "app", BACKEND_ROOT / "edibl_mcp.py")
_SKIPPED_DIR_NAMES = frozenset({"tests", "migrations", "__pycache__"})

# The known outbound modules: each must resolve through the guarded producer.
_OUTBOUND_MODULE_FILES = (
    "app/services/outbound.py",
    "app/services/food_lookup.py",
    "app/services/assistant.py",
    "app/services/integrations.py",
    "app/services/barcode.py",
    "app/services/ha.py",
    "app/services/enrich.py",
    "edibl_mcp.py",
)

_GUARD_IDENTIFIERS = frozenset(
    {"resolve_and_guard", "ResolvedTarget", "client_for", "OutboundRefused"}
)


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _production_trees():
    for root in _PRODUCTION_ROOTS:
        candidates = [root] if root.is_file() else sorted(root.rglob("*.py"))
        for path in candidates:
            if any(part in _SKIPPED_DIR_NAMES for part in path.parts):
                continue
            yield path, _parse(path)


def _uses_httpx(tree: ast.Module) -> bool:
    """True when the module makes an httpx call (client construction or request).

    Non-call mentions — ``except httpx.HTTPError``, an ``httpx.SyncByteStream``
    base class, docstrings — do not count: the gate is about connecting, and a
    module that only handles errors from a client built elsewhere opens no
    connection of its own.
    """
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "httpx"):
            return True
    return False


def _references_guard(tree: ast.Module) -> bool:
    seen: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id in _GUARD_IDENTIFIERS:
                seen.add(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in _GUARD_IDENTIFIERS:
            seen.add(node.attr)
    return bool(seen)


def _httpx_calls(tree: ast.Module) -> list[tuple[str, ast.Call]]:
    calls: list[tuple[str, ast.Call]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "httpx"
        ):
            calls.append((func.attr, node))
        elif isinstance(func, ast.Name) and func.id == "httpx":
            calls.append((func.id, node))
    return calls


def _is_raw_url(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and bool(node.value)
    # A bare (URL-typed) variable — where does it come from? Not through the guard.
    if isinstance(node, ast.Name):
        return True
    return False


def _takes_raw_url(call: ast.Call) -> bool:
    for arg in call.args:
        if _is_raw_url(arg):
            return True
    for kw in call.keywords:
        if kw.arg == "base_url" and _is_raw_url(kw.value):
            return True
    return False


def test_no_httpx_client_without_resolved_target():
    offenders: list[str] = []
    for path, tree in _production_trees():
        if not _uses_httpx(tree):
            continue
        if _references_guard(tree):
            continue
        offenders.append(f"{path}: uses httpx but never resolves through resolve_and_guard")
    assert not offenders, (
        "Outbound call sites must resolve + guard before any httpx client exists:\n"
        + "\n".join(offenders)
    )


def test_httpx_calls_receive_resolved_targets():
    offenders: list[str] = []
    for path, tree in _production_trees():
        for attr, call in _httpx_calls(tree):
            if _takes_raw_url(call):
                offenders.append(f"{path}: httpx.{attr}() called with a raw/unresolved URL")
    assert not offenders, (
        "httpx clients must be built from a ResolvedTarget "
        "(via resolve_and_guard -> client_for):\n"
        + "\n".join(offenders)
    )


def test_known_outbound_modules_resolve_through_guard():
    missing: list[str] = []
    for rel in _OUTBOUND_MODULE_FILES:
        path = BACKEND_ROOT / rel
        if not path.is_file():
            missing.append(f"{rel}: file is missing")
            continue
        if not _references_guard(_parse(path)):
            missing.append(f"{rel}: does not reference resolve_and_guard/ResolvedTarget")
    assert not missing, (
        "Known outbound modules must import resolve_and_guard:\n" + "\n".join(missing)
    )
