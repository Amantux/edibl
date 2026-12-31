"""The single configuration contract for Edibl.

Every setting the application understands is declared exactly once, in
``FIELDS`` below. Nothing else in the codebase may read ``os.environ`` for a
``EDIBL_`` value — the inventory, the docs, the ``config_check`` CLI and the CI
documentation test all derive from this one table, so they cannot drift apart
the way scattered ``os.environ.get`` calls did.

This replaces two overlapping mechanisms:

* ``docker-entrypoint.sh`` used to run **eleven** separate ``python3 -c``
  invocations, each re-reading ``/data/options.json`` and re-declaring its own
  default. The shell and the app were therefore two copies of the same
  configuration, and they had already diverged: the shell defaulted
  ``disable_auth`` to **True**, while ``Config`` defaulted it to **False**.
* ``app/config.py`` read ``os.environ`` at *import* time, so a value was
  captured once per process forever, an unrecognised boolean silently became
  ``False``, and a malformed integer was an unhandled traceback at import.

Precedence (highest wins)
-------------------------
1. **Explicit overrides** passed to ``load_settings(overrides=...)`` — used by
   ``create_app(SomeConfig)`` and by tests, which must be able to build several
   differently-configured apps in one process.
2. **Home Assistant add-on options** (``/data/options.json``), when present.
3. **Environment variables**.
4. **Declared defaults** in ``FIELDS``.

Why HA options outrank the environment — this is the one non-obvious choice.
Inside the add-on, options.json is the *only* surface an operator can edit; the
environment is baked into the image and Supervisor. If the environment won,
toggling "disable_auth" in the HA UI would silently do nothing, which is a
worse failure than the reverse. Outside HA the file does not exist, so the
environment is authoritative there. This makes the old entrypoint's behaviour
(it overwrote the env from options.json unconditionally) explicit and testable
rather than accidental.

Resolution is a pure function of its inputs: no import-time capture, no
``os.environ`` reads at class-definition time, and no directory creation as a
side effect of importing a module.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable

PLACEHOLDER_SECRETS = frozenset({
    "change-me-in-production", "change-me", "changeme", "secret", "password",
    "test", "dev", "development", "please-change-me",
})

# Substrings that mark a value as an example rather than a real secret. Exact
# matching is not enough: the shipped compose file said
# "please-change-me-to-a-long-random-string", which is long enough to pass a
# length check and would otherwise have been accepted as a production secret.
PLACEHOLDER_MARKERS = ("change-me", "changeme", "change_me", "example",
                       "placeholder", "your-secret", "yoursecret", "insecure",
                       "replace-me", "notasecret", "not-a-secret")

MIN_SECRET_LENGTH = 32

REDACTED = "***redacted***"


# scheme://user:pass@host — the credentials, not the whole URL.
_URL_USERINFO = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)[^/@\s]*:[^/@\s]*@")


def strip_url_credentials(value: str) -> str:
    """Replace embedded userinfo in a URL with a redaction marker.

    A provider base URL is not declared secret — knowing you point at
    ``http://ollama.lan:11434`` is exactly what makes the startup log useful.
    But operators do embed credentials in those URLs, and add-on logs get pasted
    into public GitHub issues. Redact the credentials, keep the host.
    """
    return _URL_USERINFO.sub(lambda m: f"{m.group('scheme')}{REDACTED}@", value)


def _is_placeholder(value: str) -> bool:
    v = value.strip().lower()
    return v in PLACEHOLDER_SECRETS or any(m in v for m in PLACEHOLDER_MARKERS)


class ConfigError(RuntimeError):
    """Raised when configuration is invalid. Carries every problem at once.

    Reporting one error per run turns fixing a misconfigured deployment into a
    guessing game, so validation collects all of them before raising.

    Subclasses RuntimeError deliberately: bad configuration is a startup
    failure, and create_app already refused to boot with ``RuntimeError`` for
    exactly these cases. Callers (and tests) that catch RuntimeError keep
    working whether the refusal comes from here or from create_app.
    """

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("Invalid configuration:\n" + "\n".join(f"  - {e}" for e in errors))


# --------------------------------------------------------------------------
# Parsers. Each raises ValueError with a message naming the accepted values —
# silently coercing an unknown value to a default is how a production system
# ends up with registration open because someone wrote "EDIBL_ALLOW_REGISTRATION=maybe".
# --------------------------------------------------------------------------

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def parse_bool(raw: str) -> bool:
    v = str(raw).strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise ValueError(
        f"expected a boolean, got {raw!r}. Accepted: "
        f"{', '.join(sorted(_TRUE))} (true) / {', '.join(sorted(_FALSE))} (false)"
    )


def int_between(low: int, high: int) -> Callable[[str], int]:
    def parse(raw: str) -> int:
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            raise ValueError(f"expected an integer, got {raw!r}")
        if not (low <= value <= high):
            raise ValueError(f"expected an integer between {low} and {high}, got {value}")
        return value
    return parse


def float_between(low: float, high: float) -> Callable[[str], float]:
    def parse_float(raw: str) -> float:
        try:
            value = float(str(raw).strip())
        except (TypeError, ValueError):
            raise ValueError(f"expected a number, got {raw!r}")
        if not (low <= value <= high):
            raise ValueError(f"expected a number between {low} and {high}, got {value}")
        return value
    return parse_float


def one_of(*allowed: str) -> Callable[[str], str]:
    def parse(raw: str) -> str:
        v = str(raw).strip()
        if v not in allowed:
            shown = ", ".join(repr(a) if a else "'' (disabled)" for a in allowed)
            raise ValueError(f"expected one of {shown}, got {v!r}")
        return v
    return parse


def provider_choice(*allowed: str) -> Callable[[str], str]:
    """Like :func:`one_of`, but case- and whitespace-insensitive.

    Deliberately more lenient than ``one_of``: the previous code lowercased the
    provider name at the point of use (``Config.LLM_PROVIDER`` did
    ``.strip().lower()``), so
    ``EDIBL_LLM_PROVIDER=Ollama`` works today. A strict parser would turn a
    working deployment into a container that refuses to boot on upgrade, which
    is not an acceptable trade for tidiness. Garbage is still rejected.
    """
    def parse(raw: str) -> str:
        v = str(raw).strip().lower()
        if v not in allowed:
            shown = ", ".join(repr(a) if a else "'' (disabled)" for a in allowed)
            raise ValueError(f"expected one of {shown}, got {raw!r}")
        return v
    return parse


def csv_list(raw: str) -> tuple[str, ...]:
    return tuple(p.strip() for p in str(raw).split(",") if p.strip())


def normalize_db_scheme(url: str) -> str:
    """Rewrite ``postgres://`` and bare ``postgresql://`` to ``postgresql+psycopg://``.

    Pure rewriting, no validation, and an unrecognised scheme passes through
    untouched. ``services/db_copy`` needs exactly this: it must inspect the
    normalized URL and raise its own curated ``DbCopyError`` for a non-Postgres
    target, rather than have a raw ValueError cross the API boundary.
    :func:`normalize_db_url` layers validation on top for everyone else.
    """
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def normalize_db_url(url: str) -> str:
    """Validate a database URL's scheme+driver and normalize it.

    Edibl supports exactly two backends: SQLite and PostgreSQL via psycopg
    (v3, the installed driver). A bare ``postgresql://`` defaults to psycopg2
    (NOT installed) and would crash with a cryptic ImportError at first query,
    so we normalize it to ``postgresql+psycopg://``. ``postgres://`` (Heroku
    style) is accepted and normalized too. Any other scheme or Postgres driver
    raises ValueError. Applied at the point of use, so it guards the env
    DATABASE_URL and the shared-Postgres DSN alike.
    """
    url = normalize_db_scheme(url)
    scheme = url.split("://", 1)[0].lower()
    base, _, driver = scheme.partition("+")
    if base == "sqlite":
        return url
    if base == "postgresql":
        if not driver:
            return "postgresql+psycopg" + url[len("postgresql"):]
        if driver != "psycopg":
            raise ValueError(
                f"unsupported Postgres driver '+{driver}'. Edibl ships psycopg "
                "(v3); use postgresql+psycopg://…"
            )
        return url
    raise ValueError(
        f"unsupported database scheme {scheme!r}. Only sqlite:// and "
        "postgresql+psycopg:// are supported."
    )


def as_str(raw: str) -> str:
    return str(raw)


_UNSET = object()


@dataclass(frozen=True)
class Field:
    name: str                      # without the EDIBL_ prefix
    parse: Callable[[str], Any]
    default: Any
    doc: str
    secret: bool = False
    ha_option: str | None = None   # matching key in options.json
    # Default applied when running INSIDE Home Assistant and the option key is
    # absent from options.json. Some settings are correctly permissive
    # standalone and correctly restrictive as an add-on; the deleted shell block
    # encoded exactly that, and dropping it silently flipped a default open.
    ha_default: Any = _UNSET
    restart_required: bool = True
    supports_file: bool = False    # honours EDIBL_<NAME>_FILE (Docker secrets)

    @property
    def env_var(self) -> str:
        return f"EDIBL_{self.name}"


# --------------------------------------------------------------------------
# THE INVENTORY. Adding a setting anywhere else is a bug that CI will catch.
#
# This covers every value the Flask app reads AND every value the standalone
# scripts read (mcp_server.py, ha_discovery.py, run.py). Those run as separate
# processes that never import Config, which is exactly why they used to drift —
# mcp_server.py had its own boolean parser for MCP_EXPOSE_EXTERNAL.
# --------------------------------------------------------------------------
FIELDS: tuple[Field, ...] = (
    # --- storage ---
    Field("DATA_DIR", as_str, "./data",
          "Directory for the SQLite database, uploads and persisted secrets."),
    Field("DATABASE_URL", as_str, "",
          "Full SQLAlchemy URL. Blank = SQLite inside DATA_DIR. Postgres is "
          "supported: postgresql+psycopg://user:pass@host:5432/dbname.",
          secret=True, ha_option="database_url", supports_file=True),
    Field("MIGRATE_FROM_SQLITE", parse_bool, False,
          "One-shot: when DATABASE_URL points at an EMPTY Postgres and a local "
          "SQLite database exists, copy the SQLite data across at startup.",
          ha_option="migrate_from_sqlite"),
    Field("USE_SHARED_POSTGRES", parse_bool, False,
          "Home Assistant only: discover the Shared PostgreSQL add-on and use a "
          "database it provisions for Edibl. Ignored when DATABASE_URL is set.",
          ha_option="use_shared_postgres"),
    Field("POSTGRES_PROVISION_TOKEN", as_str, "",
          "Token for the Shared PostgreSQL add-on's provisioning API. Blank "
          "auto-obtains it via discovery.",
          secret=True, ha_option="postgres_provision_token"),

    # --- security ---
    Field("SECRET_KEY", as_str, "",
          "JWT signing key. Blank = generated once and persisted in DATA_DIR. "
          "Deliberately has no add-on option: a key that changed per boot would "
          "log every user out and void every API token on each restart.",
          secret=True, supports_file=True),
    Field("JWT_HOURS", int_between(1, 24 * 365), 72,
          "How long an issued token stays valid, in hours."),
    Field("DISABLE_AUTH", parse_bool, False,
          "Bind every request to a single local user. ONLY safe behind an "
          "authenticating proxy such as Home Assistant ingress.",
          ha_option="disable_auth"),
    Field("ALLOW_REGISTRATION", parse_bool, True,
          "Allow anyone who can reach the app to create an account."),
    Field("MIN_PASSWORD_LENGTH", int_between(1, 128), 8,
          "Minimum password length enforced on register / change-password."),
    Field("WORKER_ENABLED", parse_bool, True,
          "Run the in-process background-job worker thread (async AI tooling)."),
    Field("SEED_DEFAULTS", parse_bool, True,
          "Seed a new database with the default locations, units and categories."),

    # --- network / proxy ---
    Field("PORT", int_between(1, 65535), 7746, "HTTP port for the app."),
    Field("CORS_ORIGINS", csv_list, (),
          "Comma-separated origins allowed to make credentialed cross-origin "
          "requests. Empty = same-origin only (correct for normal deployments)."),
    Field("PROXY_HOPS", int_between(0, 10), 0,
          "How many reverse proxies sit in front. 0 = do not trust "
          "X-Forwarded-* headers at all."),
    Field("RATELIMIT_ENABLED", parse_bool, True,
          "Enable request rate limiting (disabled automatically under tests)."),

    # --- LLM assistant ---
    Field("LLM_PROVIDER", provider_choice("", "openai", "ollama", "claude", "homeassistant"),
          "", "Which LLM backend the assistant uses. Blank = rules only.",
          ha_option="llm_provider"),
    Field("LLM_BASE_URL", as_str, "",
          "Base URL of the LLM server (local Ollama, an OpenAI-compatible "
          "gateway, or blank for the provider default). "
          "Only used for EDIBL_LLM_PROVIDER when that is set.",
          ha_option="llm_base_url"),
    Field("LLM_ALLOW_INSECURE_LAN", parse_bool, False,
          "Owner opt-in: allow a plain-HTTP LLM base URL on the private LAN "
          "(10/8, 172.16/12, 192.168/16, fc00::/7) or the 100.64/10 CGNAT space "
          "Tailscale uses. Off by default — HTTPS is required for public "
          "hosts, and link-local (cloud metadata) is always refused.",
          ha_option="llm_allow_insecure_lan"),
    Field("ALLOW_INSECURE_HTTP", parse_bool, False,
          "Operator override for the SSRF guard: accept a plain-HTTP LLM base "
          "URL for any host, including a publicly reachable one (e.g. an "
          "endpoint behind a TLS-terminating proxy). Off by default — with it "
          "on, prompts and the API key travel unencrypted. Link-local (cloud "
          "metadata) addresses stay refused; the narrower LAN opt-in "
          "EDIBL_LLM_ALLOW_INSECURE_LAN is separate."),
    Field("LLM_API_KEY", as_str, "", "API key for the configured LLM provider. "
          "Only sent to EDIBL_LLM_BASE_URL, or that provider's default when "
          "blank; a base URL set in the UI needs its own key.",
          secret=True, supports_file=True, ha_option="llm_api_key"),
    Field("LLM_MODEL", as_str, "", "Model name for the configured LLM provider.",
          ha_option="llm_model"),
    Field("LLM_AGENT_ID", as_str, "",
          "Only for the `homeassistant` provider: which HA conversation agent to "
          "target (e.g. conversation.ollama). Blank = HA's default agent.",
          ha_option="llm_agent_id"),
    Field("LLM_TIMEOUT", int_between(1, 600), 60,
          "Per-request timeout for LLM provider calls, in seconds."),
    Field("LLM_MAX_STEPS", int_between(1, 50), 6,
          "Maximum tool-calling rounds the assistant may take per message."),
    Field("AI_CONFIDENCE_THRESHOLD", float_between(0.0, 1.0), 0.8,
          "Auto-categorization: a proposal at/above this model-reported "
          "confidence is applied automatically; below it goes to review."),
    Field("OLLAMA_SEARCH_KEY", as_str, "",
          "Ollama API key (ollama.com) for the hosted web search used to write "
          "product descriptions. Blank = enrichment is off.",
          secret=True, supports_file=True, ha_option="ollama_search_key"),

    # --- barcode enrichment ---
    Field("BARCODE_LOOKUP", parse_bool, False,
          "Look an unknown scanned barcode up in Open Food Facts. Off by "
          "default because it makes outbound network calls.",
          ha_option="barcode_lookup"),
    Field("BARCODE_DB_URL", as_str, "https://api.upcitemdb.com/prod/trial/lookup",
          "Product barcode database for non-food codes."),
    Field("BARCODE_DB_KEY", as_str, "",
          "API key for the barcode database. Blank uses the keyless trial tier.",
          secret=True, supports_file=True, ha_option="barcode_db_key"),

    # --- companion apps ---
    Field("MYMEAL_URL", as_str, "",
          "Base URL of a companion myMeal instance. Blank disables the "
          "integration. Also settable in the UI, which is remembered."),
    Field("MYMEAL_TOKEN", as_str, "",
          "API token Edibl presents to myMeal. Only sent to EDIBL_MYMEAL_URL; "
          "a URL set in the UI needs its own token.", secret=True, supports_file=True),
    Field("HOMEHOARD_URL", as_str, "",
          "Base URL of a companion HomeHoard instance. Blank disables it."),
    Field("HOMEHOARD_TOKEN", as_str, "",
          "API token Edibl presents to HomeHoard.", secret=True, supports_file=True),

    # --- MCP (Home Assistant Assist) ---
    Field("MCP_ENABLED", parse_bool, True,
          "Run the MCP server so Home Assistant Assist can use Edibl as a tool.",
          ha_option="mcp_enabled"),
    Field("MCP_HOST", as_str, "0.0.0.0", "Bind address for the MCP server."),
    Field("MCP_PORT", int_between(1, 65535), 7767, "Port for the MCP server (SSE)."),
    Field("MCP_BIND", as_str, "",
          "Host address the MCP port is published on (docker-compose.yml maps it; "
          "blank there = 127.0.0.1, this host only). With any other address and "
          "DISABLE_AUTH on, the MCP server does not start without a credential: set "
          "EDIBL_MCP_SERVER_TOKEN or create a Full- or MCP-scoped API key."),
    Field("MCP_API", as_str, "",
          "Backend API URL the MCP server calls. Blank = derived from PORT."),
    Field("MCP_API_TOKEN", as_str, "",
          "Token the MCP server uses when app auth is enabled.",
          secret=True, supports_file=True),
    Field("MCP_SERVER_TOKEN", as_str, "",
          "Bearer token Home Assistant must present to reach the MCP server.",
          secret=True, supports_file=True, ha_option="mcp_server_token"),
    Field("MCP_EXPOSE_EXTERNAL", parse_bool, False,
          "Reach the MCP server from OUTSIDE Home Assistant. When on, every "
          "request must present a Full- or MCP-scoped API key, and the server "
          "refuses to start until such a key exists — so it is never open.",
          ha_option="mcp_expose_external"),

    Field("MCP_DEBUG_TOOLS", parse_bool, False,
          "Expose read-only debugging tools over MCP (recent logs, error "
          "summary, metrics, diagnostics) so an AI client can investigate a "
          "problem. Off by default. When on, those tools require an API key "
          "with the 'debug' scope — ALWAYS, including on the Home Assistant "
          "network, because logs contain login emails and tracebacks that can "
          "carry a database password. No debug key exists = not served at all.",
          ha_option="mcp_debug_tools"),

    # --- misc ---
    Field("MAX_UPLOAD_MB", int_between(1, 1024), 25, "Maximum upload size in MB."),
    Field("CURRENCY", as_str, "usd",
          "Currency code used to display prices (e.g. usd, eur, gbp)."),
    Field("FRONTEND_DIST", as_str, "",
          "Path to the built SPA. Blank = the location baked into the image."),
    Field("DEBUG", parse_bool, False,
          "Flask debug mode. NEVER enable in production — it exposes an "
          "interactive debugger that executes arbitrary code."),

    # --- logging ---
    Field("LOG_LEVEL", one_of("DEBUG", "INFO", "WARNING", "ERROR"), "INFO",
          "Application log level. Applies to both the app and gunicorn.",
          ha_option="log_level"),
    Field("SLOW_REQUEST_MS", int_between(0, 600000), 1000,
          "Log a line for any request slower than this many milliseconds. 0 "
          "logs every request, which fills the log on a busy instance — the "
          "gunicorn access log already covers the ordinary case."),
)

FIELDS_BY_NAME = {f.name: f for f in FIELDS}


@dataclass(frozen=True)
class Settings:
    """Resolved, validated configuration. Immutable after startup."""

    values: dict[str, Any]
    warnings: tuple[str, ...] = ()
    sources: dict[str, str] = field(default_factory=dict)

    def __getattr__(self, item: str) -> Any:
        try:
            return object.__getattribute__(self, "values")[item]
        except KeyError:
            raise AttributeError(item)

    def __getitem__(self, item: str) -> Any:
        return self.values[item]

    # -- derived -----------------------------------------------------------
    @property
    def data_dir(self) -> str:
        return os.path.abspath(self.values["DATA_DIR"])

    @property
    def jwt_expires(self) -> timedelta:
        return timedelta(hours=self.values["JWT_HOURS"])

    @property
    def max_upload_bytes(self) -> int:
        return self.values["MAX_UPLOAD_MB"] * 1024 * 1024

    @property
    def sqlalchemy_uri(self) -> str:
        # Explicit URL always wins. Stripped first: a whitespace-only value is
        # "unset", not a URL whose scheme happens to be blank.
        explicit = (self.values["DATABASE_URL"] or "").strip()
        if explicit:
            # Wrapped: an unusable database URL is a configuration failure, and
            # ConfigError is a RuntimeError, so callers see one refusal type
            # whether it came from validation or from here (this path is also
            # reached with validate=False). normalize_db_url names only the
            # scheme/driver, never the URL, so no credential is echoed.
            try:
                return normalize_db_url(explicit)
            except ValueError as exc:
                raise ConfigError([f"EDIBL_DATABASE_URL: {exc}"]) from None
        # Shared PostgreSQL: the entrypoint's provisioning step (pg_provision)
        # writes the discovered DSN here; read it rather than routing a runtime
        # value through the env/options precedence chain.
        if self.values["USE_SHARED_POSTGRES"]:
            try:
                with open(os.path.join(self.data_dir, ".database_url")) as fh:
                    url = fh.read().strip()
                if url:
                    # Same wrapping as the explicit URL above: a provisioned DSN
                    # we cannot load is a configuration failure, not a stray
                    # ValueError from a helper. The message names only the
                    # scheme/driver, never the DSN, which embeds a password.
                    try:
                        return normalize_db_url(url)
                    except ValueError as exc:
                        raise ConfigError(
                            [f"the provisioned database DSN: {exc}"]) from None
            except OSError:
                # The provisioned-DSN file is optional: absent/unreadable simply
                # means "not provisioned yet", so fall through to the SQLite
                # default rather than failing startup.
                pass
        return f"sqlite:///{os.path.join(self.data_dir, 'edibl.db')}"

    @property
    def mcp_api(self) -> str:
        return self.values["MCP_API"] or f"http://127.0.0.1:{self.values['PORT']}/api/v1"

    @property
    def ai_enabled(self) -> bool:
        """Whether the LLM assistant is configured. Blank provider = rules-only,
        which is a supported mode, not a misconfiguration."""
        return bool(self.values["LLM_PROVIDER"])

    def redacted(self) -> dict[str, Any]:
        """Effective settings with every secret replaced. Safe to print/log."""
        out: dict[str, Any] = {}
        for f in FIELDS:
            value = self.values[f.name]
            if f.secret and value:
                value = REDACTED
            elif isinstance(value, tuple):
                value = list(value)
            elif isinstance(value, str) and value:
                # Applies to EVERY string field, not a hand-listed set of URL
                # fields: a list would go stale the moment someone adds one.
                value = strip_url_credentials(value)
            out[f.name] = value
        return out


# --------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------

def load_ha_options(path: str = "/data/options.json") -> dict[str, Any]:
    """Read Home Assistant add-on options. Parsed ONCE, here, and nowhere else.

    A malformed file is reported rather than swallowed: an add-on that silently
    ignores its own options is indistinguishable from one that is broken.
    """
    if not os.path.isfile(path):
        return {}
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError([f"{path} could not be read as JSON: {exc}"])
    if not isinstance(data, dict):
        raise ConfigError([f"{path} must contain a JSON object, got {type(data).__name__}"])
    return data


def _read_secret_file(path: str, name: str, errors: list[str]) -> str | None:
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError as exc:
        errors.append(f"{name}: cannot read secret file {path!r}: {exc}")
        return None


def load_settings(
    env: dict[str, str] | None = None,
    overrides: dict[str, Any] | None = None,
    ha_options: dict[str, Any] | None = None,
    ha_options_path: str = "/data/options.json",
    validate: bool = True,
) -> Settings:
    """Resolve settings from all sources. Pure: no I/O beyond reading inputs.

    Raises ConfigError listing EVERY problem found, so a misconfigured deploy
    is fixed in one pass rather than one error at a time.
    """
    env = os.environ if env is None else env
    overrides = overrides or {}
    if ha_options is None:
        ha_options = load_ha_options(ha_options_path)
    in_ha = bool(ha_options)

    errors: list[str] = []
    warnings: list[str] = []
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}

    for f in FIELDS:
        raw: Any = None
        source = "default"

        # 4. defaults  <  3. environment  <  2. HA options  <  1. overrides
        if f.supports_file and env.get(f.env_var + "_FILE"):
            content = _read_secret_file(env[f.env_var + "_FILE"], f.env_var, errors)
            if content is not None:
                raw, source = content, "file"
        if raw is None and f.env_var in env and env[f.env_var] != "":
            raw, source = env[f.env_var], "env"
        if f.ha_option and f.ha_option in ha_options:
            ha_raw = ha_options[f.ha_option]
            # An empty string in options.json means "not set" (the HA UI writes
            # "" for a cleared optional field), so it must not beat a default.
            if ha_raw != "" or f.default == "":
                raw, source = ha_raw, "ha_option"
        elif in_ha and f.ha_default is not _UNSET:
            raw, source = f.ha_default, "ha_default"
        if f.name in overrides:
            raw, source = overrides[f.name], "override"

        if raw is None:
            values[f.name] = f.default
            sources[f.name] = "default"
            continue

        # Overrides may pass already-typed values (a test passing DEBUG=True).
        if source == "override" and not isinstance(raw, str):
            values[f.name] = raw
            sources[f.name] = source
            continue
        if source == "ha_default":
            values[f.name] = raw
            sources[f.name] = source
            continue
        # options.json is typed JSON: a real bool stays a bool.
        if source == "ha_option" and isinstance(raw, bool) and f.parse is parse_bool:
            values[f.name] = raw
            sources[f.name] = source
            continue

        try:
            values[f.name] = f.parse(raw)
            sources[f.name] = source
        except ValueError as exc:
            shown = REDACTED if f.secret else repr(raw)
            errors.append(f"{f.env_var} (from {source}, value {shown}): {exc}")
            values[f.name] = f.default
            sources[f.name] = "default"

    if errors:
        raise ConfigError(errors)

    # validate=False resolves values without the cross-field rules. Used by
    # Config.sqlalchemy_uri(), which answers "which database?" for the bare
    # `alembic` CLI — a recovery path that must not abort because CORS_ORIGINS
    # or SECRET_KEY is unrelatedly wrong.
    if validate:
        _validate_semantics(values, sources, in_ha, errors, warnings)
        if errors:
            raise ConfigError(errors)

    return Settings(values=values, warnings=tuple(warnings), sources=sources)


def _validate_semantics(values, sources, in_ha, errors, warnings) -> None:
    """Cross-field rules. This is where unsafe COMBINATIONS are caught.

    Individually valid settings can combine into an unambiguously unsafe
    deployment; those fail closed. Suspicious-but-legitimate ones warn.
    """
    # --- the signing secret ---
    secret = values["SECRET_KEY"]
    # Only when authentication is on. With DISABLE_AUTH the key signs nothing an
    # attacker can use, and refusing to boot would break the documented
    # behind-ingress deployment (see test_default_secret_allowed_when_auth_disabled).
    #
    # There is deliberately NO "relaxed inside Home Assistant" case: create_app
    # enforces the same length unconditionally when auth is on, so relaxing it
    # here made config_check pass a configuration the app then refused to start
    # on — the gate reporting "valid" and the container dying seconds later is
    # the exact failure the gate exists to prevent. A BLANK secret is generated
    # and persisted, and short-circuits before either check.
    if secret and not values["DISABLE_AUTH"]:
        if _is_placeholder(secret):
            errors.append(
                "EDIBL_SECRET_KEY is a known placeholder value. Generate one with: "
                "python3 -c 'import secrets;print(secrets.token_urlsafe(32))'"
            )
        elif len(secret) < MIN_SECRET_LENGTH:
            errors.append(
                f"EDIBL_SECRET_KEY is only {len(secret)} characters; at least "
                f"{MIN_SECRET_LENGTH} are required when authentication is enabled."
            )

    # --- auth mode ---
    if values["DISABLE_AUTH"]:
        if values["ALLOW_REGISTRATION"]:
            warnings.append(
                "DISABLE_AUTH is on, so ALLOW_REGISTRATION has no effect "
                "(every request is already the same local user)."
            )
        if not in_ha and values["PROXY_HOPS"] == 0:
            warnings.append(
                "DISABLE_AUTH is on outside Home Assistant with PROXY_HOPS=0. "
                "Every request will be treated as an authenticated local user. This "
                "is only safe if something in front of Edibl authenticates "
                "callers — set EDIBL_PROXY_HOPS to confirm a proxy is present."
            )
        if values["CORS_ORIGINS"]:
            errors.append(
                "DISABLE_AUTH=true together with EDIBL_CORS_ORIGINS is unsafe: it lets "
                "another website drive this API as the local user. Remove CORS_ORIGINS "
                "or enable authentication."
            )

    # --- debug ---
    if values["DEBUG"]:
        if in_ha:
            errors.append("EDIBL_DEBUG cannot be enabled in the Home Assistant add-on.")
        else:
            warnings.append(
                "EDIBL_DEBUG is on. The Werkzeug debugger executes arbitrary code — "
                "never expose this to an untrusted network."
            )

    # --- CORS ---
    if "*" in values["CORS_ORIGINS"]:
        errors.append(
            "EDIBL_CORS_ORIGINS may not contain '*': credentialed requests from any "
            "origin would be permitted. List explicit origins instead."
        )
    for origin in values["CORS_ORIGINS"]:
        if not re.match(r"^https?://", origin):
            errors.append(
                f"EDIBL_CORS_ORIGINS entry {origin!r} must start with http:// or https://")

    # --- LLM coherence. Warnings only: the assistant is optional, and a
    # missing key must never stop the pantry app from serving. ---
    provider = values["LLM_PROVIDER"]
    if provider in ("openai", "claude") and not values["LLM_API_KEY"]:
        warnings.append(
            f"LLM_PROVIDER={provider} but EDIBL_LLM_API_KEY is not set. The "
            "assistant will fall back to rules-only; the rest of the app is "
            "unaffected."
        )
    if provider == "homeassistant" and values["LLM_BASE_URL"]:
        warnings.append(
            "LLM_PROVIDER=homeassistant ignores EDIBL_LLM_BASE_URL — the agent is "
            "reached through the Supervisor, not a URL."
        )
    if values["LLM_AGENT_ID"] and provider != "homeassistant":
        warnings.append(
            "EDIBL_LLM_AGENT_ID only applies to the homeassistant provider and is "
            f"inert with LLM_PROVIDER={provider or 'unset'}."
        )

    # A base URL that isn't a URL is a warning, not a fatal: the assistant is
    # optional, and taking the whole pantry app down for it is the worse outcome.
    base_url = values["LLM_BASE_URL"]
    if base_url and not re.match(r"^https?://", base_url):
        warnings.append(
            f"EDIBL_LLM_BASE_URL={base_url!r} does not start with http:// or "
            "https://; the assistant will fail to connect."
        )

    # --- database ---
    uri = (values["DATABASE_URL"] or "").strip()
    if uri:
        try:
            normalize_db_url(uri)
        except ValueError as exc:
            errors.append(f"EDIBL_DATABASE_URL: {exc}")
    if values["MIGRATE_FROM_SQLITE"] and not uri and not values["USE_SHARED_POSTGRES"]:
        warnings.append(
            "MIGRATE_FROM_SQLITE is on but no Postgres target is configured "
            "(EDIBL_DATABASE_URL is blank and USE_SHARED_POSTGRES is off), so there "
            "is nothing to migrate to and the setting is inert."
        )

    # --- MCP ---
    if values["MCP_ENABLED"] and values["MCP_PORT"] == values["PORT"]:
        errors.append(
            f"EDIBL_MCP_PORT and EDIBL_PORT are both {values['PORT']}; "
            "the MCP server and the web app cannot share a port."
        )
    if values["MCP_EXPOSE_EXTERNAL"] and not values["MCP_ENABLED"]:
        warnings.append(
            "MCP_EXPOSE_EXTERNAL is on but MCP_ENABLED is off, so no MCP server "
            "runs and the setting is inert."
        )
    if (values["MCP_ENABLED"] and values["DISABLE_AUTH"]
            and published_beyond_host(values["MCP_BIND"])
            and not values["MCP_SERVER_TOKEN"]):
        warnings.append(
            "EDIBL_MCP_BIND publishes the MCP port beyond this host while "
            "DISABLE_AUTH is on. The MCP server will not start unless you set "
            "EDIBL_MCP_SERVER_TOKEN or a Full- or MCP-scoped API key exists."
        )


def published_beyond_host(bind: str) -> bool:
    """Is a port published on `bind` reachable from other machines? Blank means
    nobody said it is published. Anything not certainly loopback counts."""
    host = bind.strip().strip("[]").lower()
    if not host or host == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True     # a hostname


# --------------------------------------------------------------------------
# Secret persistence
# --------------------------------------------------------------------------

def ensure_secret_key(supplied: str, data_dir: str) -> tuple[str, bool]:
    """Return (secret, was_generated), persisting a generated one.

    A signing key regenerated on every restart logs every user out and voids
    every issued API token — including MCP keys — which looks like data loss
    rather than a config problem. The entrypoint used to default EDIBL_SECRET_KEY
    to `head -c 32 /dev/urandom`, so that happened on EVERY container start. If
    the operator does not supply one we generate it ONCE and persist it beside
    the database, so restarts are non-events.

    A supplied value is returned untouched — including a known placeholder, so
    the caller's fail-closed check still sees (and rejects) it.
    """
    if supplied:
        return supplied, False

    path = os.path.join(data_dir, ".secret_key")
    try:
        with open(path) as fh:
            existing = fh.read().strip()
    except OSError:
        existing = ""
    if existing:
        return existing, False

    generated = secrets.token_urlsafe(48)
    os.makedirs(data_dir, exist_ok=True)
    # os.open with the mode, not open()+chmod: the latter creates the file
    # umask-permissioned and briefly world-readable before the chmod lands.
    # Matches pg_provision.py / integration_token.py; the signing key is the
    # one secret that most needs it.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(generated)
    return generated, True
