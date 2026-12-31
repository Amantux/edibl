"""Trust-boundary drift check: new routes / MCP tools / env vars must be listed.

The narrative inventory lives in ``docs/trust-boundaries.md``; the machine-checkable
companion is ``docs/trust-boundaries.manifest``. This test runs the static checker
(``tools/check_trust_boundaries.py``) against the repository and fails when a
discovered Flask route, MCP tool or env var is missing from the manifest — i.e. when
a PR widens a trust boundary without listing it.
"""
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_trust_boundaries_manifest_covers_discovered_surfaces():
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tools" / "check_trust_boundaries.py"),
            "--root",
            str(REPO_ROOT),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, (
        f"Trust boundary check failed:\n{proc.stdout}\n{proc.stderr}"
    )
