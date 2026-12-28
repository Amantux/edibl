"""Dimension-aware, uncertainty-aware quantity value object.

The authoritative representation for "how much" of something. A bare float can't
tell *unknown* from *zero* from *one*, can't stop you summing grams and litres, and
rounds money-like decimals badly. `Quantity` fixes all three:

- `kind` distinguishes exact / estimated / approximate / presence / unknown.
  **Unknown is never 0 and never 1.**
- `dimension` (derived from `unit`) blocks cross-dimension arithmetic; conversion is
  deterministic *within* a dimension only. No volume↔mass without a product density.
- `value` is a `Decimal`, so exact amounts stay exact.

See docs/stock-redesign/adr/0002-quantity-value-object.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from decimal import Decimal, InvalidOperation
from typing import Optional

# Quantity kinds. Ordered loosely most→least certain; `unknown` and `presence`
# carry NO numeric value (value is None) and must never be coerced to a number.
EXACT = "exact"
ESTIMATED = "estimated"
APPROXIMATE = "approximate"
PRESENCE = "presence"      # "we have it", amount unmeasured
UNKNOWN = "unknown"        # we don't even know if we have it
QUANTITY_KINDS = (EXACT, ESTIMATED, APPROXIMATE, PRESENCE, UNKNOWN)
_NUMERIC_KINDS = frozenset({EXACT, ESTIMATED, APPROXIMATE})

# Dimensions. count/mass/volume convert freely within themselves; package/serving
# convert only unit-for-unit (a "pack" has no standard size — it's product-specific,
# so a pack and a bottle never sum); level/presence are not additive at all.
COUNT, MASS, VOLUME, PACKAGE, SERVING, LEVEL, PRESENCE_DIM = (
    "count", "mass", "volume", "package", "serving", "level", "presence")

# unit -> (dimension, factor-to-base). Base units: count=1 item, mass=grams,
# volume=millilitres. Package/serving units carry factor 1 and only sum unit-for-unit.
_BASE = {COUNT: "count", MASS: "g", VOLUME: "ml"}
UNIT_DIMENSIONS: dict[str, tuple[str, Decimal]] = {}


def _reg(dim: str, factor, *units):
    for u in units:
        UNIT_DIMENSIONS[u] = (dim, Decimal(str(factor)))


_reg(COUNT, 1, "count", "ct", "each", "ea", "pcs", "piece", "pieces", "unit", "egg", "eggs")
_reg(COUNT, 12, "dozen", "doz")
_reg(MASS, 1, "g", "gram", "grams")
_reg(MASS, 1000, "kg", "kilo", "kilos")
_reg(MASS, 0.001, "mg")
_reg(MASS, 28.349523125, "oz", "ounce", "ounces")
_reg(MASS, 453.59237, "lb", "lbs", "pound", "pounds")
_reg(VOLUME, 1, "ml", "milliliter", "millilitre")
_reg(VOLUME, 1000, "l", "liter", "litre", "liters", "litres")
_reg(VOLUME, 10, "cl")
_reg(VOLUME, 29.5735295625, "fl oz", "floz", "fl_oz", "fluid_ounce")
_reg(VOLUME, 236.5882365, "cup", "cups")
_reg(VOLUME, 14.78676478125, "tbsp", "tablespoon")
_reg(VOLUME, 4.92892159375, "tsp", "teaspoon")
_reg(VOLUME, 3785.411784, "gal", "gallon")
_reg(VOLUME, 946.352946, "qt", "quart")
_reg(VOLUME, 473.176473, "pt", "pint")
# Package-ish units: each is its own thing; factor 1, sums only unit-for-unit.
_reg(PACKAGE, 1, "pack", "package", "bottle", "carton", "can", "jar", "bag",
     "box", "case", "tin", "tub", "packet", "sachet", "roll")
_reg(SERVING, 1, "serving", "servings", "portion", "portions", "meal", "meals")

# Qualitative levels, ordered. Not numeric, not additive; the max wins on rollup.
LEVELS = ("empty", "low", "quarter", "half", "three_quarter", "full")
for _lv in LEVELS:
    UNIT_DIMENSIONS[_lv] = (LEVEL, Decimal(1))
UNIT_DIMENSIONS["presence"] = (PRESENCE_DIM, Decimal(1))


def dimension_of(unit: str) -> str:
    """Dimension for a unit string. An UNREGISTERED unit gets its OWN dimension
    (`other:<unit>`) rather than defaulting to `count` — otherwise two unrelated
    custom units ("gizmo", "widget") would silently sum into one fabricated total.
    Unknown units therefore only add to an identical unit, never across."""
    u = (unit or "").strip().lower()
    known = UNIT_DIMENSIONS.get(u)
    return known[0] if known else f"other:{u}"


def _to_decimal(v) -> Optional[Decimal]:
    if v is None:
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None


def convert(value, from_unit, to_unit) -> Optional[float]:
    """`value` (in `from_unit`) expressed in `to_unit`, or None when the two
    units are NOT inter-convertible.

    Count/mass/volume convert freely within their dimension (g↔kg, ml↔cup);
    package/serving/qualitative-level and unregistered (``other:``) units only
    match unit-for-unit — there is no principled factor between "2 cans" and
    "500 g", so we return None rather than invent one. This is the single
    conversion used by consumption planning and demand analysis so neither one
    guesses across a dimension boundary."""
    if value is None:
        return None
    fu = (from_unit or "count").strip().lower()
    tu = (to_unit or "count").strip().lower()
    if fu == tu:
        v = _to_decimal(value)
        return float(v) if v is not None else None
    df, dt = dimension_of(fu), dimension_of(tu)
    if (df != dt or df in (PACKAGE, SERVING, LEVEL, PRESENCE_DIM)
            or df.startswith("other:")):
        return None
    v = _to_decimal(value)
    if v is None:
        return None
    ff = UNIT_DIMENSIONS.get(fu, (COUNT, Decimal(1)))[1]
    ft = UNIT_DIMENSIONS.get(tu, (COUNT, Decimal(1)))[1]
    return float(v * ff / ft)


def convert_for_food(value, from_unit, to_unit, food) -> Optional[float]:
    """`convert`, but allowed to cross a dimension when a SPECIFIC food is named.

    `convert` returns None across dimensions because it has no food, and
    therefore no density — that contract is unchanged and callers that convert
    into a generic display or target unit must keep using it. This variant is
    for the sites that know *which* food they are converting: with "honey" in
    hand, a cup weighs 339 g, and that is a fact rather than a guess.

    `food` is a free-text name, resolved in foodcore's reference dataset by its
    own confidence-tiered policy, which refuses rather than guesses ("rice" is
    ambiguous between raw and cooked at 185 g vs 158 g per cup). None on **any**
    refusal — no food, an ambiguous name, no published weight for the measure,
    disagreeing preparations, foodcore not installed — so every uncertain case
    degrades to exactly what `convert` would have returned.

    Within a dimension this is `convert` verbatim: g→kg must stay exact Decimal
    arithmetic and must not start depending on whether a dataset recognises the
    food.
    """
    direct = convert(value, from_unit, to_unit)
    if direct is not None:
        return direct
    fu = (from_unit or "count").strip().lower()
    tu = (to_unit or "count").strip().lower()
    if not (food or "").strip():
        return None
    operands = _reference_operands(value, fu, tu)
    if operands is None:
        return None
    from .food_reference import convert_amount  # local: the only foodcore importer
    return convert_amount(operands[2], operands[0], operands[1], food)


def _reference_operands(value, fu, tu):
    """Normalised ``(fu, tu, value)`` when the reference data MAY be consulted
    for this conversion, else None.

    This lives in ONE place because `convert_for_food` and
    `convert_for_food_key` differ only in how they name the food and must not
    differ in which units they are willing to cross. Two copies is how "a can is
    not a cup" ends up enforced on one entry point only.

    An ALLOW-list of the dimensions Edibl itself treats as measurements — NOT a
    block-list of the ones it doesn't. `dimension_of` gives every unregistered
    unit its own `other:` dimension, so a block-list hands all of them to a
    library with a wider unit vocabulary than ours, which is not theoretical:
    foodcore reads "c" as cup (in a pantry it is at least as likely to be a
    can), "t" as tsp (the classic tsp/tbsp ambiguity, a 3x error) and "#" as lb.
    A "pack" or a "can" has no standard size, and "half"/"low"/"presence" are
    not amounts at all.

    MASS and VOLUME only — COUNT is deliberately absent, for the same reason
    food-count measures ("clove", "slice") are: every path from a count to a
    weight comes back from foodcore as method="estimated", a convention rather
    than a published weight, and `convert_amount` refuses those because a float
    cannot say it is an estimate (ADR-0002). Listing a unit whose answer is
    always refused would just be two rules disagreeing, and it costs a pointless
    food resolution per call. Both move together when a caller can carry an
    estimate.

    The test asserts the seam is never consulted for a rejected unit, so this
    cannot decay into a refusal that merely happens to come from foodcore.
    """
    for unit in (fu, tu):
        if dimension_of(unit) not in (MASS, VOLUME):
            return None
    v = _to_decimal(value)
    return None if v is None else (fu, tu, float(v))


def unit_factor(unit) -> Fraction:
    """How many g or ml one `unit` is, exactly."""
    return Fraction(UNIT_DIMENSIONS[unit][1])


def convert_for_food_key(value, from_unit, to_unit, food_key,
                         grams_per_ml: Optional[Fraction] = None) -> Optional[float]:
    """`convert_for_food`, but for a food identity that was PERSISTED earlier.

    Same contract, same refusals, one difference that is the entire point:
    `food_key` is a foodcore dataset key stored on the product (see
    `Product.food_key`), so the food is found by exact lookup rather than by
    matching free text. That is what makes a density-aware conversion legal in a
    consumption path — ADR-0005's obstacle was never the arithmetic, it was
    resolving a name at the moment of a deduction (the guess ADR-0003 reserves
    for the matching service). With the identity already chosen, no guess is
    made here at all.

    An empty key, or one the current dataset no longer knows, returns None —
    i.e. exactly what `convert` would have returned, which is a refusal across
    dimensions. A dataset that stopped recognising a key is a reason to stop
    answering, not to fall back to a name match.

    `grams_per_ml` is for a food the household described itself, which the dataset
    does not have: the density its own measure implies (services.own_foods). Without
    one such a food refuses like any other unknown key. The arithmetic is here and
    not in foodcore's engine because that needs a dataset loaded, and its spoon sizes
    are rounded, so 1 cup there and back came to 1.0000034.
    """
    direct = convert(value, from_unit, to_unit)
    if direct is not None:
        return direct
    if not (food_key or "").strip():
        return None
    fu = (from_unit or "count").strip().lower()
    tu = (to_unit or "count").strip().lower()
    operands = _reference_operands(value, fu, tu)
    if operands is None:
        return None
    if grams_per_ml is not None:
        base = Fraction(_to_decimal(value)) * unit_factor(fu)
        base = base * grams_per_ml if dimension_of(fu) == VOLUME else base / grams_per_ml
        return float(base / unit_factor(tu))
    from .food_reference import convert_amount_for_key  # local: the only importer
    return convert_amount_for_key(operands[2], operands[0], operands[1], food_key)


@dataclass(frozen=True)
class Quantity:
    value: Optional[Decimal]
    unit: str = "count"
    kind: str = EXACT
    lower: Optional[Decimal] = None
    upper: Optional[Decimal] = None
    confidence: Optional[float] = None
    provenance: str = "manual"
    dimension: str = field(default="", compare=False)

    def __post_init__(self):
        object.__setattr__(self, "unit", (self.unit or "count").strip().lower())
        object.__setattr__(self, "value", _to_decimal(self.value))
        object.__setattr__(self, "lower", _to_decimal(self.lower))
        object.__setattr__(self, "upper", _to_decimal(self.upper))
        object.__setattr__(self, "dimension", dimension_of(self.unit))
        if self.kind not in QUANTITY_KINDS:
            object.__setattr__(self, "kind", EXACT)
        # Non-numeric kinds must not carry a false number.
        if self.kind in (UNKNOWN, PRESENCE):
            object.__setattr__(self, "value", None)

    # -- construction helpers -------------------------------------------------
    @classmethod
    def unknown(cls, unit="count") -> "Quantity":
        return cls(value=None, unit=unit, kind=UNKNOWN)

    @classmethod
    def present(cls, unit="count") -> "Quantity":
        return cls(value=None, unit=unit, kind=PRESENCE)

    @property
    def is_numeric(self) -> bool:
        return self.kind in _NUMERIC_KINDS and self.value is not None

    # -- arithmetic (dimension-safe) -----------------------------------------
    def _factor(self) -> Decimal:
        return UNIT_DIMENSIONS.get(self.unit, (COUNT, Decimal(1)))[1]

    def to_base(self) -> Optional[Decimal]:
        """Value in the dimension's base unit, or None if non-numeric."""
        if not self.is_numeric:
            return None
        return self.value * self._factor()

    @property
    def base_unit(self) -> Optional[str]:
        """The unit `to_base()` is expressed in — "g", "ml" or "count" — or None.

        None for every dimension that HAS no base: a pack, a serving, a
        qualitative level and an unregistered unit only ever match
        unit-for-unit, so there is nothing to normalise them into. `to_base()`
        still returns a number for those (their factor is 1); a caller that
        publishes a base amount must gate on this, or "2 can" is reported as 2
        of nothing in particular.
        """
        return _BASE.get(self.dimension)

    def can_add(self, other: "Quantity") -> bool:
        if self.dimension != other.dimension:
            return False
        # count/mass/volume convert; package/serving only sum unit-for-unit.
        if self.dimension in (PACKAGE, SERVING):
            return self.unit == other.unit
        if self.dimension in (LEVEL, PRESENCE_DIM):
            return False  # qualitative levels don't sum
        return True

    def add(self, other: "Quantity") -> "Quantity":
        """Sum two quantities. Raises ValueError across incompatible dimensions.
        If EITHER side is non-numeric (unknown/presence/level), the result is
        unknown in this unit — we refuse to invent a total."""
        if not self.can_add(other):
            raise ValueError(
                f"cannot add {self.unit} ({self.dimension}) and "
                f"{other.unit} ({other.dimension})")
        if not (self.is_numeric and other.is_numeric):
            return Quantity.unknown(self.unit)
        base = self.to_base() + other.to_base()
        # express the sum back in self's unit
        total = base / self._factor()
        kind = EXACT if self.kind == other.kind == EXACT else ESTIMATED
        return Quantity(value=total, unit=self.unit, kind=kind)

    # -- presentation ---------------------------------------------------------
    def _n(self, d: Decimal) -> str:
        d = d.normalize()
        s = format(d, "f")
        return s

    def describe(self) -> str:
        """Natural-language amount: 'about half', '6 count', 'low', 'some',
        'unknown amount'. Never a bare invented number for a non-numeric kind."""
        if self.kind == UNKNOWN:
            return "unknown amount"
        if self.kind == PRESENCE:
            return "some"
        if self.dimension == LEVEL:
            return self.unit.replace("_", " ")
        if self.value is None:
            return "unknown amount"
        n = self._n(self.value)
        unit = "" if self.unit == "count" else f" {self.unit}"
        if self.kind == ESTIMATED:
            return f"about {n}{unit}"
        if self.kind == APPROXIMATE and (self.lower is not None or self.upper is not None):
            lo = self._n(self.lower) if self.lower is not None else n
            hi = self._n(self.upper) if self.upper is not None else n
            return f"{lo}–{hi}{unit}"
        return f"{n}{unit}"

    def as_dict(self) -> dict:
        return {
            "value": (float(self.value) if self.value is not None else None),
            "unit": self.unit,
            "kind": self.kind,
            "dimension": self.dimension,
            "lower": (float(self.lower) if self.lower is not None else None),
            "upper": (float(self.upper) if self.upper is not None else None),
            "confidence": self.confidence,
            "text": self.describe(),
        }


def aggregate(quantities: list["Quantity"]) -> list["Quantity"]:
    """Dimension-safe rollup: sum only within compatible dimension+unit buckets,
    so a group of mixed units yields one total PER bucket — never a single invalid
    number. A bucket containing any non-numeric quantity collapses to unknown."""
    buckets: dict[tuple, Quantity] = {}
    for q in quantities:
        key = (q.dimension, q.unit if q.dimension in (PACKAGE, SERVING, LEVEL) else "_base")
        if key in buckets:
            try:
                buckets[key] = buckets[key].add(q)
            except ValueError:
                buckets[(q.dimension, q.unit, id(q))] = q  # shouldn't happen: same key ⇒ addable
        else:
            buckets[key] = q
    return list(buckets.values())
