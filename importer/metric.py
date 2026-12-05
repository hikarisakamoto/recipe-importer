"""Conservative measurement normalization for validated recipe drafts."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from importer.recipe import Ingredient, Step

# These are unit definitions, not culinary densities. A fluid ounce needs a named standard;
# a bare ounce does not even specify the dimension.
_FIXED = {
    "g": (1, r"g|grams?|gramas?"),
    "kg": (1000, r"kg|kilos?|quilos?|kilograms?|quilogramas?"),
    "mg": (0.001, r"mg|milligrams?|miligramas?"),
    "lb": (453.59237, r"lbs?|pounds?"),
    "oz wt": (28.349523125, r"(?:avoirdupois\s+)?(?:oz|ounces?)\s+(?:wt\.?|by weight)|avoirdupois ounces?"),
    "ml": (1, r"ml|cc|millilit(?:ers?|res?)|mililitros?"),
    "cl": (10, r"cl|centilit(?:ers?|res?)"),
    "dl": (100, r"dl|decilit(?:ers?|res?)"),
    "l": (1000, r"l|lit(?:ers?|res?|ros?)"),
    "us fl oz": (29.5735295625, r"U\.?S\.?\s+(?:fl\.?\s*oz|fluid ounces?)"),
    "imperial fl oz": (28.4130625, r"(?:imperial|UK)\s+(?:fl\.?\s*oz|fluid ounces?)"),
    "us liquid pint": (473.176473, r"U\.?S\.?\s+liquid\s+pints?"),
    "us liquid quart": (946.352946, r"U\.?S\.?\s+liquid\s+quarts?"),
    "us liquid gallon": (3785.411784, r"U\.?S\.?\s+liquid\s+gallons?"),
    "imperial pint": (568.26125, r"imperial\s+pints?"),
    "imperial quart": (1136.5225, r"imperial\s+quarts?"),
    "imperial gallon": (4546.09, r"imperial\s+gallons?"),
}
_ALIASES = {
    **{key: aliases for key, (_, aliases) in reversed(_FIXED.items())},
    "fl oz": r"fl\.?\s*oz|fluid ounces?",
    "oz": r"oz|ounces?",
    "cup": r"cups?|x[ií]caras?",
    "tbsp": r"tbsp|tbs|tablespoons?|colheres?\s+de\s+sopa|大さじ",
    "tsp": r"tsp|teaspoons?|colheres?\s+de\s+ch[aá]|小さじ",
    "°C": r"[°º]\s*C|(?:degrees?|graus)\s+(?:Celsius|C)|Celsius|℃",
    "°F": r"[°º]\s*F|(?:degrees?|graus)\s+(?:Fahrenheit|F)|Fahrenheit|℉",
    "degrees": r"degrees?|graus|[°º]",
    "other volume": r"pints?|quarts?|gallons?|pts?|qts?|gal",
}
_CUP_SPOON = {"cup", "tbsp", "tsp"}
# Only explicitly named measuring systems. No convention is inferred from
# language, creator location, ingredient name, or the bare word "cup".
_REGION = r"US customary|Australian|metric"
_CUP_SPOON_LABEL = "|".join(_ALIASES[u] for u in ("cup", "tbsp", "tsp"))
_REGIONAL_UNIT = re.compile(rf"(?P<region>{_REGION})\s+(?P<base>{_CUP_SPOON_LABEL})", re.I)
_CONVENTIONAL_ML = {
    "us customary": {"cup": 236.5882365, "tbsp": 14.78676478125, "tsp": 4.92892159375},
    "australian": {"cup": 250, "tbsp": 20, "tsp": 5},
    "metric": {"cup": 250, "tbsp": 15, "tsp": 5},
}
_MASS = {"g", "kg", "mg", "lb", "oz wt"}
_TEMPERATURE = {"°C", "°F", "degrees"}
_PRIMARY = {"g", "ml", "°C"}
_AMBIGUOUS_VOLUME = {*_CUP_SPOON, "oz", "fl oz", "other volume"}
_UNITS = {key: re.compile(value, re.I) for key, value in _ALIASES.items()}
_UNIT = "|".join([rf"(?:(?:{_REGION})\s+(?:{_CUP_SPOON_LABEL}))",
                  *(f"(?:{value})" for value in _ALIASES.values())])
_STEP_UNIT = rf"{_UNIT}|(?-i:[CF])"
_NUMBER = r"[−-]?(?:\d+(?:[.,]\d+)*|[.,]\d+)(?:\s*/\s*\d+|\s+\d+\s*/\s*\d+|\s*[¼-¾⅐-⅞])?|[¼-¾⅐-⅞]"
_SEP = r"\s*(?:[-–—~〜]|\bto\b)\s*"
_QUALIFIER = r"(?:heaped|heaping|well[- ]filled|rounded|scant|level|packed|loosely packed)"
_MEASURE = re.compile(
    rf"(?<![\w./+:−-])(?P<lower>{_NUMBER})\s*"
    rf"(?:(?P<repeat>{_STEP_UNIT})(?={_SEP}(?:{_NUMBER})\s*(?P=repeat)(?!\w)))?"
    rf"(?:{_SEP}(?P<upper>{_NUMBER})\s*)?(?:(?P<qualifier>{_QUALIFIER})\s+)?"
    rf"(?P<unit>{_STEP_UNIT})(?!\w)",
    re.I,
)
_JP_SPOON = re.compile(
    rf"(?P<unit>大さじ|小さじ)\s*(?P<lower>{_NUMBER}(?:と\d+/\d+)?)"
    rf"(?:{_SEP}(?P<upper>{_NUMBER}(?:と\d+/\d+)?))?(?![\d分と/.])",
)
_CAPACITY_UNIT = "|".join(_ALIASES[key] for key in ("cup", "tbsp", "tsp"))
_ML = rf"(?P<ml>{_NUMBER})\s*(?:{_ALIASES['ml']})(?!\w)"
_CAPACITY = re.compile(
    rf"\b(?:(?P<reverse>{_CAPACITY_UNIT})(?:\s+(?:size|capacity))?"
    rf"(?:\s*[:=]\s*|\s+(?:holds|is|of|(?:é\s+)?de)\s+){_ML}"
    rf"|(?P<volume>{_NUMBER})\s*(?:{_ALIASES['ml']})\s+(?:per\s+|(?:measuring\s+)?)"
    rf"(?P<measure>{_CAPACITY_UNIT})(?!\w))",
    re.I,
)
_PER_MEASURE = re.compile(rf"\s*\(\s*{_ML}\s+(?:each|per\s+(?P<per>{_CAPACITY_UNIT}))\s*\)", re.I)
_DEFINITION = re.compile(
    r"(?:1\s+|(?:my|our|a|the|each|minha|uma)\s+|(?:i\s+)?(?:use|used)\s+(?:an?\s+)?|(?:a\s+)?medida da\s+)?",
    re.I,
)
_APPROX = r"(?:\b(?:about|around|approx(?:imately)?\.?|roughly|cerca de|aprox(?:imadamente)?\.?)|[~≈])"
_LIMIT = re.compile(r"\b(?:up to|at (?:least|most)|(?:no )?(?:more|less) than|até|pelo menos)\s*$", re.I)
_PAIR = re.compile(
    rf"(?P<name>(?:\s+[^\W\d_]+){{0,7}}?)\s*(?P<join>\(|\||｜|/|=|\bor\b|\bou\b)"
    rf"\s*(?P<approx>{_APPROX}\s*)?", re.I,
)
_LIQUID = re.compile(
    r"(?:(?:cold|warm|hot|boiling|whole|vegetable|chicken|beef|fish|light|dark|unsalted|fresh)\s+)*"
    r"(?:water|milk|(?:(?:olive|canola|sunflower|sesame|avocado|peanut|coconut|neutral)\s+)?oil|"
    r"soy sauce|broth|stock|vinegar|(?:(?:lemon|lime|orange|apple)\s+)?juice|wine|beer|mirin|honey)",
    re.I,
)
_THERMAL = re.compile(
    r"\b(?:preheat|bake|roast|cook|heat|oven|temperature|fry|chill|cool|thermometer|forno|assar|asse|temperatura)\w*\b",
    re.I,
)
_ANGLE = re.compile(r"\b(?:turn|rotate|angle|tilt|fold|bend)\w*\b", re.I)
_INGREDIENT_END = r"(?=$|\s*[,.;!?)]|\s+(?:and|or|to|into|until|then|in|over|with)\b)"
_PREPARATION = re.compile(
    rf"\b(?:{_QUALIFIER}|sifted|chopped|diced|minced|shredded|grated|ground|melted|softened|whipped|drained)\b",
    re.I,
)
# Keep link destinations, bare URLs, code spans and existing timestamp links intact.
_PROTECTED = re.compile(r"`[^`]*`|\[[^\]\n]*\]\([^)\n]*\)|https?://[^\s<>]+", re.I)
_OVEN_SETTING = re.compile(
    r"\b(?:(?:bake|roast|broil|air[- ]fry)\s+at|(?:preheat|heat|set)\s+(?:(?:the|your|an?)\s+)?"
    r"(?:oven|air[- ]fryer)\s+(?:to|at)|in\s+(?:the|your|an?)\s+(?:oven|air[- ]fryer)\s+at)\s*$", re.I,
)


def _unit(text: str) -> str:
    text = text.rstrip(".")
    if regional := _REGIONAL_UNIT.fullmatch(text):
        text = regional["base"]
    if text in {"C", "F"}:
        return "°" + text
    return next((key for key, pattern in _UNITS.items() if pattern.fullmatch(text)), "")


def _number(text: str, *, metric_display: bool = False) -> float | None:
    from importer.recipe import UNSURE_NUMBER, amount_value, fold_fractions

    text = fold_fractions(text).replace("−", "-")
    if re.search(UNSURE_NUMBER, text) and not (metric_display and re.fullmatch(r"-?\d+\.\d+", text)):
        return None
    unsigned = re.sub(r"\s*/\s*", "/", text.lstrip("-")).replace(",", ".")
    try:
        value = amount_value(unsigned)
    except ValueError:  # malformed OCR such as "1.2.3"
        return None
    return -value if value is not None and text.startswith("-") else value


@dataclass(frozen=True)
class _Measure:
    match: re.Match[str]
    unit: str
    amount: float | None
    upper: float | None

    @property
    def text(self) -> str:
        return self.match[0]

    @property
    def qualifier(self) -> str:
        return (self.match.groupdict().get("qualifier") or "").lower()


def _measurements(text: str, *, rendered: bool = False) -> list[_Measure]:
    matches = sorted([*_MEASURE.finditer(text), *_JP_SPOON.finditer(text)], key=lambda match: match.start())
    measures = []
    for match in matches:
        # A previously rendered metric value can legitimately have three decimal places.
        display = rendered and match["unit"] in {"mL", "g", "°C"}
        measures.append(_Measure(
            match, _unit(match["unit"]), _number(match["lower"], metric_display=display),
            _number(match["upper"], metric_display=display) if match["upper"] else None,
        ))
    return measures


def _display(value: float) -> str:
    return format(Decimal(f"{value:.12g}"), "f")


@dataclass(frozen=True)
class _Metric:
    unit: str
    amount: float
    upper: float | None = None
    approximate: bool = False

    def text(self, *, round_temperature: bool = False) -> str:
        lower, upper = self.amount, self.upper
        if round_temperature and self.unit == "°C":
            # Use whole degrees by default; keep extra precision for a narrow range.
            for places in (0, 1):
                if upper is None or round(lower, places) < round(upper, places):
                    lower = round(lower, places) or 0
                    upper = (round(upper, places) or 0) if upper is not None else None
                    break
        lower = _display(lower)
        upper = _display(upper) if upper is not None else None
        number = f"{lower}–{upper}" if upper is not None else lower
        return f"{'about ' if self.approximate else ''}{number} {self.unit}"


def _convert(unit: str, amount: float | None, upper: float | None, capacity: float | None = None) -> _Metric | None:
    if amount is None or (upper is not None and upper < amount):
        return None
    if unit in {"°C", "°F"}:
        offset, factor, target = (32, 5 / 9, "°C") if unit == "°F" else (0, 1, "°C")
    elif unit in _FIXED:
        offset, factor, target = 0, _FIXED[unit][0], "g" if unit in _MASS else "mL"
    elif unit in _CUP_SPOON and capacity is not None:
        offset, factor, target = 0, capacity, "mL"
    else:
        return None
    lower = (amount - offset) * factor
    higher = (upper - offset) * factor if upper is not None else None
    if not math.isfinite(lower) or (higher is not None and not math.isfinite(higher)):
        return None
    return _Metric(target, lower, higher)


def _from_measure(measure: _Measure, capacity: float | None = None) -> _Metric | None:
    if measure.match["upper"] and measure.upper is None:
        return None
    if measure.qualifier not in ("", "level"):
        capacity = None
    return _convert(measure.unit, measure.amount, measure.upper, capacity)


def _estimate(metric: _Metric) -> _Metric:
    # Three significant digits are ample for a conventional kitchen measure.
    return _Metric(metric.unit, float(f"{metric.amount:.3g}"),
                   float(f"{metric.upper:.3g}") if metric.upper is not None else None, approximate=True)


def _per_measure(text: str, unit: str) -> float | None:
    if match := _PER_MEASURE.match(text):
        if not match["per"] or _unit(match["per"]) == unit:
            if (value := _number(match["ml"])) is not None and value > 0:
                return value
    return None


def _capacities(text: str) -> list[tuple[str, float, bool]]:
    found = []
    for line in text.splitlines():
        for match in _CAPACITY.finditer(line):
            before, after = line[:match.start()].strip(), line[match.end():].strip(" .")
            if re.search(rf"{_APPROX}$", before, re.I) or re.match(r"\s*[-–—~〜]", after):
                continue
            # "2 cups = 480 mL" is a total, not a definition of a cup.
            if match["reverse"] and before and re.search(r"\d\s*$", before) and before != "1":
                continue
            if (value := _number(match["ml"] or match["volume"])) is not None and value > 0:
                whole_line = _DEFINITION.fullmatch(f"{before} " if before else "") is not None and not after
                found.append((_unit(match["reverse"] or match["measure"]), value, whole_line))
        if "each" in line.lower():
            for measure in _measurements(line):
                if measure.unit in _CUP_SPOON and (value := _per_measure(line[measure.match.end():], measure.unit)):
                    found.append((measure.unit, value, False))
    return found


def _capacity(unit: str, local: str, definitions: list[tuple[str, float, bool]]) -> float | None:
    local_values = {value for key, value, _ in _capacities(local) if key == unit}
    if local_values:
        return next(iter(local_values)) if len(local_values) == 1 else None
    values = {value for key, value, _ in definitions if key == unit}
    if len(values) == 1 and any(key == unit and whole_line for key, _, whole_line in definitions):
        return next(iter(values))
    return None


def _liquid_capacity(unit, local, definitions, label):
    capacity = _capacity(unit, local, definitions)
    if capacity is not None:
        return capacity, False
    # Conflicting or incomplete source capacities are a hold, not a reason to
    # fall back to a convention.
    if any(key == unit for key, _, _ in [*_capacities(local), *definitions]):
        return None, False
    if regional := _REGIONAL_UNIT.fullmatch(label):
        return _CONVENTIONAL_ML[regional["region"].lower()][unit], True
    return None, False


def _region(label):
    match = _REGIONAL_UNIT.fullmatch(label)
    return match["region"].lower() if match else None


def _liquid_mention(after):
    return re.match(rf"\s+(?:of\s+)?{_LIQUID.pattern}{_INGREDIENT_END}", after, re.I)


def _unresolved_volume_pair(after):
    return re.match(rf"\s*(?:\(|=|\|)\s*(?:{_APPROX}\s*)?{_ML}", after, re.I) is not None


def _pairs(text: str, measures: list[_Measure]) -> Iterator[tuple[_Measure, _Measure, re.Match[str], int]]:
    """Recognize explicitly adjacent alternatives, not unrelated amounts in the same line."""
    for index, (first, second) in enumerate(zip(measures, measures[1:])):
        bridge = text[first.match.end():second.match.start()]
        # "2 xícaras (220 mL) ou 320 g": the intermediate volume might be a per-cup size.
        if (first.unit in _CUP_SPOON and second.unit == "ml" and index + 2 < len(measures)
                and re.fullmatch(r"\s*\(\s*", bridge) and text[second.match.end():].startswith(")")):
            third = measures[index + 2]
            following = text[second.match.end() + 1:third.match.start()]
            if third.unit in _MASS and re.fullmatch(r"\s*(?:or|ou|\||｜)\s*", following, re.I):
                second, bridge = third, following
        match = _PAIR.fullmatch(bridge)
        if not match:
            continue
        end = second.match.end()
        if match["join"] == "(":
            close = re.match(r"\s*(?P<total>(?:in\s+)?total\s*)?\)", text[end:], re.I)
            if close is None:
                continue
            # A bare capacity after multiple cups can describe each cup (as in PT3).
            # An adjacent spoon pair is a total unless it names a per-spoon capacity.
            if first.unit == "cup" and second.unit == "ml" and not close["total"] and (
                first.amount != 1 or first.upper is not None
            ):
                continue
            end += close.end()
        elif match["join"].lower() in {"or", "ou", "/"} and match["name"].strip() and re.match(
            r"\s+[^\W\d_]+", text[end:],
        ):
            continue  # "1 cup milk or 200 g cream" is a choice, not an equivalent.
        if re.search(r"\b(?:and|or|then|with|for|to|into|at|e|com|para)\b", match["name"], re.I):
            continue
        yield first, second, match, end


def _conflicting_pair(left: _Metric | None, right: _Metric | None) -> bool:
    if left is None or right is None or left.unit != right.unit:
        return False
    if (left.upper is None) != (right.upper is None):
        return True
    # Allow customary recipe rounding (350 °F → 180 °C, 1 oz by weight → 30 g), but
    # check both ends of a range against the independently converted amounts.
    tolerance = {"abs_tol": 5, "rel_tol": 0} if left.unit == "°C" else {"rel_tol": 0.06}
    return not math.isclose(left.amount, right.amount, **tolerance) or (
        left.upper is not None and not math.isclose(left.upper, right.upper, **tolerance)
    )


def _same_amount(measure: _Measure, amount: float) -> bool:
    return measure.amount is not None and math.isclose(measure.amount, amount, abs_tol=0.005)


def _approximate(text: str, measure: _Measure) -> bool:
    return re.search(rf"{_APPROX}\s*$", text[:measure.match.start()], re.I) is not None


def _metric_note(notes: str | None, metric: _Metric, source: _Measure, original: str) -> str | None:
    limit = _LIMIT.search(original[:source.match.start()]) if source.match.string == original else None
    if limit:
        return _add_note(notes, f"{limit[0].strip()} {metric.text()}")
    if metric.approximate or metric.upper is not None:
        return _add_note(notes, metric.text())
    return notes


def _add_note(notes: str | None, text: str) -> str:
    if not notes:
        return text
    if text in notes.split("; "):
        return notes
    return f"{notes}; {text}"


def _ingredient(
    row: Ingredient, original: str, definitions: list[tuple[str, float, bool]],
) -> tuple[Ingredient, str | None]:
    unit = _unit((row.unit or "").strip())
    liquid = _LIQUID.fullmatch(row.name.strip())
    if row.quantity is None:
        return row, None
    stated = f"{row.quantity:g} {row.unit or ''}".rstrip()
    volume_warning = f"Check liquid volume for {row.name}: no evidenced mL for {stated}."
    if not unit:
        return row, volume_warning if liquid else None

    measures = _measurements(original)
    selected = [m for m in measures if m.unit == unit and _same_amount(m, row.quantity)]
    unreadable = any(m.unit == unit and m.amount is None for m in measures)
    # Keep the draft's selection when a line contains multiple uses or serving sizes.
    chosen = selected[0] if len(selected) == 1 else None
    notes = row.notes
    candidates: list[_Metric] = []
    for first, second, _, _ in _pairs(original, measures):
        if _conflicting_pair(_from_measure(first), _from_measure(second)):
            return row, f"Check metric measurement for {row.name}: conflicting equivalents in its source wording."
        if chosen is not first and chosen is not second:
            continue
        other = second if chosen is first else first
        if other.unit in _CUP_SPOON and unit in _FIXED:
            notes = _add_note(notes, other.text)
        if other.unit not in _PRIMARY or (unit in _TEMPERATURE) != (other.unit in _TEMPERATURE):
            continue
        if (chosen.upper is None) != (other.upper is None):
            continue
        if unit in {"g", "ml"} and other.unit != unit:
            if metric := _from_measure(other):
                notes = _add_note(notes, metric.text())
            continue
        if unit in _PRIMARY:
            continue
        metric = _from_measure(other)
        if metric is None:
            continue
        current = _from_measure(chosen)
        if current is None and unit not in {*_AMBIGUOUS_VOLUME, "degrees"}:
            continue
        if current and current.unit != metric.unit:
            continue
        candidates.append(_Metric(metric.unit, metric.amount, metric.upper,
                                  _approximate(original, other) or _approximate(original, chosen)))

    if candidates:
        if unit in _CUP_SPOON and chosen:
            notes = _add_note(notes, chosen.text)
        # If both grams and volume are stated, show both and make the relevant dimension primary.
        preferred = "mL" if _LIQUID.fullmatch(row.name.strip()) else "g"
        by_unit: dict[str, set[_Metric]] = {}
        for candidate in candidates:
            by_unit.setdefault(candidate.unit, set()).add(candidate)
        if all(len(values) == 1 for values in by_unit.values()):
            primary = next(iter(by_unit.pop(preferred, None) or by_unit.pop(candidates[0].unit)))
            for values in by_unit.values():
                notes = _add_note(notes, next(iter(values)).text())
            notes = _metric_note(notes, primary, chosen, original)
            result = row.model_copy(update={"quantity": primary.amount, "unit": primary.unit, "notes": notes})
            return result, volume_warning if liquid and primary.unit != "mL" else None
        return row, f"Check metric measurement for {row.name}: conflicting equivalents in its source wording."

    # Preserve the range convention of the contract (lower bound in quantity, full range in notes).
    if chosen is None and not selected:
        ranges = [m for m in _measurements(notes or "") if m.unit == unit and m.upper is not None
                  and _same_amount(m, row.quantity)]
        chosen = ranges[0] if len(ranges) == 1 else None
    capacity = None
    conventional = False
    if unit in _CUP_SPOON and liquid and chosen:
        capacity, conventional = _liquid_capacity(unit, original, definitions, chosen.match["unit"])
        remaining = chosen.match.string[chosen.match.end():]
        mention = _liquid_mention(remaining)
        if (_unresolved_volume_pair(remaining) and not _per_measure(remaining, unit)
                or mention and (_unresolved_volume_pair(remaining[mention.end():])
                                or _PREPARATION.match(remaining[mention.end():].lstrip(" ,(")))):
            capacity = None
        if any(qualifier.lower() != "level" for qualifier in re.findall(rf"\b{_QUALIFIER}\b", notes or "", re.I)):
            capacity = None
    metric = None
    if chosen or (not selected and not unreadable):
        if chosen and chosen.match["upper"] and chosen.upper is None:
            metric = None
        else:
            if chosen and chosen.qualifier not in ("", "level"):
                capacity = None
            amount = chosen.amount if chosen and unit not in {"g", "ml", "°C"} else row.quantity
            metric = _convert(unit, amount, chosen.upper if chosen else None, capacity)
    if metric is not None and metric.amount >= 0:
        if conventional:
            metric = _estimate(metric)
        if unit in _CUP_SPOON:
            notes = _add_note(notes, chosen.text if chosen else f"{row.quantity:g} {row.unit}")
        if chosen and (metric.unit != row.unit or metric.amount != row.quantity):
            approximate = metric.approximate or (chosen.match.string == original and _approximate(original, chosen))
            notes = _metric_note(notes, _Metric(metric.unit, metric.amount, metric.upper, approximate), chosen, original)
        if liquid and metric.unit == "g" and not any(
            item.unit == "ml" for item in _measurements(notes or "", rendered=True)
        ):
            return row.model_copy(update={"quantity": metric.amount, "unit": metric.unit, "notes": notes}), volume_warning
        return row.model_copy(update={"quantity": metric.amount, "unit": metric.unit, "notes": notes}), None
    name = f"{row.name} ({row.section})" if row.section else row.name
    return row, f"Check metric measurement for {name}: no reliable conversion for {row.quantity:g} {row.unit}."


def _instruction(
    text: str, linked_frames: list[str], definitions: list[tuple[str, float, bool]],
    equivalents: list[tuple[str, _Measure, _Metric | None]],
    *, historical: bool = False, sent_evidence: Sequence[str] | None = None,
) -> tuple[str, list[str]]:
    protected = [match.span() for match in _PROTECTED.finditer(text)]
    measures = [m for m in _measurements(text, rendered=True)
                if not any(start < m.match.end() and m.match.start() < end for start, end in protected)]
    paired = {}
    conflicts = []
    warnings = []
    for first, second, pair, end in _pairs(text, measures):
        if any(start < end and first.match.start() < stop for start, stop in protected):
            continue
        if (first.unit in _TEMPERATURE) != (second.unit in _TEMPERATURE):
            continue
        left, right = _from_measure(first), _from_measure(second)
        start = first.match.start()
        if _conflicting_pair(left, right):
            conflicts.append((start, end))
            warnings.append(f'conflicting equivalents in "{text[start:end]}".')
            continue
        if historical:
            # Only a plain, explicitly attached liquid equivalent can be
            # rendered as a pair in a historical edit.
            liquid_pair = (first.unit in _CUP_SPOON and second.unit == "ml"
                           or first.unit == "ml" and second.unit in _CUP_SPOON)
            if (not liquid_pair or pair["join"] != "(" or first.qualifier or second.qualifier
                    or not (_LIQUID.fullmatch(pair["name"].strip()) or
                            not pair["name"].strip() and _liquid_mention(text[end:]))):
                conflicts.append((start, end))
                # A held pair is skipped below; report a liquid that still has no mL.
                named = _liquid_mention(pair["name"]) or not pair["name"].strip() and _liquid_mention(text[end:])
                if named and first.unit not in _TEMPERATURE and "ml" not in {first.unit, second.unit}:
                    warnings.append(f'liquid volume: no evidenced mL for "{text[start:end]}".')
                continue
            rest = text[end:]
            if not pair["name"].strip() and (mention := _liquid_mention(rest)):
                rest = rest[mention.end():]
            if re.match(r"\s*(?:(?:or|ou)\b|[=|/])", rest, re.I):
                conflicts.append((start, end))
                warnings.append(f'liquid volume: alternative follows "{text[start:end]}".')
                continue
        if (first.upper is None) != (second.upper is None):
            continue
        if pair["name"].strip() and pair["join"].lower() in {"or", "ou", "/"}:
            continue
        same_dimension = left is None or right is None or left.unit == right.unit
        if first.unit not in _PRIMARY and right and second.unit in _PRIMARY and same_dimension:
            metric_text = f"{pair['approx'] or ''}{right.text()}"
            paired[start] = (end, f"{metric_text} ({first.text}){pair['name']}")
        elif left and first.unit in _PRIMARY and second.unit not in _PRIMARY and same_dimension:
            # Also recognizes the metric-first format emitted above. A historical
            # edit never rewrites an amount that is already metric.
            metric_text = first.text if historical or left.unit == first.match["unit"] else left.text()
            paired[start] = (end, metric_text + text[first.match.end():end])

    chunks = []
    cursor = 0
    for measure in measures:
        start, end = measure.match.span()
        if start < cursor:
            continue
        pair_end = paired[start][0] if start in paired else end
        if any(start < stop and conflict_start < pair_end for conflict_start, stop in conflicts):
            continue
        if start in paired:
            end, replacement = paired[start]
        else:
            before = re.split(r"[;.!?]", text[:start])[-1]
            after = text[end:]
            clause = before + re.split(r"[;.!?]", after)[0]
            liquid = _liquid_mention(after)
            parenthetical = re.match(r"\s*\([^()]*\)", after)
            measured_liquid = liquid or (parenthetical and _liquid_mention(after[parenthetical.end():]))
            if historical:
                if measure.unit in _PRIMARY:
                    if measure.unit == "g" and liquid and not _unresolved_volume_pair(after[liquid.end():]):
                        warnings.append(f'liquid volume: no evidenced mL for "{measure.text}{liquid[0]}".')
                    continue
                if measure.unit == "°F":
                    if (measure.match["unit"] == "F" or not _OVEN_SETTING.search(before)
                            or not re.match(r"\s*(?:for\b|until\b|,\s*then\b|[.!?;]|$)", after, re.I)
                            or re.search(r"\bor\b|[=|]", clause, re.I)
                            and any(item.unit in _TEMPERATURE for item in _measurements(clause))):
                        continue
                elif (re.search(r"[=|]|\b(?:or|ou)\b", clause, re.I)
                      or measure.qualifier or _LIMIT.search(before)):
                    if measured_liquid:
                        warnings.append(f'liquid volume: qualifier or alternative needs review for "{measure.text}".')
                    continue
                elif measure.unit not in {*_FIXED, *_CUP_SPOON}:
                    if measured_liquid or measure.unit in {"fl oz", "other volume"}:
                        warnings.append(f'liquid volume: no reliable mL conversion for "{measure.text}".')
                    else:
                        warnings.append(f'no reliable conversion for "{measure.text}".')
                    continue
            thermal = list(_THERMAL.finditer(before))
            angles = list(_ANGLE.finditer(before))
            if measure.unit in _TEMPERATURE and angles and (not thermal or angles[-1].start() > thermal[-1].start()):
                continue
            if (measure.unit == "degrees" or measure.match["unit"] in {"C", "F"}) and not _THERMAL.search(clause):
                continue
            capacity = None
            metric = None
            conventional = False
            thermal_unit = measure.unit
            if measure.unit in _CUP_SPOON:
                matches = {
                    equivalent for name, source, equivalent in equivalents
                    if measure.unit == source.unit and measure.amount == source.amount
                    and measure.upper == source.upper
                    and measure.qualifier == source.qualifier
                    and _region(measure.match["unit"]) == _region(source.match["unit"])
                    and (mention := re.match(rf"\s+(?:of\s+)?{re.escape(name)}{_INGREDIENT_END}", after, re.I))
                    and not _PREPARATION.match(after[mention.end():].lstrip(" ,("))
                }
                if len(matches) == 1:
                    metric = next(iter(matches))
                per = _PER_MEASURE.match(after)
                if per and (not historical or _liquid_mention(after[per.end():])):
                    capacity = _per_measure(after, measure.unit)
                elif (not matches and liquid and not _unresolved_volume_pair(after[liquid.end():])
                      and not _PREPARATION.match(after[liquid.end():].lstrip(" ,("))):
                    capacity, conventional = _liquid_capacity(measure.unit, clause, definitions, measure.match["unit"])
                    if conventional and sent_evidence is not None and not any(
                        re.search(rf"(?<!\w){re.escape(measure.text)}(?!\w)", line, re.I) for line in sent_evidence
                    ):
                        capacity, conventional = None, False
            if measure.unit == "degrees" and measure.amount is not None:
                # An explicit scale in the step's linked recipe frame can disambiguate
                # matching numerals. Neither language nor a plausible oven setting can.
                scales = {
                    item.unit for frame in linked_frames for item in _measurements(frame)
                    if item.unit in {"°C", "°F"} and item.match["unit"] not in {"C", "F"}
                    and item.amount == measure.amount and item.upper == measure.upper and _THERMAL.search(frame)
                }
                if len(scales) == 1 and not (measure.match["upper"] and measure.upper is None):
                    thermal_unit = scales.pop()
                    metric = _convert(thermal_unit, measure.amount, measure.upper)
            metric = metric or _from_measure(measure, capacity)
            if metric is None:
                prefix = "liquid volume: " if historical and measured_liquid else ""
                warnings.append(f'{prefix}no reliable conversion for "{measure.text}".')
                continue
            if liquid and metric.unit == "g" and not _unresolved_volume_pair(after[liquid.end():]):
                prefix = "liquid volume: " if historical else ""
                warnings.append(f'{prefix}no evidenced mL for "{measure.text}{liquid[0]}".')
                if historical:
                    continue
            if conventional:
                metric = _estimate(metric)
            if measure.match["unit"] == metric.unit:
                continue
            replacement = metric.text(round_temperature=thermal_unit == "°F")
            if metric.approximate and re.search(rf"{_APPROX}\s*$", before, re.I):
                replacement = replacement.removeprefix("about ")
            if measure.unit in _CUP_SPOON:
                replacement += f" ({measure.text})"
        chunks.extend((text[cursor:start], replacement))
        cursor = end
    return "".join([*chunks, text[cursor:]]), warnings


def normalize_measurements(
    ingredients: list[Ingredient], steps: list[Step], sent_evidence: Sequence[str] | None,
) -> tuple[list[Ingredient], list[Step], list[str], set[int]]:
    from importer.recipe import _says, _stated_numbers, _unit_words, comparable

    definitions = []
    frame_lines: dict[int, list[str]] = {}
    for text in sent_evidence or ():
        for line in text.splitlines():
            if match := re.match(r"t=(\d+)s \| ", line):
                fields = line[match.end():].split(" | ")
                for field in fields:
                    if field.startswith("on-screen text: "):
                        caption = field.removeprefix("on-screen text: ")
                        frame_lines.setdefault(int(match[1]), []).extend(caption.split(" / "))
                        definitions.extend(_capacities(caption.replace(" / ", "\n")))
            else:
                definitions.extend(_capacities(line))
    warnings = []
    rows = []
    supported_metric = set()
    equivalents = []
    for index, row in enumerate(ingredients):
        original = (row.original_text or "").strip()
        if original and sent_evidence is not None and not any(
            re.search(rf"(?<!\w){re.escape(original)}(?!\w)", text, re.I) for text in sent_evidence
        ):
            original = ""
        normalized, warning = _ingredient(row, original, definitions)
        rows.append(normalized)
        if original and normalized.quantity is not None:
            tokens = comparable(original).split()
            # Fixed conversions also work when the source spells out the amount. Use
            # the evidence validator's same lexical rules for those readings.
            if normalized.unit in {"g", "mL"}:
                for source_unit, (factor, _) in _FIXED.items():
                    if (source_unit in _MASS) != (normalized.unit == "g"):
                        continue
                    if (any(_says(tokens, word) for word in _unit_words(source_unit))
                            and any(math.isclose(value * factor, normalized.quantity, abs_tol=0.005)
                                    for value in _stated_numbers(tokens))):
                        supported_metric.add(index)
                        break
            for source in _measurements(original):
                if source.amount is None or source.amount < 0:
                    continue
                # Replay from the quoted measure to recognize an already normalized recipe
                # without exempting an unsupported model conversion from evidence checks.
                quoted = row.model_copy(update={"unit": source.match["unit"], "quantity": source.amount})
                converted, problem = _ingredient(quoted, original, definitions)
                agrees = (not problem and converted.unit == normalized.unit and converted.quantity is not None
                          and math.isclose(converted.quantity, normalized.quantity, abs_tol=0.005))
                if agrees:
                    supported_metric.add(index)
                if source.unit in _CUP_SPOON:
                    metric = None
                    if agrees:
                        approx = f"about {converted.quantity:.12g} {converted.unit}" in (converted.notes or "")
                        metric = _Metric(converted.unit, converted.quantity, approximate=approx)
                    # Do not transfer a range's lower bound or a preparation inferred from translated notes.
                    if source.upper is None:
                        # The quantity qualifier is matched directly. Separate preparation
                        # wording in notes may not apply to a second mention in the steps.
                        if prep := _PREPARATION.search(row.notes or ""):
                            if prep[0].lower() != source.qualifier:
                                metric = None
                        equivalents.append((row.name.strip(), source, metric))
        if warning:
            warnings.append(warning)
    new_steps = []
    for number, step in enumerate(steps, 1):
        linked_frames = [frame for time in {step.timestamp_seconds, step.image_timestamp_seconds}
                         for frame in frame_lines.get(time, [])]
        instruction, unresolved = _instruction(
            step.instruction, linked_frames, definitions, equivalents, sent_evidence=sent_evidence,
        )
        new_steps.append(step.model_copy(update={"instruction": instruction}))
        warnings.extend(f"Check metric measurement in step {number}: {problem}" for problem in unresolved)
    return rows, new_steps, warnings, supported_metric
