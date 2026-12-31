#!/usr/bin/env python3
"""Mutation harness for the declared CI invariants.

Reads the invariant manifest (``.github/invariants.json``) and, for each declared
invariant:

1. runs the existing invariant check against the unmutated checkout (control) and
   asserts it passes;
2. creates a scratch git worktree of the repo, applies the declared mutation;
3. runs the same check against the mutated scratch checkout and asserts it FAILS.

If the mutated check exits 0 the guard it protects is vacuous -- the invariant is
not load-bearing and the harness reports that loudly, exiting non-zero. A control
run that fails means the check itself no longer holds on a clean tree; that is also
reported loudly (the run cannot trust the mutation results).

Pure local tool: no production code is touched, only the manifest's declared
mutations are applied inside a throwaway scratch checkout.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MANIFEST = ".github/invariants.json"
DEFAULT_TIMEOUT_SECONDS = 900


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


@dataclass
class Check:
    id: str
    argv: list[str]
    cwd: str = "."


# The existing invariant checks, keyed by the manifest invariant id they prove.
# argv is executed with `cwd` set to <checkout>/<cwd>; a check fails (non-zero exit)
# when the guarded behaviour is violated, passes (zero exit) when it is not.
CHECKS: dict[str, Check] = {
    # auth-decorator-presence: unauthenticated requests must be rejected (401)
    # before the handler runs (backend/app/auth.py::login_required).
    "auth-decorator-presence": Check(
        id="auth-decorator-presence",
        argv=[
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_core.py::test_auth_required",
            "tests/test_chat_stream.py::test_chat_stream_requires_auth",
            "tests/test_diagnostics.py::test_diagnostics_requires_auth",
        ],
        cwd="backend",
    ),
    # url-guard-blocking: an owner-supplied LLM base URL must not resolve to a
    # link-local address before any outbound request is made.
    # (backend/app/services/url_guard.py::llm_url_ok)
    "url-guard-blocking": Check(
        id="url-guard-blocking",
        argv=[
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_security_hardening.py",
            "tests/test_chat_ssrf.py",
            "tests/test_mymeal_ssrf.py",
        ],
        cwd="backend",
    ),
    # url-guard-blocks-private-ranges: an owner-supplied LLM base URL must not
    # resolve to a loopback / private / reserved / multicast / unspecified address
    # before any outbound request is made (backend/app/services/url_guard.py::llm_url_ok).
    # Proves the private-range refusal layer added alongside the link-local guard.
    "url-guard-blocks-private-ranges": Check(
        id="url-guard-blocks-private-ranges",
        argv=[
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_url_guard.py",
        ],
        cwd="backend",
    ),
    # secret-scanning: the gitleaks secret scan must run its default rule set.
    # (.gitleaks.toml::default_rules via `useDefault = true`)
    # `--enable-rule generic-api-key` pins one real default rule. Without a pinned
    # rule a config that disables the default set (`useDefault = false`) leaves gitleaks
    # with zero rules, so it scans nothing and exits 0 — a vacuous "clean" that would
    # let a neutralized guard pass unnoticed. Pinning makes the disabled set fail.
    "secret-scanning": Check(
        id="secret-scanning",
        argv=[
            "gitleaks",
            "detect",
            "--source",
            ".",
            "--config",
            ".gitleaks.toml",
            "--no-git",
            "--enable-rule",
            "generic-api-key",
        ],
        cwd=".",
    ),
    # serializer-output-bounds: money coercion must treat negative / out-of-range
    # values as absent rather than emit them (backend/app/schemas/serializers.py::to_money).
    "serializer-output-bounds": Check(
        id="serializer-output-bounds",
        argv=[
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_pricing.py::test_to_money_rejects_negative_and_overflow",
            "tests/test_stock_put_invariants.py::test_negative_cost_is_rejected_to_none",
        ],
        cwd="backend",
    ),
}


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
            )
        except (KeyError, TypeError) as exc:
            raise HarnessError(f"invariant entry malformed, skipping detail: {entry!r} ({exc})") from exc
        for field_name in ("mutation_file", "find"):
            if not getattr(inv, field_name):
                raise HarnessError(f"invariant {inv.id} is missing mutation.{field_name}")
        for field_name in ("guard_file", "guard_symbol"):
            if not getattr(inv, field_name):
                raise HarnessError(f"invariant {inv.id} is missing guard.{field_name}")
        guard_path = root / inv.guard_file
        if not guard_path.is_file():
            raise HarnessError(
                f"invariant {inv.id}: guard file does not exist in repo: {inv.guard_file}"
            )
        invariants.append(inv)
    return invariants


def check_for(invariant_id: str) -> Check:
    check = CHECKS.get(invariant_id)
    if check is None:
        raise HarnessError(f"no mutation check is wired up for invariant: {invariant_id}")
    return check


def resolve_cwd(check: Check, root: Path) -> Path:
    cwd = Path(check.cwd) if check.cwd and check.cwd != "." else Path(".")
    return root / cwd if not cwd.is_absolute() else cwd


def run_check(check: Check, cwd: Path, timeout: int) -> tuple[int | None, str, str]:
    """Run the existing check. Returns (returncode, stdout, stderr); rc is None when
    the check could not be executed (missing binary, timeout, crash)."""
    try:
        proc = subprocess.run(
            check.argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        return None, "", f"check executable not found: {check.argv[0]}"
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return None, out, f"check timed out after {timeout}s"
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def apply_mutation(root: Path, inv: Invariant) -> None:
    """Apply the declared find/replace mutation in place. Requires an exact,
    unambiguous match so a drifted manifest fails loudly instead of mutating wrongly."""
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
            f"invariant {inv.id}: mutation find-string is ambiguous ({occurrences} occurrences) in {inv.mutation_file}"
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
    out = "\n".join(text.splitlines()[-lines:])
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mutation harness: prove declared CI invariants are enforced (not vacuous)."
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
        check = check_for(inv.id)
        check_dir = resolve_cwd(check, root)

        control_rc, control_out, control_err = run_check(check, check_dir, args.timeout)
        control_ok = control_rc == 0
        if control_rc is None:
            failures.append(f"{inv.id}: FAIL (check could not run: {control_err.strip() or 'unknown error'})")
            results.append((inv.id, "FAIL", f"control check could not run ({control_err.strip()})"))
            continue

        scratch = Path(tempfile.mkdtemp(prefix="edibl-mutation-"))
        try:
            git_worktree_add(root, scratch)
            apply_mutation(scratch, inv)
            mutated_check_dir = resolve_cwd(check, scratch)
            mutated_rc, mutated_out, mutated_err = run_check(check, mutated_check_dir, args.timeout)
        finally:
            git_worktree_remove(root, scratch)
            shutil.rmtree(scratch, ignore_errors=True)

        if mutated_rc is None:
            reason = f"mutated check could not run ({mutated_err.strip() or 'unknown error'})"
            failures.append(f"{inv.id}: FAIL ({reason})")
            results.append((inv.id, "FAIL", reason))
            continue

        if mutated_rc == 0:
            reason = (
                f"VACUOUS: the mutated tree still passes the check — the guard "
                f"({inv.guard_file}::{inv.guard_symbol}) is not enforced"
            )
            failures.append(f"{inv.id}: FAIL ({reason})")
            results.append((inv.id, "FAIL", reason))
            continue

        if not control_ok:
            reason = f"control check failed on the unmutated tree (rc={control_rc}): {tail(control_out)}"
            failures.append(f"{inv.id}: FAIL ({reason})")
            results.append((inv.id, "FAIL", reason))
            continue

        results.append((inv.id, "PASS", f"mutated check failed as expected (rc={mutated_rc})"))

    for inv_id, verdict, detail in results:
        print(f"{inv_id}: {verdict}  ({detail})")

    print(f"mutation harness: {len(results)} invariant(s) checked, {len(results) - len(failures)} passed, {len(failures)} failed")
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
