"""Static trust-boundary drift checker.

Scans the repository for the surfaces a trust-boundary review has to cover and
fails when a discovered surface is missing from the machine-readable manifest in
``docs/trust-boundaries.manifest``:

* **Flask routes** registered on the app or on one of its blueprints under
  ``backend/``. Blueprint modules live in ``backend/app/api/<name>.py`` and are
  mounted under the ``/api/v1`` prefix, so the discovered key is the full path.
* **MCP tools** registered with ``@mcp.tool()`` in ``backend/edibl_mcp.py`` —
  including the read-only debug tools registered inside ``_register_debug_tools``.
* **Environment variables** read by backend code or by the Home Assistant add-on
  scripts.

A PR that adds a route, a tool or an env var without listing it in the manifest
must fail here, so the boundary list cannot silently widen.

Usage::

    python3 tools/check_trust_boundaries.py [--root <repo-root>]

Exits 0 when every discovered surface is listed in the manifest, 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_RELATIVE_PATH = Path("docs") / "trust-boundaries.manifest"
API_PREFIX = "/api/v1"

_METHODS = {
    "get": "GET",
    "post": "POST",
    "put": "PUT",
    "delete": "DELETE",
    "patch": "PATCH",
    "route": "GET",
}

_ROUTE_RE = re.compile(
    r"@(?:bp|app)\.(?P<method>get|post|put|delete|patch|route)"
    r"\(\s*[\"'](?P<path>[^\"']+)[\"']"
)
_TOOL_RE = re.compile(
    r"@mcp\.tool\(\)\s*\n?\s*(?:async\s+)?def\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\("
)
_ENV_RE = re.compile(r"\bEDIBL_[A-Z0-9_]+\b")
_FIELD_RE = re.compile(r"\bField\(\s*[\"']([A-Z][A-Z0-9_]*)[\"']")

_SKIP_DIRS = frozenset(
    {"tests", "__pycache__", "migrations", "node_modules", ".git", "dist", "build"}
)


def repo_root(root: Path | None = None) -> Path:
    return root if root is not None else REPO_ROOT


def load_manifest(root: Path) -> dict:
    with open(root / MANIFEST_RELATIVE_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def _source_files(root: Path) -> list[Path]:
    """Backend python sources (tests/migrations/caches excluded) + addon scripts."""
    found: list[Path] = []
    backend = root / "backend"
    if backend.is_dir():
        for path in sorted(backend.rglob("*.py")):
            if _SKIP_DIRS.intersection(path.relative_to(root).parts):
                continue
            found.append(path)
    addon = root / "addon"
    if addon.is_dir():
        for path in sorted(addon.rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".sh", ".yaml", ".yml", ".env"}:
                continue
            if _SKIP_DIRS.intersection(path.relative_to(root).parts):
                continue
            found.append(path)
    return found


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def discover_routes(root: Path) -> list[str]:
    """Return discovered route keys such as ``GET /api/v1/stock``."""
    found: set[str] = set()
    for path in _source_files(root):
        if len(path.relative_to(root).parts) < 2 or path.relative_to(root).parts[0] != "backend":
            continue
        text = _read(path)
        parts = path.relative_to(root).parts
        prefix = ""
        if len(parts) == 4 and parts[2] == "api" and parts[3].endswith(".py"):
            prefix = API_PREFIX
        for match in _ROUTE_RE.finditer(text):
            method = _METHODS.get(match.group("method").lower(), "GET")
            route_path = match.group("path")
            full_path = f"{prefix}{route_path}"
            found.add(f"{method} {full_path}")
    return sorted(found)


def discover_tools(root: Path) -> list[str]:
    """Return discovered MCP tool names from ``backend/edibl_mcp.py``."""
    mcp_file = root / "backend" / "edibl_mcp.py"
    text = _read(mcp_file) if mcp_file.is_file() else ""
    return sorted({m.group(1) for m in _TOOL_RE.finditer(text)})


def discover_env_vars(root: Path) -> list[str]:
    """Return EDIBL_* environment variables read by backend or addon code."""
    found: set[str] = set()
    settings_file = root / "backend" / "app" / "settings.py"
    if settings_file.is_file():
        # The settings registry is the single source of truth for declared env
        # var names (EDIBL_<NAME>, plus the _FILE secret-file variants the
        # registry marks as file-backed — those appear as literals in code).
        found.update(f"EDIBL_{name}" for name in _FIELD_RE.findall(_read(settings_file)))
    for path in _source_files(root):
        rel = path.relative_to(root).parts
        if rel[0] != "backend" and rel[0] != "addon":
            continue
        found.update(_ENV_RE.findall(_read(path)))
    return sorted(found)


def audit(root: Path) -> dict:
    """Discover the current surfaces and return them with the manifest's lists."""
    manifest = load_manifest(root)
    routes = discover_routes(root)
    tools = discover_tools(root)
    env_vars = discover_env_vars(root)

    listed_routes = {
        f"{entry.get('method') or 'GET'} {entry.get('path')}" for entry in (manifest.get("routes") or [])
    }
    listed_tools = {str(entry) for entry in (manifest.get("tools") or [])}
    listed_env = {str(entry) for entry in (manifest.get("env_vars") or [])}

    violations: list[str] = []
    for key in routes:
        if key not in listed_routes:
            violations.append(f"Flask route not in docs/trust-boundaries.manifest: {key}")
    for name in tools:
        if name not in listed_tools:
            violations.append(f"MCP tool not in docs/trust-boundaries.manifest: {name}")
    for var in env_vars:
        if var not in listed_env:
            violations.append(f"Env var not in docs/trust-boundaries.manifest: {var}")

    return {
        "routes": routes,
        "tools": tools,
        "env_vars": env_vars,
        "listed_routes": sorted(listed_routes),
        "listed_tools": sorted(listed_tools),
        "listed_env_vars": sorted(listed_env),
        "violations": violations,
    }


def check(root: Path | None = None) -> list[str]:
    return audit(repo_root(root))["violations"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail when a new Flask route, MCP tool or env var is missing "
                    "from docs/trust-boundaries.manifest.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root")
    args = parser.parse_args(argv)

    result = audit(args.root)
    if result["violations"]:
        print("Trust boundary check FAILED:", file=sys.stderr)
        for violation in result["violations"]:
            print(f"  - {violation}", file=sys.stderr)
        print(
            "A new surface appeared that is not in "
            f"{args.root / MANIFEST_RELATIVE_PATH}; add it there and to the "
            "narrative in docs/trust-boundaries.md.",
            file=sys.stderr,
        )
        return 1

    print(
        f"Trust boundaries OK: {len(result['routes'])} routes, {len(result['tools'])} tools, "
        f"{len(result['env_vars'])} env vars — all listed in "
        f"{args.root / MANIFEST_RELATIVE_PATH}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
