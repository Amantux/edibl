#!/usr/bin/env python3
"""Mutation harness for the declared inbound trust-boundary invariants.

Reads the boundary manifest (``.github/invariants.json``) and, for each declared
boundary invariant:

1. runs the mapped boundary tests against the unmutated checkout (control) and
   asserts they pass;
2. creates a scratch git worktree of the repo, applies the declared minimal
   mutation (guard removal / widening) to it;
3. runs the same mapped boundary tests against the mutated scratch checkout and
   asserts they FAIL.

If the mutated run exits 0 the guard is vacuous -- the boundary test cannot detect
its own guard -- and the harness reports that loudly, exiting non-zero. A control
run that fails means the check itself no longer holds on a clean tree; that is also
reported loudly (the run cannot trust the mutation results).

Usage:
    python3 scripts/mutation_check.py [--repo PATH] [--manifest PATH] [--timeout N]

Pure local tool: production code is never edited in the checkout under test; only
the throwaway scratch checkout gets the mutation applied.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MANIFEST = ".github/invariants.json"
DEFAULT_TIMEOUT_SECONDS = 900
PYDEPS = Path("/work/edibl/pydeps")


class HarnessError(RuntimeError):
    """Unrecoverable harness condition (bad manifest, unusable mutation, ...)."""


@dataclass
class Invariant:
    id: str
    description: str
    guard_file: str
    guard_symbol: str
    mutation_file: str
    find: str
    replace: str
    tests: list[str] = field(default_factory=list)


@dataclass
class Check:
    id: str
    argv: list[str]
    cwd: str = "."


def repo_root() -> Path:
    """The checkout the harness runs against (git toplevel of the cwd)."""
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip())
    return Path.cwd()


def load_manifest(path: Path, root: Path) -> list[Invariant]:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise HarnessError(f"invariant manifest not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise HarnessError(f"invariant manifest is not valid JSON: {path}: {exc}") from exc

    entries = data.get("invariants")
    if not isinstance(entries, list) or not entries:
        raise HarnessError(f"invariant manifest has no invariants list: {path}")

    invariants: list[Invariant] = []
    for entry in entries:
        try:
            inv = Invariant(
                id=str(entry["id"]),
                description=str(entry.get("description") or entry["id"]),
                guard_file=str(entry["guard"]["file"]),
                guard_symbol=str(entry["guard"]["symbol"]),
                mutation_file=str(entry["mutation"]["file"]),
                find=str(entry["mutation"]["find"]),
                replace=str(entry["mutation"]["replace"]),
                tests=[str(t) for t in entry.get("tests") or []],
            )
        except (KeyError, TypeError) as exc:
            raise HarnessError(f"invariant entry malformed, skipping detail: {entry!r} ({exc})") from exc
        for field_name in ("mutation_file", "find", "replace"):
            if not getattr(inv, field_name):
                raise HarnessError(f"invariant {inv.id} is missing mutation.{field_name}")
        for field_name in ("guard_file", "guard_symbol"):
            if not getattr(inv, field_name):
                raise HarnessError(f"invariant {inv.id} is missing guard.{field_name}")
        if not inv.tests:
            raise HarnessError(f"invariant {inv.id} declares no boundary tests")
        for test in inv.tests:
            if "::" not in test or not test.split("::", 1)[1].startswith("test_"):
                raise HarnessError(f"invariant {inv.id}: malformed boundary test node id: {test}")
        invariants.append(inv)
    return invariants


def run_check(check: Check, cwd: Path, timeout: int) -> tuple[int | None, str, str]:
    """Run an existing check. Returns (returncode, stdout, stderr); rc is None when
    the check could not be executed (missing binary, timeout, crash)."""
    env = dict(os.environ)
    if PYDEPS.is_dir():
        env["PYTHONPATH"] = str(PYDEPS) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        proc = subprocess.run(
            check.argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except FileNotFoundError as exc:
        return None, "", f"check executable not found: {check.argv[0]}"
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        out = out.decode(errors="replace") if isinstance(out, bytes) else (out or "")
        return None, out, f"check timed out after {timeout}s"
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def apply_mutation(root: Path, inv: Invariant) -> None:
    """Apply the declared find/replace mutation in place. Requires an exact,
    unambiguous match so a drifted mutation fails loudly instead of mutating wrongly."""
    path = root / inv.mutation_file
    if not path.is_file():
        raise HarnessError(
            f"invariant {inv.id}: mutation file does not exist in checkout: {inv.mutation_file}"
        )
    text = path.read_text()
    occurrences = text.count(inv.find)
    if occurrences == 0:
        raise HarnessError(
            f"invariant {inv.id}: mutation find-string not found in {inv.mutation_file}: {inv.find!r}"
        )
    if occurrences > 1:
        raise HarnessError(
            f"invariant {inv.id}: mutation find-string is ambiguous ({occurrences} occurrences) in {inv.mutation_file}: {inv.find!r}"
        )
    path.write_text(text.replace(inv.find, inv.replace))


def git_worktree_add(repo: Path, target: Path) -> None:
    proc = subprocess.run(
        ["git", "worktree", "add", "--detach", str(target), "HEAD"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise HarnessError(
            f"could not create scratch checkout via git worktree: {proc.stdout.strip()} {proc.stderr.strip()}"
        )


def git_worktree_remove(repo: Path, target: Path) -> None:
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(target)],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )
    subprocess.run(
        ["git", "worktree", "prune"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def tail(text: str, lines: int = 40) -> str:
    text = text.strip()
    if not text:
        return "(no output)"
    return "\n".join(text.splitlines()[-lines:])


def boundary_check(inv: Invariant, test: str) -> Check:
    return Check(
        id=f"{inv.id} :: {test}",
        argv=[sys.executable, "-m", "pytest", "-q", test],
        cwd="backend",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mutation harness: prove the inbound trust-boundary guards are enforced (not vacuous)."
    )
    parser.add_argument("--repo", default=None, help="checkout to test (default: git toplevel of cwd)")
    parser.add_argument("--manifest", default=None, help=f"invariant manifest path (default: <repo>/{DEFAULT_MANIFEST})")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS, help="per-check timeout in seconds")
    args = parser.parse_args(argv)

    root = Path(args.repo).resolve() if args.repo else repo_root()
    manifest_path = Path(args.manifest).resolve() if args.manifest else root / DEFAULT_MANIFEST

    invariants = load_manifest(manifest_path, root)

    failures: list[str] = []
    results: list[tuple[str, str, str]] = []

    for inv in invariants:
        check_dir = root / "backend"
        for test in inv.tests:
            check = boundary_check(inv, test)
            control_rc, control_out, control_err = run_check(check, check_dir, args.timeout)
            control_ok = control_rc == 0
            if control_rc is None:
                reason = f"control check could not run: {control_err.strip() or 'unknown error'}"
                failures.append(f"{inv.id} :: {test}: FAIL ({reason})")
                results.append((f"{inv.id} :: {test}", "FAIL", reason))
                continue

            scratch = Path(tempfile.mkdtemp(prefix="edibl-mutation-"))
            try:
                git_worktree_add(root, scratch)
                apply_mutation(scratch, inv)
                mutated_check_dir = scratch / "backend"
                mutated_rc, mutated_out, mutated_err = run_check(check, mutated_check_dir, args.timeout)
            finally:
                git_worktree_remove(root, scratch)
                shutil.rmtree(scratch, ignore_errors=True)

            if mutated_rc is None:
                reason = f"mutated check could not run: {mutated_err.strip() or 'unknown error'}"
                failures.append(f"{inv.id} :: {test}: FAIL ({reason})")
                results.append((f"{inv.id} :: {test}", "FAIL", reason))
                continue

            if mutated_rc == 0:
                reason = (
                    f"VACUOUS: the boundary test passed with the guard removed "
                    f"({inv.guard_file}::{inv.guard_symbol} mutated) — the boundary is not load-bearing"
                )
                failures.append(f"{inv.id} :: {test}: FAIL ({reason})")
                results.append((f"{inv.id} :: {test}", "FAIL", reason))
                continue

            if mutated_rc != 1:
                # pytest exits 1 when tests fail; anything else (2/3/4/5) means the run
                # itself broke — a broken mutation must not be read as a red test.
                reason = f"mutated run did not fail as a test failure (rc={mutated_rc}): {tail(mutated_out)}"
                failures.append(f"{inv.id} :: {test}: FAIL ({reason})")
                results.append((f"{inv.id} :: {test}", "FAIL", reason))
                continue

            if not control_ok:
                reason = f"control check failed on the unmutated tree (rc={control_rc}): {tail(control_out)}"
                failures.append(f"{inv.id} :: {test}: FAIL ({reason})")
                results.append((f"{inv.id} :: {test}", "FAIL", reason))
                continue

            results.append((f"{inv.id} :: {test}", "PASS", f"control passed, mutated run failed as expected (rc={mutated_rc})"))

    for name, verdict, detail in results:
        print(f"{name}: {verdict}  ({detail})")

    print(f"mutation harness: {len(results)} boundary check(s) run, {len(results) - len(failures)} passed, {len(failures)} failed")
    if failures:
        for failure in failures:
            print(f"mutation harness: {failure}")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except HarnessError as exc:
        print(f"mutation harness: FATAL ({exc})")
        sys.exit(1)
