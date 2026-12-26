"""The foodcore seam: the ONLY module in Edibl that imports foodcore.

Two questions Edibl could not answer, both of which need a *specific food* and
reference data rather than arithmetic:

* **"How much does a cup of this weigh?"** ``quantity.convert`` converts freely
  within a dimension and refuses across one, by design — it has no food, so it
  has no density, and inventing one is how 2 kg of flour silently becomes 2
  litres. With a food in hand, foodcore answers from USDA portion weights.
* **"What does this label declare about allergens?"** A barcode scan reads
  Open Food Facts, which publishes declared allergens and precautionary
  "may contain" traces. Edibl was throwing both away.

Everything else in Edibl keeps calling ``quantity.convert_for_food`` and
``barcode._from_off``. This module is the single place that knows foodcore
exists, so the library can be upgraded, swapped or removed without touching a
caller, and only foodcore's **documented public API** is used here
(``load_dataset``, ``Dataset.resolve_food``/``food_record``, ``convert``,
``allergens``' record types and ``allergen_ruleset``, ``rule_version``). Its
internals are explicitly not a contract.

Three rules this module exists to enforce
-----------------------------------------
1. **No foodcore, no change.** An absent library, a missing dataset asset, an
   unreadable temp dir: every failure degrades to exactly today's behaviour
   (``None`` / no allergen block) and none of them raises. Edibl worked without
   any of this yesterday.
2. **A refusal is not a zero.** foodcore returns ``Unresolved`` with a reason
   rather than a plausible number. Every refusal becomes ``None`` here — never
   0, never a fallback guess.
3. **foodcore's allergen verdicts are kept SEPARATE from Edibl's own
   ``FoodConcept.allergens``** — see ``allergens_from_declarations``.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from functools import lru_cache

from ..logsafe import scrub

_LOGGER = logging.getLogger("edibl.food_reference")

# Where the dataset foodcore ships is expanded to.
#
# EPHEMERAL on purpose. The obvious home is DATA_DIR — the only durable path an
# add-on has — but Home Assistant backs that up wholesale, and this is ~10 MB
# regenerable from a 2.5 MB asset already inside the image. Paying the
# expansion once per container start is plainly better than adding 10 MB to
# every snapshot a user ever takes of data they already have.
#: The expanded file is named after the CONTENT of the asset, not the USDA
#: release it came from.
#:
#: It used to be the release name, which is not the build. foodcore 0.2.x
#: rebuilt that same release with different nutrient ids and a new dataset
#: SCHEMA, so a stale expansion from 0.1.x stayed in the cache looking
#: perfectly usable. myMeal hit this on its own upgrade and silently reported
#: "no data" for every nutrient; here it would raise instead, because 0.2.x
#: checks the schema — louder, but still broken until somebody cleared /tmp by
#: hand.
#:
#: A content hash is the only key that changes exactly when the data changes.
#: Costs one digest of the asset per process; superseded expansions are swept
#: on the way past so the cache cannot grow a 24 MB file per release forever.
#:
#: Ported from myMeal, in the SAME session this time. The sibling rule exists
#: because this estate keeps fixing a thing in one app and leaving the other.
_SHIPPED_STEM = "usda-sr-legacy"
_DIGESTS: dict[str, str] = {}


def _asset_digest(source: str) -> str:
    """Short content hash of the shipped asset, memoised per path."""
    import hashlib

    cached = _DIGESTS.get(source)
    if cached:
        return cached
    h = hashlib.sha256()
    with open(source, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    _DIGESTS[source] = h.hexdigest()[:12]
    return _DIGESTS[source]


def _sweep_superseded(directory: str, keep: str) -> None:
    """Delete expansions of OTHER builds. Never raises; best effort."""
    try:
        for name in os.listdir(directory):
            if name.startswith(f"{_SHIPPED_STEM}-") and name != keep:
                try:
                    os.unlink(os.path.join(directory, name))
                except OSError:
                    pass
    except OSError:
        pass
# A private directory, per euid, inside the system temp dir. The path has to be
# PREDICTABLE so gunicorn's workers share one expansion instead of paying the
# 10 MB each — but a predictable name in a world-writable directory is also
# somewhere another local user can leave a file, or a symlink, for us to open as
# our reference data, which would quietly change every weight the app reports.
# In the add-on /tmp belongs to the container; a standalone install shares the
# host's. So: 0700, and used only while it is still a directory we own that
# nobody else can reach. The euid suffix keeps a root-created directory from
# locking out the unprivileged server (the container starts as root and drops).
_EXPANSION_DIR = "edibl-foodcore"

# foodcore provenance methods a bare float may carry. "estimated" is excluded:
# it means a convention stood in for a measurement, and a float cannot say so.
# "inferred" likewise — Edibl has no way to show either as anything but a fact.
# One narrow exception, `_ASSUMED_STATE` below.
_TRUSTED_METHODS = frozenset({"measured", "declared", "calculated"})

# foodcore marks a PUBLISHED weight it read "as is" (powdered sugar unsifted,
# cream unwhipped) with this in the provenance source id. Up to 0.2.4 the same
# rows came back "calculated", so refusing them would lose weights Edibl already
# used. It is matched on the marker, never by trusting "inferred" as a whole:
# that would also let in rice and lentils, where raw or cooked is a guess.
_ASSUMED_STATE = "?assumed="

# A bound on the resolution cache. Food names come from user-supplied product
# text once there is a caller, so this must not be able to grow without limit;
# the dataset has ~7,800 foods, so the cap is generous and the clear is cheap.
_FOOD_CACHE_MAX = 2048

# How long a failed dataset open is remembered before it is retried. Long
# enough that a permanent failure costs one attempt a minute instead of one per
# call, short enough that a transient one heals without a restart.
_RETRY_AFTER_S = 60.0

_lock = threading.Lock()
_dataset_cache: dict[str, object] = {}
_dataset_failed_at: dict[str, float] = {}
_food_cache: dict[str, object] = {}
# Keyed lookups cache SEPARATELY from name resolutions. One dict holding both
# would be two keyspaces sharing a namespace: a product named "key:usda:169640"
# and the key "usda:169640" are different questions, and any prefix scheme that
# merges them can be collided by a name a user is free to type. Separate dicts
# make that impossible rather than unlikely.
_key_cache: dict[str, object] = {}


def reset_cache() -> None:
    """Drop the cached dataset handle, failures and resolutions (tests)."""
    with _lock:
        _dataset_cache.clear()
        _dataset_failed_at.clear()
        _food_cache.clear()
        _key_cache.clear()
    _off_allergen_states.cache_clear()
    _name_cached.cache_clear()
    _suggest_cached.cache_clear()


def _expansion_dir() -> str:
    """Our private 0700 expansion directory, or "" when it is not ours alone.

    Refuses rather than repairs: a directory at this path that we do not own, or
    that anyone else can write, is not a situation to silently take over. ""
    costs the conversion refinement, which is the behaviour that preceded it.
    """
    import stat
    import tempfile

    path = os.path.join(tempfile.gettempdir(), f"{_EXPANSION_DIR}-{os.geteuid()}")
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        # scrub: the path is composed from $TMPDIR, which is operator-supplied
        # and must not be able to forge a log line.
        _LOGGER.warning("could not create the food reference cache directory "
                        "(%s); food-aware conversion is unavailable", scrub(exc))
        return ""
    try:
        # lstat, not stat: a symlink planted here must be seen as a symlink
        # rather than followed to whatever it points at.
        st = os.lstat(path)
    except OSError:
        return ""
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
            or st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
        _LOGGER.warning("the food reference cache directory is not private to this "
                        "user; food-aware conversion is unavailable")
        return ""
    return path


def _shipped_dataset_path() -> str:
    """The expanded dataset foodcore ships, expanding it on first use. "" if absent.

    foodcore ships the USDA SR Legacy snapshot gzipped (2.5 MB against ~10 MB),
    because a frozen CC0 release is better committed than downloaded during a
    build that would then depend on a third party being reachable. SQLite cannot
    read a gzip stream, so it is expanded once and opened thereafter.

    Every failure degrades to "" — no food-aware answers, i.e. today's
    behaviour — and never raises.
    """
    import gzip
    import shutil
    import stat
    import zlib

    try:
        import foodcore
    except Exception:  # noqa: BLE001 - the library being absent is a valid deployment
        return ""

    # Package DATA, not a sibling directory: foodcore is pip-installed, so the
    # asset travels inside the package. Deriving the path from a repo layout
    # works in a checkout and silently finds nothing once installed.
    source = os.path.join(os.path.dirname(os.path.abspath(foodcore.__file__)),
                          "data", "usda-sr-legacy-2018-04.sqlite.gz")
    if not os.path.isfile(source):
        return ""

    directory = _expansion_dir()
    if not directory:
        return ""

    name = f"{_SHIPPED_STEM}-{_asset_digest(source)}.sqlite"
    _sweep_superseded(directory, name)
    target = os.path.join(directory, name)
    try:
        st = os.lstat(target)
        if stat.S_ISREG(st.st_mode) and st.st_size > 0:
            return target
        # Anything else at this path (a symlink, a directory, a truncated file)
        # is removed rather than opened — see the note on _EXPANSION_DIR.
        if stat.S_ISDIR(st.st_mode):
            return ""
        os.unlink(target)
    except FileNotFoundError:
        pass
    except OSError:
        return ""
    # Expand to a temporary name and rename into place, so a container killed
    # mid-write leaves no truncated database for the next boot to open.
    tmp = f"{target}.partial-{os.getpid()}"
    try:
        with gzip.open(source, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        os.replace(tmp, target)
    # A truncated or corrupt asset raises EOFError or zlib.error, NEITHER of
    # which is an OSError — only gzip.BadGzipFile is. Catching OSError alone
    # made the docstring's "never raises" false, and left the cleanup below
    # unreachable, so every boot leaked a ~10 MB partial into the temp dir.
    except (OSError, EOFError, zlib.error) as exc:
        # scrub: an OSError carries the path, which is composed from $TMPDIR —
        # operator-supplied, so it must not be able to forge a log line.
        _LOGGER.warning("could not expand the food reference dataset (%s: %s); "
                        "food-aware conversion is unavailable",
                        type(exc).__name__, scrub(exc))
        return ""
    finally:
        # In `finally`, not in the error branch: os.replace already consumed
        # `tmp` on success, and on failure it must go however we got here.
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return target


def _dataset():
    """The open reference dataset, or None when there is nothing usable.

    ``$FOODCORE_DATASET`` is foodcore's own documented way for a host to point
    at a dataset it built itself; when it is set we pass no path and let
    foodcore resolve it, so the operator's file wins over the shipped snapshot.
    This is deliberately NOT an ``EDIBL_*`` setting: it is the library's
    contract, not Edibl configuration, and there is nothing for an Edibl
    operator to choose while the shipped snapshot is the only dataset we build.
    """
    operator_owned = bool(os.environ.get("FOODCORE_DATASET", "").strip())
    key = "env" if operator_owned else "shipped"
    with _lock:
        if key in _dataset_cache:
            return _dataset_cache[key]
        failed_at = _dataset_failed_at.get(key)
        if failed_at is not None and time.monotonic() - failed_at < _RETRY_AFTER_S:
            return None

    # Outside the lock: the expansion is ~10 MB of I/O and opening the dataset
    # touches the filesystem, and holding a module-global lock across that
    # blocks every other thread in the worker on the first request. Two threads
    # racing here cost one redundant expansion (os.replace makes it atomic) and
    # one redundant handle, which is strictly cheaper.
    ds = None
    try:
        import foodcore

        if operator_owned:
            # allow_minimal=False: an operator who named a file wants a loud
            # failure here, not foodcore's definitional-facts-only fallback
            # quietly standing in for it.
            ds = foodcore.load_dataset(allow_minimal=False)
        else:
            path = _shipped_dataset_path()
            ds = foodcore.load_dataset(path, allow_minimal=False) if path else None
    except Exception as exc:  # noqa: BLE001 - a bad dataset must not break the app
        # Named, not echoed: foodcore's messages are curated, but the path can
        # come from operator config, so only the exception class is logged.
        _LOGGER.warning("the food reference dataset could not be opened (%s); "
                        "food-aware conversion is unavailable",
                        type(exc).__name__)
    if ds is None:
        # A failure is remembered, but only for _RETRY_AFTER_S. Caching it
        # forever meant a full disk or a half-written file at boot disabled
        # food-aware conversion in that worker until someone restarted it;
        # caching it not at all meant a PERMANENT failure (a corrupt asset, a
        # hostile temp dir) re-ran the whole path — a ~10 MB write and a WARNING
        # — on every single call, which a per-item loop turns into a log flood.
        with _lock:
            _dataset_failed_at[key] = time.monotonic()
        return None
    with _lock:
        _dataset_failed_at.pop(key, None)
        return _dataset_cache.setdefault(key, ds)


def _as_name(text) -> str:
    """Words for the resolver, which also takes a food's key ("usda:169640", "169640").
    A name never means one, so what only looks like a key is no name at all."""
    name = (text or "").replace(":", " ").strip().lower()
    return "" if name.replace(" ", "").isdigit() else name


def _resolve_food(text: str):
    """A free-text food name as a foodcore ``FoodRecord``, or None.

    Resolution is foodcore's own confidence-tiered policy (``resolve_food``),
    which **refuses rather than guesses**: "rice" comes back unresolved with raw
    and cooked rice as candidates, because they differ by 17% per cup. We only
    use a confident match, so an ambiguous name yields no conversion rather
    than a conversion against the wrong food.

    This is a lookup in foodcore's dataset. It is NOT Edibl's name→product
    matching (``services.matching``) and must not be used as such.
    """
    name = _as_name(text)
    if not name:
        return None
    ds = _dataset()
    if ds is None:
        return None
    with _lock:
        if name in _food_cache:
            return _food_cache[name]
    record = None
    try:
        match = ds.resolve_food(name)
        if match.confident:
            record = match.food
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a caller
        _LOGGER.debug("food resolution failed for %r (%s)", name, type(exc).__name__)
    with _lock:
        if len(_food_cache) >= _FOOD_CACHE_MAX:
            # Clear rather than evict one entry: this is a memo of a pure
            # lookup over an immutable dataset, so losing it costs a repeat
            # query and nothing else — an LRU's bookkeeping is not worth it.
            _food_cache.clear()
        _food_cache[name] = record
    return record


# --------------------------------------------------------------------------- #
# A PERSISTED food identity (Product.food_key) — chosen once, looked up by key
# --------------------------------------------------------------------------- #
# Why this half exists at all: `_resolve_food` turns free text into a food, and
# doing that at the moment of a deduction is the guess ADR-0003 reserves for the
# matching service. Everything below works from a key the host already stored,
# so a conversion in a consumption path performs an exact lookup and no
# matching whatsoever. Resolution stays a separate, deliberate step.

# A foodcore key is "<provider>:<source id>". Capped before it is used as a
# dict key or reflected into a response: it arrives from the database, but it
# got there from an API body.
_KEY_MAX = 128


def dataset_version(provider: str = "") -> str:
    """The snapshot version to record beside a key, or "" when unknown.

    ``SourceRecord.dataset_version`` is upstream's own release id ("SR Legacy
    2018-04"). It is stored with a key so a later dataset rebuild is detectable:
    a key is only meaningful against the snapshot it was chosen in.
    """
    ds = _dataset()
    if ds is None:
        return ""
    try:
        sources = list(ds.sources)
    except Exception:  # noqa: BLE001 - never break a caller over provenance
        return ""
    want = (provider or "").strip().lower()
    matches = [s for s in sources if not want or s.provider == want]
    if not matches:
        return ""
    # Mirror foodcore's OWN snapshot-precedence rule (`Dataset._source_for`:
    # most recent wins, tie-broken on dataset_version). `sources` arrives
    # ordered `ORDER BY provider, dataset_version` ASC, so taking the first
    # match returned the LEXICOGRAPHICALLY SMALLEST version — and a file holding
    # both "SR Legacy 2018-04" and a newer "SR Legacy 2019-04" would convert
    # against 2019-04 while reporting 2018-04. `key_is_current` would then call
    # a re-pointed key current: the staleness check failing OPEN, which is the
    # one direction it must never fail. Disagreeing with the library about which
    # snapshot is in force is how a version column becomes decoration.
    best = max(matches, key=lambda s: (s.retrieved_at, s.dataset_version))
    return str(best.dataset_version)


def _food_record(key: str):
    """``_read_record``, for conversions: a dataset that cannot be read is None."""
    try:
        return _read_record(key)
    except ReferenceUnavailable:
        return None


def _read_record(key: str):
    """The ``FoodRecord`` for a stored key, or None. An EXACT lookup, never a match.

    None when the key is unknown to the current dataset — which is exactly what
    a dataset change looks like, and the honest answer is "we no longer know
    what this product is", i.e. fall back to unit arithmetic. A read that FAILS
    raises ReferenceUnavailable and is not remembered: cached as None, one bad
    moment would make a good food "missing" until the worker restarted.
    """
    k = (key or "").strip()[:_KEY_MAX]
    if not k:
        return None
    ds = _dataset()
    if ds is None:
        return None
    with _lock:
        if k in _key_cache:
            return _key_cache[k]
    try:
        record = ds.food_record(k)
    except Exception as exc:  # noqa: BLE001 - reported as one typed outage
        raise _unreadable(exc) from None
    with _lock:
        if len(_key_cache) >= _FOOD_CACHE_MAX:
            # Clear rather than evict: a memo of a pure lookup over an immutable
            # dataset costs a repeat query and nothing else.
            _key_cache.clear()
        _key_cache[k] = record
    return record


def identity_for_key(key: str) -> dict | None:
    """What a stored key currently names, for display, or None if unknown now.

    The None case is the user-visible one that matters: it means the stored
    identity no longer resolves in the dataset this build ships, and the UI must
    say so rather than show a blank. Raises ReferenceUnavailable when the dataset
    cannot be read, which is not the same answer.
    """
    record = _read_record(key)
    if record is None:
        return None
    return {"foodKey": record.key, "name": record.description,
            "provider": record.provider,
            "datasetVersion": dataset_version(record.provider)}


def resolve_identity(text: str) -> dict | None:
    """A free-text name as a CONFIDENT food identity, or None. Never guesses.

    None covers every uncertain case — no dataset, an unknown name, and above
    all an AMBIGUOUS one ("rice" is raw or cooked, 185 g vs 158 g per cup).
    A caller must persist nothing on None and offer ``candidates`` instead:
    an identity stored from a guess is inherited silently by every conversion
    that follows, which is strictly worse than having no identity at all.
    """
    record = _resolve_food(text)
    if record is None:
        return None
    return {"foodKey": record.key, "name": record.description,
            "provider": record.provider,
            "datasetVersion": dataset_version(record.provider)}


def candidates(text: str, limit: int = 5) -> list[dict]:
    """Foods a name could mean, for a human to choose between. Decides nothing.

    This is the LOW-confidence branch's output: ADR-0003 lets a READ aggregate
    plausible matches and explain the ambiguity, and choosing among these is an
    explicit human act. ``states`` is carried because it is what actually
    settles a USDA ambiguity — "raw" vs "cooked" is the whole reason "rice"
    refuses.
    """
    name = _as_name(text)
    if not name:
        return []
    ds = _dataset()
    if ds is None:
        return []
    try:
        match = ds.resolve_food(name)
        rows = [rec for rec, _score in match.candidates[:max(1, int(limit))]]
        if not rows:
            rows = []
            for row in ds.search_foods(name, limit=max(1, int(limit))):
                record = ds.food_record(row.key)
                if record is not None:
                    rows.append(record)
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a caller
        _LOGGER.debug("food candidate search failed (%s)", type(exc).__name__)
        return []
    return [{"foodKey": r.key, "name": r.description, "provider": r.provider,
             "states": sorted(r.states),
             "datasetVersion": dataset_version(r.provider)} for r in rows]


def key_is_current(key: str, stored_version: str) -> bool:
    """Whether a stored identity still names the snapshot it was chosen in.

    This is what makes ``Product.food_key_dataset_version`` load-bearing rather
    than decorative. foodcore keys are provider ids, and a rebuilt dataset may
    legitimately re-point one — so an identity chosen against "SR Legacy
    2018-04" is evidence about that file and no other. On a mismatch the caller
    must fall back to plain unit arithmetic (and to its refusal) and ask a human
    to re-confirm; silently converting against a key that now means something
    else is the exact failure this column exists to prevent.

    A blank stored version is treated as current: it means the identity predates
    versioning, and the key lookup itself still has to succeed.
    """
    if not (key or "").strip():
        return False
    stored = (stored_version or "").strip()
    if not stored:
        return True
    provider = key.split(":", 1)[0] if ":" in key else ""
    current = dataset_version(provider)
    # No readable version means no dataset, in which case the lookup refuses
    # anyway — don't invent a mismatch on top of an outage.
    return not current or current == stored


def is_available() -> bool:
    """Whether there is a dataset to choose from. False must be SAID on screen:
    "no suggestions" and "matching is switched off" look alike and are not."""
    return _dataset() is not None


class ReferenceUnavailable(Exception):
    """The dataset opened but could not be read. Raised only by the functions that
    feed the matching screens: there, "could not look" passed off as "no such food"
    would tell people their good matches had vanished, and invite them to redo them.
    """


def _unreadable(exc) -> ReferenceUnavailable:
    _LOGGER.warning("the food reference dataset could not be read (%s)",
                    type(exc).__name__)
    return ReferenceUnavailable()


# The memos below key on the dataset handle, so a reopened dataset cannot serve
# old answers. An exception propagates out of them and is therefore not cached.
@lru_cache(maxsize=8192)    # more than the ~7,800 foods in the dataset
def _name_cached(ds, key: str) -> str | None:
    row = ds.food(key)
    return row.name if row is not None else None


def food_name(key: str) -> str | None:
    """The dataset's exact name for a key, or None if it has no such food (or none
    is loaded). Raises ReferenceUnavailable when it cannot be read.

    `identity_for_key` without the measurements: one primary-key read instead of
    three, because the queue checks every matched product in the household.
    """
    k = (key or "").strip()[:_KEY_MAX]
    ds = _dataset() if k else None
    if ds is None:
        return None
    try:
        return _name_cached(ds, k)
    except Exception as exc:  # noqa: BLE001 - reported as one typed outage
        raise _unreadable(exc) from None


def identity_status(key: str, stored_version: str) -> str:
    """`none` / `current` / `stale` / `unknown` for a stored identity.

    One function because two surfaces report it, a product's own details and the
    queue of products to fix, and they must never disagree about the same row.
    """
    if not (key or "").strip():
        return "none"
    if food_name(key) is None:
        return "unknown"
    return "current" if key_is_current(key, stored_version) else "stale"


# Text handed to a name lookup is capped: each distinct word becomes a LIKE term
# in a full scan, and product names are free text up to 255 characters.
_LOOKUP_TEXT_MAX = 80
SUGGESTIONS_MAX = 5
SEARCH_MAX = 20


def _is_other_brand(name: str, asked: str) -> bool:
    """Whether a food is a brand's product nobody asked for. USDA writes brands in
    capitals ("LEAN POCKETS, Ham N Cheddar"); its own name is the one exception."""
    return any(w.lower() not in asked for w in re.findall(r"\b[A-Z]{3,}\b", name)
               if w != "USDA")


def _candidates(match, asked: str, least: int = 0) -> list[tuple[str, str]]:
    """The resolver's foods in its order, other brands' products last. Its one clear
    answer, when it has one, stays first. `least` drops weaker evidence."""
    rows = [(rec.key, rec.description) for rec, score in match.candidates
            if score >= least]
    keep = 1 if match.confident else 0
    return rows[:keep] + sorted(rows[keep:], key=lambda r: _is_other_brand(r[1], asked))


@lru_cache(maxsize=_FOOD_CACHE_MAX)
def _suggest_cached(ds, name: str) -> tuple[bool, tuple[tuple[str, str], ...]]:
    match = ds.resolve_food(name)
    return bool(match.confident), tuple(_candidates(match, name))


def suggest(text: str) -> tuple[bool, list[dict]]:
    """(one clear answer?, the foods) for a product's words. Saves nothing. foodcore
    returns ten at most; the caller drops what does not fit and keeps SUGGESTIONS_MAX.

    Whole-word matches only. A substring fallback would offer "Graham crackers"
    for ham, which is noise in a suggestion nobody typed. The flag only labels the
    list; a person still has to choose. One dataset scan at most.

    """
    name = " ".join(_as_name(text).split())[:_LOOKUP_TEXT_MAX]
    ds = _dataset() if name else None
    if ds is None:
        return False, []
    try:
        strong, rows = _suggest_cached(ds, name)
    except Exception as exc:  # noqa: BLE001 - reported as one typed outage
        raise _unreadable(exc) from None
    return strong, [{"foodKey": k, "name": n} for k, n in rows]


# How many rows a search reads before ranking them. Any one word matches at most a
# few hundred of the ~7,800 foods; this only stops a two-letter one reading them all.
_SEARCH_SCAN_MAX = 2000
# foodcore's score from which the words name the food. Below it they only occur in
# the name: "2% milk" is in "Egg custards, ... prepared with 2% milk".
_NAMES_THE_FOOD = 70


def _singular(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def words(text: str) -> list[str]:
    """Letters and digits only, so "2%" and "(whole)" are the words in the names."""
    return [_singular(w) for w in re.findall(r"[^\W_]+", text.lower())]


def _rank(name: str, asked: list[list[str]]) -> int | None:
    """0: the name's first part IS a word asked for. 1: it begins with one. 2: the
    words are elsewhere in the name. None: not all of them are there.

    Each thing asked for is a list of parts, because "low-fat" has to find both
    "low fat" and USDA's "lowfat".
    """
    have = words(name)

    def there(part):
        # Half a word is still being typed; half a number ("2" in "3.25%") is not it.
        return part in have if part.isdigit() else any(w.startswith(part) for w in have)
    if not all(there("".join(parts)) or all(map(there, parts)) for parts in asked):
        return None
    head = words(name.split(",")[0])
    if len(head) != 1:
        return 2
    whole = ["".join(parts) for parts in asked]
    return 0 if head[0] in whole else 1 if head[0].startswith(tuple(whole)) else 2


def search(text: str, limit: int = SEARCH_MAX) -> tuple[list[dict], bool]:
    """(foods for words a person typed, are there more?). Saves nothing.

    Every word has to begin a word of the name, in any order, so "whole milk" finds
    "Milk, whole, ..." and "butt" finds butter while still being typed. foodcore's
    resolver knows the ordinary meaning of a word, so its foods lead, but it returns
    ten at most and nothing for half a word. After them come names whose FIRST part
    is one of the words (USDA puts the food there), then shorter ones.

    Two dataset scans and SEARCH_MAX rows at most.
    """
    name = " ".join(re.sub(r"[,()]", " ", (text or "").lower()).split())[:_LOOKUP_TEXT_MAX]
    asked = [parts for parts in map(words, name.split()) if parts]
    ds = _dataset() if len(name) >= 2 and asked else None
    if ds is None:
        return [], False
    longest = max((part for parts in asked for part in parts), key=len)
    found = []
    try:
        for row in ds.search_foods(longest, limit=_SEARCH_SCAN_MAX):
            rank = _rank(row.name, asked)
            if rank is not None:
                found.append((rank, _is_other_brand(row.name, name), len(row.name),
                              row.name, row.key))
        found.sort()
        match = ds.resolve_food(name)
        others = _candidates(match, name)
        items = dict(_candidates(match, name, least=_NAMES_THE_FOOD))
        for *_, food, key in found:
            items.setdefault(key, food)
        # Last, spellings only the resolver's word forms reach ("berries" -> berry).
        for key, food in others:
            items.setdefault(key, food)
    except Exception as exc:  # noqa: BLE001 - reported as one typed outage
        raise _unreadable(exc) from None
    limit = max(1, min(int(limit), SEARCH_MAX))
    return ([{"foodKey": k, "name": n} for k, n in list(items.items())[:limit]],
            # The resolver stops at ten without saying so.
            len(items) > limit or (not found and len(others) >= 10))


def also_called(key: str) -> list[str]:
    """The names a listed food gives itself in brackets after the first: "garbanzo beans"
    in "Chickpeas (garbanzo beans, bengal gram), mature seeds, raw". Only those that lead
    back to this food: USDA also puts tribes, cuts and pack sizes in brackets."""
    name = food_name(key) or ""
    found = re.match(r"[^,(]+,? ?\(([^)]*)\)", name)
    parts = re.split(r",| or ", found[1]) if found and not _is_other_brand(name, "") else []
    head = words(re.split(r"[,(]", name)[0])
    out = []
    for part in map(str.strip, parts):
        if not re.fullmatch(r"[a-z][a-z' -]{2,39}", part) or re.match(
                r"(?:includes?|with|without|from|for|a) |.* and |heavy duty", part):
            continue
        rows = suggest(part)[1]
        if rows and all(words(re.split(r"[,(]", r["name"])[0]) == head for r in rows):
            out.append(part)
    return out


def other_meaning(text: str, key: str, called: str) -> str | None:
    """The listed food these words mean, when it is not the food `key`, `called` that.

    One clear answer has to be that very food. Words that fit several ("chickpeas") are
    free for each of them, and for a food whose name has what they all share. A word that
    merely occurs in a name ("special") means nothing by itself.
    """
    strong, rows = suggest(text)
    if not rows or strong:
        return rows[0]["name"] if rows and rows[0]["foodKey"] != key else None
    asked = set(words(text))

    def named(name):
        have = words(name)
        # Not in the name at all: foodcore knows it as another word for this food.
        return not asked <= set(have) or have[0] in asked or asked <= set(words(name.split(",")[0]))
    means = [r["name"] for r in rows
             if named(r["name"]) and not _is_other_brand(r["name"], text.lower())]
    if not means or any(r["foodKey"] == key for r in rows):
        return None
    shared = set.intersection(*(set(words(n)) for n in means))
    return None if shared and shared <= set(words(called)) else means[0]


def convert_amount_for_key(value: float, from_unit: str, to_unit: str,
                           key: str) -> float | None:
    """``convert_amount``, but for a food identity the host already stored.

    The ONLY difference is how the food is found: an exact ``food_record(key)``
    lookup instead of resolving a name. Every refusal rule is the same one,
    shared below — in particular ``method="estimated"`` still refuses, because a
    persisted identity makes the food certain and changes nothing about what a
    bare float can say about a convention (ADR-0005).
    """
    return _convert_with_record(value, from_unit, to_unit, _food_record(key))


def usual_item_weight(key: str, unit: str) -> dict | None:
    """{weight, weightUnit, size} the dataset gives for one `unit` of a food, or None.

    The one place an estimate leaves this module: it is only ever offered to a person,
    who may accept it as one (services.item_weights). Nothing converts with it."""
    record = _food_record(key)
    if record is None:
        return None
    try:
        from foodcore.convert import convert as fc_convert

        outcome = fc_convert(1.0, unit, "g", food=record, dataset=_dataset())
    except Exception as exc:  # noqa: BLE001 - never break a page over a suggestion
        _LOGGER.debug("no item weight (%s)", type(exc).__name__)
        return None
    if not outcome.resolved or not outcome.value:
        return None
    medium = "?size=medium" in getattr(outcome.provenance, "source_id", "")
    return {"weight": round(float(outcome.value), 1), "weightUnit": "g",
            "size": "medium" if medium else ""}


def convert_amount(value: float, from_unit: str, to_unit: str,
                   food: str) -> float | None:
    """``value`` in ``from_unit`` as ``to_unit`` for one specific ``food``, or None.

    None on **any** foodcore refusal — an unresolvable name, a food that
    publishes no weight for the measure, a measure whose published variants
    disagree materially (``qualifier_required``: a cup of chopped onion is
    160 g, sliced is 115 g, and foodcore refuses rather than pick one). The
    caller cannot tell those apart on purpose: every one of them means "we do
    not know", and the only safe thing to do with "we do not know" is what
    Edibl did before this module existed.

    The provenance foodcore returns is deliberately dropped here, so the one
    part of it a bare float cannot carry is turned into a REFUSAL instead:
    ``method="estimated"`` means foodcore applied a convention rather than a
    published measurement (a garlic clove at 0.55 confidence), and ADR-0002's
    whole premise is that Edibl distinguishes exact from estimated. Handing an
    estimate back as a float indistinguishable from `convert`'s exact
    arithmetic would erase that distinction, so this returns only answers
    foodcore measured, declared or calculated. The first caller that can
    actually represent an estimate should widen this seam to return the
    ``Outcome`` — not relax the check.
    """
    return _convert_with_record(value, from_unit, to_unit, _resolve_food(food))


def _convert_with_record(value: float, from_unit: str, to_unit: str,
                         record) -> float | None:
    """The conversion itself, once a food is in hand however it was found.

    ONE body for both entry points on purpose: `convert_amount` resolves a name
    and `convert_amount_for_key` looks up a stored key, but what counts as a
    refusal must not depend on which of them asked. A second copy is how the
    `estimated` guard ends up enforced on one path and not the other.
    """
    if record is None:
        return None
    ds = _dataset()
    try:
        from foodcore.convert import convert as fc_convert

        outcome = fc_convert(float(value), from_unit, to_unit,
                             food=record, dataset=ds)
    except Exception as exc:  # noqa: BLE001 - never break a caller over a conversion
        _LOGGER.debug("food-aware conversion failed (%s)", type(exc).__name__)
        return None
    if not outcome.resolved:
        _LOGGER.debug("food-aware conversion refused: %s", outcome.reason)
        return None
    method = getattr(outcome.provenance, "method", "")
    assumed_state = _ASSUMED_STATE in getattr(outcome.provenance, "source_id", "")
    if method not in _TRUSTED_METHODS and not assumed_state:
        _LOGGER.debug("food-aware conversion was %s, not a measurement; refused",
                      method)
        return None
    return float(outcome.value)


# --------------------------------------------------------------------------- #
# Allergens declared on a package label (Open Food Facts)
# --------------------------------------------------------------------------- #

# Our two OFF declaration kinds -> the foodcore state they contribute, the
# provenance method, and how much we trust them. OFF's allergen tags are
# derived from community-entered ingredient text, so "declared" is the honest
# method but not a high confidence.
_DECLARED, _TRACES = "allergens_tags", "traces_tags"


# Leading negations that turn a tag into a CLAIM of absence. foodcore's claim
# rule reads the suffix form ("gluten free") and nothing else, so these are
# rewritten into it rather than judged here: the spelling of an OFF tag is this
# adapter's problem, but what a claim is worth is the shared ruleset's, and it
# says a claim downgrades to may_contain because it has been read, not verified.
# Without this, "en:no-gluten" matched the bare phrase and read `contains` — the
# opposite answer, from community-editable data.
_TAG_NEGATIONS = ("no ", "non ", "not ", "without ", "free from ", "free of ",
                  "zero ", "sans ", "sin ", "senza ", "ohne ")

# A tag is a taxonomy term, not prose. Cap it before it is reflected into a
# response as an allergen label.
_TAG_MAX = 64


def _off_tag_term(tag: str) -> str:
    """An OFF allergen tag's bare term, or "" when there is nothing in it.

    Also the DEDUPE key: OFF tags arrive language-prefixed (``en:milk``,
    ``fr:lait``), sometimes repeated, and sometimes in a different case, and
    ``en:celery`` / ``EN:CELERY`` are one declaration, not three. "" means the
    tag carried no term at all (``""``, ``"en:"``) — community-entered noise,
    not a declaration, and it must not be reported as an unkeyed allergen.
    """
    term = (tag or "").strip().lower()[:_TAG_MAX]
    if len(term) >= 3 and term[2] == ":" and term[:2].isalpha():
        term = term[3:]
    return term.replace("-", " ").strip()


@lru_cache(maxsize=2)
def _name_words(ds, words_of) -> frozenset:
    names = {}
    for text in (",", "e"):        # between them, every name in the dataset
        names.update((row.key, row.name) for row in ds.search_foods(text, limit=1_000_000))
    return words_of(names.values())


def name_words(words_of) -> frozenset:
    """The words `words_of` finds in all the foods' names. Read once per dataset."""
    ds = _dataset()
    if ds is None:
        return frozenset()
    try:
        return _name_words(ds, words_of)
    except Exception as exc:  # noqa: BLE001 - reported as one typed outage
        raise _unreadable(exc) from None


@lru_cache(maxsize=2048)
def contains_allergen(name: str, allergens: frozenset) -> bool:
    """Whether a food's name shows it contains one of `allergens` (foodcore's keys).
    False means only that the name does not say so: this is never a clearance."""
    from foodcore.allergens import AllergenState, SensitivityProfile, screen_text

    screening = screen_text(name, SensitivityProfile(allergens=tuple(sorted(allergens))))
    return any(v.state is AllergenState.CONTAINS for v in screening.verdicts)


@lru_cache(maxsize=256)
def _off_allergen_states(term: str) -> tuple[tuple[str, object], ...]:
    """An OFF allergen term as ((foodcore key, state), …). Empty = not keyable.

    Resolved by **screening the tag's term through foodcore's own phrase rules**
    rather than ``resolve_allergen_key``. That distinction is load-bearing:
    ``resolve_allergen_key`` is an alias table for what a *person* types into a
    profile ("nuts", "dairy"), and it has no spelling for most of what OFF
    actually publishes. Screening keys the whole taxonomy and every sub-tag
    through one ruleset:

    * ``en:sulphur-dioxide-and-sulphites`` → ``sulfites``, where the alias table
      had nothing — so a wine that explicitly declares sulphites used to come
      back "unknown". A *declaration* downgraded to unknown is worse than the
      absence case this feature exists to be honest about, because `unknown` is
      permitted under a PREFERENCE policy.
    * ``en:almonds``, ``en:hazelnuts``, ``en:cashew-nuts`` → ``tree_nuts``;
      ``en:barley``, ``en:rye``, ``en:spelt`` → ``gluten``; ``en:lactose`` and
      ``en:milk-proteins`` → ``milk``. The alias table keyed none of them.
    * One tag can map to several allergens, and the implication rules come with
      it (``en:wheat`` → wheat AND gluten), so there is no second table of ours
      to drift.
    * ``en:oats`` → wheat/gluten ``may_contain``, not ``contains``, because
      foodcore's rule says the link is precautionary even though the
      declaration is certain.

    OFF tags are language-prefixed (``en:milk``, ``fr:lait``); the prefix is
    stripped and a non-English term then screens to nothing and is reported as
    unmapped rather than guessed at. Celery, mustard and lupin are declarable
    in the EU and genuinely outside foodcore's ruleset — they screen to nothing
    too, and the caller surfaces them.

    One known over-caution, left as it is on purpose: a *claim* of absence that
    somehow lands in an allergen field (``en:gluten-free``, ``en:nut-free``)
    screens to ``may_contain``, because foodcore downgrades an unverifiable
    claim rather than trusting it. Those belong in OFF's ``labels_tags``, not
    here, and the error points the safe way — over-cautious, not falsely clear.
    Overriding foodcore's claim policy from this side would be a second opinion
    on exactly the judgement the shared ruleset exists to hold.
    """
    from foodcore.allergens import (AllergenState, SensitivityProfile,
                                    allergen_ruleset, screen_text)

    if not term:
        return ()
    for negation in _TAG_NEGATIONS:
        if term.startswith(negation):
            term = f"{term[len(negation):].strip()} free"
            break
    # Every ruleset key, not the US-major default: screening against the
    # default profile silently cannot see sulfites, gluten or molluscs.
    ruleset = allergen_ruleset()
    profile = SensitivityProfile(allergens=tuple(ruleset.keys))
    screening = screen_text(term, profile)
    return tuple((v.allergen, v.state) for v in screening.verdicts
                 if v.state in (AllergenState.CONTAINS, AllergenState.MAY_CONTAIN))


def allergens_from_declarations(declared, traces, *, source_id: str) -> dict | None:
    """What a package label declares about allergens, as foodcore verdicts.

    ``declared`` is OFF's ``allergens_tags`` (an ingredient IS this allergen),
    ``traces`` its ``traces_tags`` (precautionary "may contain"). Returns None
    only when foodcore is unavailable — never because a list was empty.

    **Absence is never a clearance.** A verdict is emitted for every allergen
    in foodcore's ruleset, and an allergen with no declaration gets
    ``unknown``, not "free from": OFF's tags prove presence and say nothing
    about absence, since they are derived from ingredient text that is often
    incomplete and sometimes missing altogether. Emitting the unknowns
    explicitly is what stops a consumer reading a short list as a safe one.

    For the same reason we never emit ``no_known_ingredient_identified``, which
    is foodcore's strongest statement and means *every ingredient was
    recognised and none matched a rule*. We did not screen ingredients; we read
    a declaration. Claiming the stronger state would be a lie about what we
    checked.

    There is deliberately **no boolean anywhere in the output**, mirroring
    foodcore's own ``AllergenVerdict``, which raises ``TypeError`` on
    ``bool()`` and has no ``.safe``: whether a state is acceptable depends on a
    policy (a medical allergy excludes ``unknown``, a dislike does not), and
    only the caller holds the policy.

    These verdicts describe ONE packaged product's label and are stored and read
    separately from ``FoodConcept.allergens``, which is Edibl's own
    classification of a material boundary used to stop matching crossing it
    (ADR-0003). The two answer different questions and reconciling them would
    produce one list that is wrong for one consumer: coconut is botanically a
    drupe and carries no allergen in a material lexicon, while FDA labelling —
    and therefore foodcore's ruleset and every package label — counts it as a
    tree nut. Keep them apart.
    """
    try:
        from foodcore import Provenance, rule_version
        from foodcore.allergens import (AllergenState, AllergenVerdict, Evidence,
                                        allergen_ruleset)
    except Exception:  # noqa: BLE001 - library absent is a valid deployment
        return None

    try:
        ruleset = allergen_ruleset()
        version = rule_version("allergens")
        retrieved = datetime.now(timezone.utc).date().isoformat()

        def provenance(method: str, confidence: float):
            return Provenance(source="off", source_id=str(source_id or ""),
                              retrieved=retrieved, method=method, version=version,
                              confidence=confidence,
                              # ODbL, not CC0: Open Food Facts data carries
                              # attribution and share-alike duties, and a host
                              # app cannot work those out from the value alone.
                              license="ODbL-1.0")

        evidence: dict[str, list] = {}
        # Keyed on the NORMALISED term, so `en:celery` listed in both OFF fields
        # — which it routinely is — is one declaration rather than two rows for
        # the same allergen. Two rows is not cosmetic: anything that keys on
        # `allergen` (a dict, a template loop, this module's own test helper)
        # keeps the LAST one, which is the weaker `may_contain`, silently losing
        # a certain declaration. Insertion order gives the precedence for free:
        # the declared pass runs before the traces pass, so the first writer is
        # always the stronger state.
        unmapped: dict[str, dict] = {}

        def declare(tags, field: str, state, method: str, confidence: float) -> None:
            # A non-list is community-entered garbage, not one tag: iterating a
            # string would report each character as an unmapped allergen.
            for tag in tags if isinstance(tags, (list, tuple)) else ():
                if not isinstance(tag, str):
                    continue
                term = _off_tag_term(tag)
                if not term:
                    continue
                keyed = _off_allergen_states(term)
                if not keyed:
                    unmapped.setdefault(term, {"tag": tag[:_TAG_MAX],
                                               "declaredIn": field})
                    continue
                for key, rule_state in keyed:
                    # The declaration and the rule each carry their own
                    # certainty, and the weaker one wins: `en:oats` in
                    # allergens_tags is a certain declaration of oats, but
                    # foodcore's rule says the gluten link is precautionary, so
                    # the answer is may_contain. Only a certain declaration of a
                    # certain rule is `contains`.
                    #
                    # Note what this does NOT do: it never weakens a tag's own
                    # named allergen, only an implied one (oats → oats stays
                    # out of it; oats → gluten softens). The EU treats oats as a
                    # gluten cereal, so a coeliac reading this under a
                    # PREFERENCE policy would not be blocked by `may_contain` —
                    # STRICT does block it, and STRICT is foodcore's default for
                    # a profile that exists to avoid an allergen.
                    combined = (state if state is rule_state
                                else AllergenState.MAY_CONTAIN)
                    certain = combined is rule_state is state
                    evidence.setdefault(key, []).append(Evidence(
                        ingredient="", matched_term=tag,
                        rule_id=f"off:{field}", rule_version=ruleset.version,
                        match_kind="declared_tag" if certain else "declared_tag_rule",
                        contributes=combined,
                        note=f"declared in Open Food Facts {field}",
                        provenance=provenance(
                            method if certain else "inferred",
                            confidence if certain else confidence * 0.9)))

        # CONTAINS before MAY_CONTAIN: an allergen in both lists is present, and
        # the precautionary note adds nothing to that.
        declare(declared, _DECLARED, AllergenState.CONTAINS, "declared", 0.8)
        declare(traces, _TRACES, AllergenState.MAY_CONTAIN, "declared", 0.8)

        verdicts = []
        for key in sorted(ruleset.keys):
            found = evidence.get(key)
            if found:
                states = {e.contributes for e in found}
                state = (AllergenState.CONTAINS if AllergenState.CONTAINS in states
                         else AllergenState.MAY_CONTAIN)
            else:
                state = AllergenState.UNKNOWN
                found = [Evidence(
                    ingredient="", matched_term="", rule_id="off:no_declaration",
                    rule_version=ruleset.version, match_kind="absent",
                    contributes=AllergenState.UNKNOWN,
                    note=("Open Food Facts declares nothing about this allergen for "
                          "this product; absence from allergens_tags is not a "
                          "clearance"),
                    # "inferred" at confidence 0.0, not "declared": nothing was
                    # declared. The only thing inferred is that we do not know,
                    # and the zero says how much weight that carries.
                    provenance=provenance("inferred", 0.0))]
            verdicts.append(AllergenVerdict(
                allergen=key, label=ruleset.label(key), state=state,
                evidence=tuple(found), ruleset_version=ruleset.version))

        # A declared allergen foodcore cannot key goes in `verdicts` too, not
        # only in `unmappedTags`. The twelve ruleset rows render as a complete
        # allergen picture, so a consumer looping them — the obvious shape —
        # would drop a declared celery or lupin silently. The `off:` prefix and
        # `rulesetKeyed: false` say these came from the label rather than the
        # ruleset; they are still a declaration, and a declaration must never be
        # reachable only by reading a second array.
        for term, entry in unmapped.items():
            field = entry["declaredIn"]
            state = (AllergenState.CONTAINS if field == _DECLARED
                     else AllergenState.MAY_CONTAIN)
            verdicts.append(AllergenVerdict(
                # The normalised term, not the raw tag: the key has to be one
                # value per declaration, and the raw spelling is already in the
                # evidence and in `unmappedTags`.
                allergen=f"off:{term}",
                label=term.capitalize(),
                state=state,
                evidence=(Evidence(
                    ingredient="", matched_term=entry["tag"],
                    rule_id=f"off:{field}", rule_version=ruleset.version,
                    match_kind="declared_tag_unkeyed", contributes=state,
                    note=("declared in Open Food Facts but outside foodcore's "
                          "ruleset, so no rule was applied to it"),
                    provenance=provenance("declared", 0.8)),),
                ruleset_version=ruleset.version))
    except Exception as exc:  # noqa: BLE001 - a label read must not fail a scan
        _LOGGER.info("allergen declarations could not be read (%s)",
                     type(exc).__name__)
        return None

    return {"source": "openfoodfacts", "license": "ODbL-1.0",
            "rulesetVersion": ruleset.version,
            "verdicts": [_verdict_out(v) for v in verdicts],
            "unmappedTags": list(unmapped.values()),
            "unmappedCount": len(unmapped)}


def _verdict_out(verdict) -> dict:
    """One ``AllergenVerdict`` as JSON. Four states, no boolean.

    ``needsReview`` is foodcore's own property and is NOT a safety boolean: it
    is true for ``may_contain`` and ``unknown`` — the two states that mean
    "a human has to look" — and false for both ``contains`` and a negative
    finding, which are opposite answers. It cannot be mistaken for "safe".
    """
    return {
        "allergen": verdict.allergen,
        "label": verdict.label,
        "state": verdict.state.value,
        "needsReview": verdict.needs_review,
        "rulesetKeyed": not verdict.allergen.startswith("off:"),
        "evidence": [{"matchedTerm": e.matched_term, "ruleId": e.rule_id,
                      "kind": e.match_kind, "contributes": e.contributes.value,
                      "note": e.note,
                      "provenance": e.provenance.to_dict() if e.provenance else None}
                     for e in verdict.evidence],
    }
