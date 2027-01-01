"""CI invariant: no outbound-URL call site in backend/ bypasses the url_guard policy.

Idea 11's invariant harness, extended: every outbound HTTP call site (httpx / requests /
urllib) in backend *production* code must reach its target through the single SSRF policy in
``app.services.url_guard`` (``validate_url`` / ``llm_url_ok`` / ``assert_url_ok``, or one of
the local policy wrappers that delegate into it, e.g. ``assistant._assert_base_url_ok`` or
``integrations._url_blocked``), or idea 84's single connect gate
``outbound.resolve_and_guard`` (which produces every ResolvedTarget from that same policy).

This is a STATIC scan (AST over the backend source tree) that lists violations: an outbound
call site whose URL can carry owner-controlled input (config / env / UI override / data) and
which does not route through the guard is reported. The test fails while any such violation
exists, so a future "just use httpx directly" regression fails CI instead of silently
re-opening the SSRF hole.

Wired into the backend CI job (see .github/workflows/ci.yml) and picked up by plain
``pytest`` from ``backend/`` via ``testpaths = tests``.
"""
from __future__ import annotations

import ast
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]

EXCLUDED_DIR_NAMES = {"tests", "migrations", "__pycache__", ".pytest_cache", ".mypy_cache",
                      ".venv", "venv"}

HTTP_LIB_PARTS = {"httpx", "requests", "aiohttp", "urllib"}
CALLABLE_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request",
                  "urlopen", "urlretrieve", "urlcleanup"}
CLIENT_CONSTRUCTORS = {"Client", "AsyncClient", "Session"}
INSTANCE_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request"}
CANONICAL_GUARDS = {
    "validate_url",     # the one policy function
    "llm_url_ok",       # save-time / point-of-use wrapper for the LLM base URL
    "llm_target_ok",    # one hop of an LLM request
    "sibling_url_ok",   # connected-app (myMeal / HomeHoard) wrapper
    "assert_url_ok",    # point-of-use wrapper for the operator-only contexts
    "llm_hop_hook",     # the per-hop redirect policy: a client built with it
                        # re-validates every hop, the initial one included
}

# Idea 84's single connect gate: every ResolvedTarget — and therefore every
# httpx client and request — is produced by outbound.resolve_and_guard, which
# delegates to the url_guard policy above. Routing through it IS the guard.
GATE_GUARDS = {"resolve_and_guard"}


def _dotted_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        base = _dotted_name(func.value)
        return f"{base}.{func.attr}" if base else func.attr
    if isinstance(func, ast.Call):
        return _dotted_name(func.func)
    return ""


def _last_segment(dotted: str) -> str:
    return dotted.split(".")[-1] if dotted else ""


def _module_part(dotted: str) -> str:
    return dotted.split(".", 1)[0] if dotted else ""


def _name_of(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _name_of(node.value)
    if isinstance(node, ast.Constant):
        return f"const:{node.value!r}"
    return ""


def _url_is_fixed(node: ast.AST, consts: dict) -> bool:
    """True when the URL expression is a compile-time fixed string (no owner control).

    ``consts`` maps a name to either a literal string or the expression it was bound
    to, so ``url = f"https://fixed.example/{code}"`` then ``httpx.get(url)`` is
    recognised as a fixed host too.
    """
    const = consts.get(_name_of(node))
    if isinstance(const, str):
        return True
    if isinstance(const, ast.AST):
        return _url_is_fixed(const, {})
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    if isinstance(node, ast.JoinedStr):
        prefix = ""
        saw_interp = False
        for value in node.values:
            if isinstance(value, ast.Constant):
                prefix += value.value
            else:
                saw_interp = True
                break
        if not saw_interp and "://" in prefix:
            return True
        idx = prefix.find("://")
        if idx == -1:
            return False
        start = idx + 3
        end = start
        while end < len(prefix) and prefix[end] not in "/?#":
            end += 1
        # Interpolation sits at len(prefix) (the literals gathered so far); the host is
        # only fully literal when the interpolation starts at/after the authority ends.
        interp_pos = len(prefix)
        return not (interp_pos < end or end <= start)
    return False


def _client_base_is_literal(ctor_call: ast.Call) -> bool:
    for kw in ctor_call.keywords:
        if kw.arg == "base_url" and isinstance(kw.value, ast.Constant) \
                and isinstance(kw.value.value, str):
            return True
    return False


def _is_outbound_call(call: ast.Call, module_aliases: dict, clients: dict,
                      module_level_clients: dict | None = None,
                      module_guarded: bool = False,
                      guarded_clients: dict | None = None) -> bool:
    """True when the call performs an outbound HTTP request / client creation."""
    dotted = _dotted_name(call.func)
    if not dotted:
        return False
    first = _module_part(dotted)
    last = _last_segment(dotted)
    if first in HTTP_LIB_PARTS and last in CALLABLE_VERBS:
        return True
    if first in HTTP_LIB_PARTS and last in CLIENT_CONSTRUCTORS:
        return False  # construction reported through module-level Assign handling
    if isinstance(call.func, ast.Attribute) and call.func.attr in INSTANCE_VERBS:
        recv = call.func.value
        if isinstance(recv, ast.Name) and recv.id in clients:
            if guarded_clients and recv.id in guarded_clients:
                # Built by a factory that applies the guard (e.g. the assistant's
                # _llm_client, which installs the redirect policy hook): the
                # client itself is the guarded boundary.
                return False
            if module_level_clients and recv.id in module_level_clients and module_guarded:
                # Module-level client built after a module-level url_guard check:
                # creation already passed the policy, so the guarded boundary holds.
                return False
            return not _client_base_is_literal(clients[recv.id])
    return False


def _owner_controlled(call: ast.Call, module_consts: dict) -> bool:
    url_node = None
    args = list(call.args)
    dotted = _dotted_name(call.func)
    if _module_part(dotted) == "urllib" and _last_segment(dotted) in ("urlopen", "urlretrieve"):
        # urlopen/urlretrieve take either a URL string or a urllib Request built
        # from one; unwrap the Request to inspect the URL it carries.
        if args and isinstance(args[0], ast.Call) and _last_segment(_dotted_name(args[0].func)) == "Request":
            args = list(args[0].args or [])
    for arg in args:
        if isinstance(arg, (ast.Constant, ast.Name, ast.Attribute, ast.Subscript, ast.BinOp,
                             ast.JoinedStr, ast.Call, ast.List, ast.Dict)):
            url_node = arg
            break
    for kw in call.keywords:
        if kw.arg in ("url", "base_url", "target"):
            url_node = kw.value
            break
    if url_node is None:
        return False
    return not _url_is_fixed(url_node, module_consts)


def _source_files(root: Path):
    for path in sorted(root.rglob("*.py")):
        if any(part in EXCLUDED_DIR_NAMES for part in path.relative_to(root).parts):
            continue
        yield path


def scan_backend(root: Path = BACKEND_ROOT) -> list[str]:
    """Return violation lines: outbound-URL call sites that bypass url_guard."""
    findings: list[str] = []
    for path in _source_files(root):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            findings.append(f"{path}:{exc.lineno}: PARSE ERROR - cannot scan: {exc}")
            continue
        findings.extend(_scan_file(path, tree))
    return findings


def _scan_file(path: Path, tree: ast.Module) -> list[str]:
    module_aliases: dict = {}
    guard_aliases: dict = {}
    module_consts: dict = {}
    wrappers: set = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                module_aliases[local] = alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            lib = (node.module or "").split(".")[-1]
            for alias in node.names:
                local = alias.asname or alias.name
                module_aliases[local] = lib
                if lib == "url_guard" and alias.name in CANONICAL_GUARDS:
                    guard_aliases[local] = alias.name
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value, ast.Constant) \
                        and isinstance(node.value.value, str):
                    module_consts[target.id] = node.value.value

    def resolved_guard_name(call: ast.Call) -> str:
        key = _last_segment(_dotted_name(call.func))
        return guard_aliases.get(key, key)

    def calls_guard(scope: ast.AST) -> bool:
        for node in ast.walk(scope):
            if isinstance(node, ast.Call):
                key = resolved_guard_name(node)
                if key in CANONICAL_GUARDS or key in GATE_GUARDS or key in wrappers:
                    return True
        return False

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            guarded = False
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    key = resolved_guard_name(sub)
                    if key in CANONICAL_GUARDS or key in GATE_GUARDS:
                        guarded = True
            if guarded:
                wrappers.add(node.name)

    module_level = isinstance(tree, ast.Module)
    module_level_clients: dict = {}
    module_guarded = False
    for node in tree.body if module_level else []:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call):
                key = resolved_guard_name(sub)
                if key in CANONICAL_GUARDS or key in GATE_GUARDS or key in wrappers:
                    module_guarded = True
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value, ast.Call):
                    ctor = _last_segment(_dotted_name(node.value.func))
                    mod = _module_part(_dotted_name(node.value.func))
                    if ctor in CLIENT_CONSTRUCTORS and mod in HTTP_LIB_PARTS:
                        module_level_clients[target.id] = node.value
        elif isinstance(node, ast.With):
            for item in node.items:
                tv = item.optional_vars
                if isinstance(tv, ast.Name) and isinstance(item.context_expr, ast.Call):
                    ctor = _last_segment(_dotted_name(item.context_expr.func))
                    mod = _module_part(_dotted_name(item.context_expr.func))
                    if ctor in CLIENT_CONSTRUCTORS and mod in HTTP_LIB_PARTS:
                        module_level_clients[tv.id] = item.context_expr

    clients: dict = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value, ast.Call):
                    ctor = _last_segment(_dotted_name(node.value.func))
                    mod = _module_part(_dotted_name(node.value.func))
                    if ctor in CLIENT_CONSTRUCTORS and mod in HTTP_LIB_PARTS:
                        clients[target.id] = node.value
        elif isinstance(node, ast.With):
            for item in node.items:
                tv = item.optional_vars
                if isinstance(tv, ast.Name) and isinstance(item.context_expr, ast.Call):
                    ctor = _last_segment(_dotted_name(item.context_expr.func))
                    mod = _module_part(_dotted_name(item.context_expr.func))
                    if ctor in CLIENT_CONSTRUCTORS and mod in HTTP_LIB_PARTS:
                        clients[tv.id] = item.context_expr

    findings: list[str] = []

    # A client built by a factory that applies the guard itself (`with _llm_client(…) as
    # client`) is guarded at construction: the hook re-validates every hop.
    guarded_clients = {
        name for name, ctor in clients.items()
        if _last_segment(_dotted_name(ctor.func)) in wrappers
        or _last_segment(_dotted_name(ctor.func)) in CANONICAL_GUARDS
    }

    def _bound_consts(scope: ast.AST) -> dict:
        """Module constants plus the fixed string URLs bound in *scope*'s own body —
        a local ``url = f"https://fixed.example/{x}"`` keeps a fixed host."""
        consts = dict(module_consts)
        pending = [scope]
        while pending:
            node = pending.pop()
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue        # another scope's bindings are not ours
                pending.append(child)
                if isinstance(child, ast.Assign) and len(child.targets) == 1 \
                        and isinstance(child.targets[0], ast.Name) \
                        and _url_is_fixed(child.value, module_consts):
                    consts[child.targets[0].id] = child.value
        return consts

    scope_consts: dict = {}

    def consts_for(scope: ast.AST) -> dict:
        key = id(scope)
        if key not in scope_consts:
            scope_consts[key] = _bound_consts(scope)
        return scope_consts[key]

    def visit(node: ast.AST, scope: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(child, child)
                continue
            if isinstance(child, ast.Assign) and module_level:
                for target in child.targets:
                    if not (isinstance(target, ast.Name) and isinstance(child.value, ast.Call)):
                        continue
                    ctor = _last_segment(_dotted_name(child.value.func))
                    mod = _module_part(_dotted_name(child.value.func))
                    if ctor in CLIENT_CONSTRUCTORS and mod in HTTP_LIB_PARTS \
                            and not calls_guard(scope):
                        findings.append(
                            f"{path}:{child.lineno}: module-level outbound client "
                            f"'{target.id} = …Client(…)' bypasses url_guard "
                            f"(owner-controlled base URL, no guard in scope)"
                        )
            if isinstance(child, ast.Call) and _is_outbound_call(
                    child, module_aliases, clients, module_level_clients, module_guarded,
                    guarded_clients) \
                    and _owner_controlled(child, consts_for(scope)) \
                    and not calls_guard(scope):
                findings.append(
                    f"{path}:{child.lineno}: outbound HTTP call bypasses url_guard "
                    f"(owner-controlled URL, no guard in scope)"
                )
            visit(child, scope)

    visit(tree, tree)
    return findings


def test_no_outbound_url_call_site_bypasses_url_guard() -> None:
    violations = scan_backend()
    assert violations == [], (
        "Outbound-URL call sites bypassing url_guard:\n"
        + "\n".join(f"  - {v}" for v in violations)
    )


# --- the scanner keeps its teeth ---------------------------------------------


def _scan_source(tmp_path, source: str) -> list[str]:
    (tmp_path / "app").mkdir(exist_ok=True)
    (tmp_path / "app" / "mod.py").write_text(source, encoding="utf-8")
    return scan_backend(tmp_path)


def test_an_unguarded_owner_controlled_url_is_still_a_violation(tmp_path):
    findings = _scan_source(tmp_path, (
        "import httpx\n"
        "\n"
        "def fetch(cfg):\n"
        "    return httpx.get(cfg['url'])\n"
    ))
    assert findings and "bypasses url_guard" in findings[0]


def test_a_guarded_call_and_a_fixed_host_are_not_violations(tmp_path):
    findings = _scan_source(tmp_path, (
        "import httpx\n"
        "from app.services.url_guard import llm_url_ok\n"
        "\n"
        "def fetch(cfg):\n"
        "    ok, _err = llm_url_ok(cfg['url'])\n"
        "    return httpx.get(cfg['url'])\n"
        "\n"
        "def lookup(code):\n"
        "    url = f'https://world.openfoodfacts.org/api/v2/product/{code}.json'\n"
        "    return httpx.get(url)\n"
    ))
    assert findings == []

