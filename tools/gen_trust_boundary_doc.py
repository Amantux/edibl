#!/usr/bin/env python3
"""Generate docs/trust-boundary.md from the inbound boundary-test mapping.

The trust-boundary doc must never drift from the code. It is rendered from the
DECLARATIVE BOUNDARIES mapping (surface -> guard -> expected behaviour ->
enforcing pytest node ids) in this file, and CI re-runs the generator with
--check, failing when the rendered doc differs from the committed one.

    python3 tools/gen_trust_boundary_doc.py           # write docs/trust-boundary.md
    python3 tools/gen_trust_boundary_doc.py --check   # verify, exit 1 on drift

A boundary test node id has the shape `backend/tests/<module>.py::<test_name>`.
The mapping is validated against the real test files before anything is written,
so a renamed or removed test fails loudly instead of silently desynchronising the
doc from the code.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DOC_REL = os.path.join("docs", "trust-boundary.md")
DOC = os.path.join(ROOT, DOC_REL)

BOUNDARIES = [
    {
        "id": "ingress-identity",
        "title": "Ingress identity header trust (HA Supervisor peer)",
        "guard": (
            'backend/app/auth.py - _INGRESS_SOURCE = "172.30.32.2", _raw_peer(), '
            "_request_from_ingress(), _ingress_user(); fail-closed"
        ),
        "expect": (
            "X-Remote-User-* headers are honoured only from the exact Home Assistant "
            "Supervisor ingress peer; every other peer (including adjacent in-subnet "
            "peers) falls through to the shared/unauthenticated user."
        ),
        "tests": [
            "backend/tests/test_trust_boundaries.py::test_ingress_identity_ignored_off_the_hassio_network",
            "backend/tests/test_trust_boundaries.py::test_ingress_identity_trusted_only_from_the_supervisor_peer",
            "backend/tests/test_ingress_auth.py::test_forged_header_from_non_ingress_peer_is_ignored",
            "backend/tests/test_integration_auth.py::test_ingress_identity_honored_when_auth_enabled",
            "backend/tests/test_integration_auth.py::test_forged_ingress_headers_from_untrusted_peer_rejected",
            "backend/tests/test_integration_auth.py::test_forged_xforwarded_for_supervisor_rejected",
            "backend/tests/test_frame_headers.py::test_frame_headers_omitted_from_the_ingress_peer",
            "backend/tests/test_frame_headers.py::test_frame_headers_present_for_a_non_ingress_request",
            "backend/tests/test_frame_headers.py::test_frame_headers_present_for_non_ingress_even_with_auth_disabled",
            "backend/tests/test_ha.py::test_ha_sensors_requires_auth",
        ],
    },
    {
        "id": "read-only-api-keys",
        "title": "Read-only API keys rejected for writes",
        "guard": (
            "backend/app/auth.py - load_current_user/_user_from_api_token scope gate "
            "plus _read_only_write_blocked in login_required/owner_required paths"
        ),
        "expect": (
            "A read-only (access=read) API key may only call read endpoints; write "
            "attempts are rejected with 403 at every mutating choke point."
        ),
        "tests": [
            "backend/tests/test_trust_boundaries.py::test_read_only_api_key_rejected_for_writes_via_owner_route",
            "backend/tests/test_key_access.py::test_read_only_key_blocks_post",
            "backend/tests/test_key_access.py::test_read_only_key_blocks_instance_admin_write",
            "backend/tests/test_key_access.py::test_write_key_allows_post",
            "backend/tests/test_key_access.py::test_jwt_user_can_still_write",
        ],
    },
    {
        "id": "mcp-auth",
        "title": "MCP server authentication",
        "guard": (
            "backend/edibl_mcp.py - _key_ok/_mcp_key_exists/_usable_mcp_key_exists/"
            "_expose_external/_should_refuse_to_serve/_auth_required/_key_scope/"
            "READ_TOOLS allowlist and the ASGI _guard"
        ),
        "expect": (
            "Unauthenticated MCP requests are refused in hardened mode, and a key "
            "without MCP scope (or without any usable key when exposed) grants nothing."
        ),
        "tests": [
            "backend/tests/test_trust_boundaries.py::test_mcp_unauthenticated_rejected_in_hardened_mode",
            "backend/tests/test_mcp_auth.py::test_key_scope_gates_mcp",
            "backend/tests/test_mcp_auth.py::test_authorized_accepts_key_and_server_token",
            "backend/tests/test_mcp_auth.py::test_gate_requires_mcp_scoped_key",
            "backend/tests/test_mcp_auth.py::test_auth_required_hardened_mode",
            "backend/tests/test_mcp_auth.py::test_auth_required_open_mode_tracks_mcp_key",
            "backend/tests/test_mcp_auth.py::test_auth_required_server_token_always",
            "backend/tests/test_mcp_auth.py::test_auth_required_fails_closed_on_db_error",
            "backend/tests/test_mcp_auth.py::test_expose_external_forces_auth_even_in_open_mode",
            "backend/tests/test_mcp_auth.py::test_refuse_to_serve_when_exposed_without_mcp_key",
            "backend/tests/test_mcp_auth.py::test_refuse_to_serve_accepts_a_full_key",
            "backend/tests/test_mcp_auth.py::test_refuse_to_serve_off_when_not_exposed",
            "backend/tests/test_mcp_auth.py::test_refuse_to_serve_fails_closed_on_db_error",
            "backend/tests/test_key_access.py::test_mcp_read_key_blocks_write_tool",
            "backend/tests/test_key_access.py::test_mcp_read_key_blocks_write_on_the_internal_token_path",
            "backend/tests/test_key_access.py::test_mcp_read_key_allows_read_tool",
            "backend/tests/test_key_access.py::test_mcp_read_key_allows_tools_list",
            "backend/tests/test_key_access.py::test_mcp_read_key_denies_unknown_tool",
        ],
    },
    {
        "id": "ssrf",
        "title": "SSRF / outbound URL guards",
        "guard": (
            "backend/app/services/url_guard.py (llm_url_ok) and "
            "backend/app/services/integrations.py (_url_blocked)"
        ),
        "expect": (
            "Owner-supplied sibling/LLM URLs that resolve to link-local (incl. "
            "IPv4-mapped v6) are refused before any token-bearing outbound request "
            "is built; private LAN ranges remain allowed."
        ),
        "tests": [
            "backend/tests/test_trust_boundaries.py::test_mymeal_save_time_rejects_blocked_url",
            "backend/tests/test_trust_boundaries.py::test_sibling_url_blocked_before_token_bearing_request",
            "backend/tests/test_mymeal_ssrf.py::test_link_local_and_unspecified_are_refused_everywhere",
            "backend/tests/test_mymeal_ssrf.py::test_refused_before_the_token_is_sent",
            "backend/tests/test_mymeal_ssrf.py::test_compose_sibling_from_the_environment_is_reached",
            "backend/tests/test_chat_ssrf.py::test_run_chat_refuses_a_link_local_base_url",
            "backend/tests/test_chat_ssrf.py::test_complete_refuses_a_link_local_base_url",
            "backend/tests/test_chat_ssrf.py::test_a_private_lan_base_url_is_still_allowed",
            "backend/tests/test_security.py::test_assistant_base_url_blocks_link_local_ssrf",
            "backend/tests/test_security_hardening.py::test_link_local_base_url_is_refused_without_a_request",
            "backend/tests/test_security_hardening.py::test_private_lan_base_url_still_reaches_the_provider",
            "backend/tests/test_security_hardening.py::test_guard_allows_legitimate_hosts",
            "backend/tests/test_security_hardening.py::test_guard_refuses_unsafe_urls",
        ],
    },
    {
        "id": "rate-limits",
        "title": "Flask rate limits",
        "guard": (
            "backend/app/extensions.py (Limiter) + backend/app/__init__.py (429 handler) "
            "and per-endpoint @limiter.limit decorators"
        ),
        "expect": (
            "Inbound per-endpoint budgets are enforced and answered with 429 "
            "{\"error\": \"too many requests, slow down\"}."
        ),
        "tests": [
            "backend/tests/test_trust_boundaries.py::test_register_rate_limited_to_5_per_minute",
            "backend/tests/test_trust_boundaries.py::test_login_rate_limited_to_10_per_minute",
            "backend/tests/test_trust_boundaries.py::test_assistant_list_models_rate_limited_to_30_per_minute",
            "backend/tests/test_trust_boundaries.py::test_assistant_chat_rate_limited_to_30_per_minute",
            "backend/tests/test_trust_boundaries.py::test_assistant_chat_stream_rate_limited_to_30_per_minute",
            "backend/tests/test_trust_boundaries.py::test_assistant_undo_rate_limited_to_60_per_minute",
            "backend/tests/test_trust_boundaries.py::test_product_describe_rate_limited_to_20_per_minute",
            "backend/tests/test_trust_boundaries.py::test_product_barcode_rate_limited_to_60_per_minute",
            "backend/tests/test_trust_boundaries.py::test_product_backfill_families_rate_limited_to_6_per_hour",
            "backend/tests/test_trust_boundaries.py::test_stock_resolve_rate_limited_to_60_per_minute",
            "backend/tests/test_trust_boundaries.py::test_stock_consume_rate_limited_to_60_per_minute",
        ],
    },
    {
        "id": "mcp-debug-tools",
        "title": "MCP debug tool access (debug-scoped keys only)",
        "guard": (
            "backend/edibl_mcp.py - _key_scope debug gate and the ASGI _guard debug branch"
        ),
        "expect": (
            "MCP debug tools are callable only by a key with the 'debug' scope; every "
            "other credential (unauthenticated, full, mcp, read) is refused before any "
            "tool runs, regardless of network exposure or HTTP method."
        ),
        "tests": [
            "backend/tests/test_key_access.py::test_an_unauthenticated_caller_may_not_call_a_debug_tool",
            "backend/tests/test_key_access.py::test_a_debug_tool_cannot_be_reached_with_a_non_post_method",
            "backend/tests/test_key_access.py::test_a_normal_key_may_not_call_a_debug_tool",
        ],
    },
]


def _validate() -> list[str]:
    """Every declared boundary test must exist as a real test in a real file."""
    problems: list[str] = []
    for b in BOUNDARIES:
        for node in b["tests"]:
            path_part, sep, name = node.partition("::")
            if not sep or not path_part.startswith("backend/tests/") or not name.startswith("test_"):
                problems.append(f"{b['id']}: malformed boundary test node id: {node!r}")
                continue
            fpath = os.path.join(ROOT, path_part)
            if not os.path.isfile(fpath):
                problems.append(f"{b['id']}: boundary test module missing: {path_part}")
                continue
            with open(fpath, encoding="utf-8") as fh:
                src = fh.read()
            pattern = re.compile(rf"^(?:async )?def {re.escape(name)}\b", re.MULTILINE)
            if not pattern.search(src):
                problems.append(f"{b['id']}: boundary test not found in {path_part}: {name}")
    return problems


def _render() -> str:
    lines: list[str] = [
        "<!-- Generated by tools/gen_trust_boundary_doc.py from the BOUNDARIES mapping.",
        "Do not edit by hand - regenerate with `python3 tools/gen_trust_boundary_doc.py`",
        "(CI runs `--check`). -->",
        "",
        "# Inbound Trust Boundaries",
        "",
        "Every inbound surface Edibl serves (Home Assistant ingress, REST API, MCP",
        "server, assistant LLM calls) has a trust boundary, and every boundary has a",
        "failing-when-violated test: it passes against the current guard and turns red the",
        "moment that guard is removed or widened.",
        "",
        "This page is **generated** from the surface -> test mapping in",
        "`tools/gen_trust_boundary_doc.py` and the rendered copy is diff-checked in CI,",
        "so it cannot drift from the code silently.",
        "",
        "- Mapping source of truth: the `BOUNDARIES` list in `tools/gen_trust_boundary_doc.py`.",
        "- Point-in-time coverage inventory: `docs/trust-boundary-inventory.md`.",
        "",
        "## Boundary matrix",
        "",
        "| # | Surface | Guard | Expected behaviour | Enforcing tests |",
        "|---|---------|-------|--------------------|-----------------|",
    ]
    for i, b in enumerate(BOUNDARIES, start=1):
        tests = ", ".join(f"`{t}`" for t in b["tests"])
        lines.append(f"| {i} | {b['title']} | `{b['guard']}` | {b['expect']} | {tests} |")
    lines += [
        "",
        "## Boundaries",
        "",
    ]
    for i, b in enumerate(BOUNDARIES, start=1):
        lines += [
            f"### {i}. {b['title']}",
            "",
            f"- **Guard:** `{b['guard']}`",
            f"- **Expected behaviour:** {b['expect']}",
            "- **Enforcing tests:**",
            "",
        ]
        for t in b["tests"]:
            lines.append(f"  - `{t}`")
        lines.append("")
    lines += [
        "## Reproduce",
        "",
        "```bash",
        "# the dedicated inbound-boundary suite (red the moment a guard is removed):",
        "cd backend && python -m pytest tests/test_trust_boundaries.py -q",
        "",
        "# one boundary:",
        'python -m pytest "backend/tests/test_trust_boundaries.py::test_ingress_identity_ignored_off_the_hassio_network" -q',
        "```",
        "",
        "## Mutation check",
        "",
        "Before merging a change to any guard, remove it in a scratch checkout and confirm",
        "the mapped boundary test goes red; restore the guard afterwards.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed doc matches the generated output; exit 1 on drift",
    )
    args = parser.parse_args(argv)

    problems = _validate()
    if problems:
        print("Boundary-test mapping validation failed:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        print("Fix the BOUNDARIES mapping in tools/gen_trust_boundary_doc.py.", file=sys.stderr)
        return 1

    content = _render()
    if args.check:
        try:
            with open(DOC, encoding="utf-8") as fh:
                current = fh.read()
        except OSError:
            current = None
        if current != content:
            print("Generated trust-boundary doc is out of date:", file=sys.stderr)
            print(f"  - {DOC_REL}", file=sys.stderr)
            print("Run: python3 tools/gen_trust_boundary_doc.py", file=sys.stderr)
            return 1
        print(f"Generated trust-boundary doc is in sync: {len(BOUNDARIES)} boundaries.")
        return 0

    os.makedirs(os.path.dirname(DOC), exist_ok=True)
    with open(DOC, "w", encoding="utf-8") as fh:
        fh.write(content)
    print(f"wrote {DOC_REL}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
