"""Recipe contract v1: the importer's own recipe format, independent of Mealie and of the model.

``RecipeDraft`` is the part the model generates. ``draft_json_schema()`` turns it into the JSON Schema passed to
Ollama's ``format``, and the reply is validated with ``RecipeDraft.model_validate_json``: one definition for both.
``Recipe`` is the draft plus what the importer already knows (schema version, source, provenance); it is what
``recipe.json`` holds. JSON keys are camelCase; unknown values are ``null``.

The models hold only type rules (strict JSON types, no unknown keys, non-negative numbers). ``validate_draft()`` adds
the rules that need context (the markers, frames and evidence text that were sent, the video duration) and turns a
draft into a ``Recipe``. Contract fields, validation rules, the Mealie mapping and the link rules:
docs/ARCHITECTURE.md §4.
"""

import itertools
import json
import math
import re
import unicodedata
from collections.abc import Collection, Sequence
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from importer.metric import normalize_measurements

SCHEMA_VERSION = 1
OTHER_SECTION = "Other"  # Mealie title for ungrouped ingredients after a named section

_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def _finite_non_negative[N: (int, float)](value: N) -> N:
    if not 0 <= value < math.inf:  # also rejects NaN
        raise ValueError("must be a finite number >= 0")
    return value


# AfterValidator keeps the rule out of the JSON Schema, so the model-facing schema stays grammar-safe.
NonNegInt = Annotated[int, AfterValidator(_finite_non_negative)]
NonNegFloat = Annotated[float, AfterValidator(_finite_non_negative)]


def _integer(value: Any) -> Any:
    # Literal compares by equality, so strict mode alone would accept true and 1.0 for 1.
    if type(value) is not int:
        raise ValueError("must be an integer")
    return value


class _Contract(BaseModel):
    """Shared rules: camelCase JSON keys only, strict JSON types (no "2" for 2), unknown keys rejected.

    Code that builds a model from Python field names passes ``by_name=True`` to ``model_validate``.
    """

    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_alias=True,
        validate_by_name=False,
        serialize_by_alias=True,
        extra="forbid",
        strict=True,
    )


class Ingredient(_Contract):
    name: str
    quantity: NonNegFloat | None  # null when not stated or "to taste"; a range keeps its lower bound
    unit: str | None
    notes: str | None
    section: str | None  # group such as "Sauce"; null when the source does not group ingredients
    optional: bool
    original_text: str | None  # the line as stated in the source, e.g. "2-3 cloves garlic"


class Step(_Contract):
    instruction: str
    timestamp_seconds: NonNegInt | None  # transcript marker or matching recipe frame for the step
    image_timestamp_seconds: NonNegInt | None  # a frame that was sent and shows the step


class RecipeDraft(_Contract):
    """What the model generates. Field order is the generation order: append, do not reorder."""

    title: str
    description: str | None
    servings: NonNegInt | None
    prep_time_minutes: NonNegInt | None
    cook_time_minutes: NonNegInt | None
    ingredients: list[Ingredient]
    steps: list[Step]
    tags: list[str]
    cover_image_timestamp_seconds: NonNegInt | None  # a frame that was sent and shows the finished dish
    warnings: list[str]


class Source(_Contract):
    type: Literal["youtube"]
    video_id: Annotated[str, Field(pattern=f"^{_VIDEO_ID.pattern}$")]
    url: str  # canonical watch URL, see youtube_url()
    channel: str | None

    @model_validator(mode="after")
    def _url_is_canonical(self) -> Self:
        if self.url != youtube_url(self.video_id):
            raise ValueError("url must be https://www.youtube.com/watch?v=<videoId>")
        return self


class CreatorCommentProvenance(_Contract):
    """Counts for the comment evidence sent to the model, with no text or identifiers."""

    count: Annotated[int, Field(ge=1, le=2)]
    pinned: Annotated[int, Field(ge=0)]
    excerpted: bool

    @model_validator(mode="after")
    def _pinned_within_count(self) -> Self:
        if self.pinned > self.count:
            raise ValueError("pinned comments cannot exceed the supplied count")
        return self


class Provenance(_Contract):
    """Where the transcript came from and whether comment evidence was supplied."""

    transcript: Literal["manual-subtitles", "whisper", "asr-captions", "none"]
    transcript_language: str | None  # language code of the transcript, e.g. "ja"
    creator_comments: CreatorCommentProvenance | None = Field(default=None, exclude_if=lambda value: value is None)


class Recipe(RecipeDraft):
    """The full contract stored in recipe.json: the draft plus importer-owned fields the model never generates."""

    schema_version: Annotated[Literal[1], BeforeValidator(_integer)]
    source: Source
    provenance: Provenance

    @classmethod
    def from_draft(cls, draft: RecipeDraft, *, source: Source, provenance: Provenance) -> Self:
        # Dumped, not passed as instances: pydantic does not revalidate model instances, and model_copy() (used for
        # repairs) does not validate either.
        return cls.model_validate({
            "schemaVersion": SCHEMA_VERSION,
            "source": source.model_dump(),
            "provenance": provenance.model_dump(),
            **draft.model_dump(include=set(RecipeDraft.model_fields)),
        })


class RecipeValidationError(Exception):
    """The draft cannot become a usable recipe. Flag the import for manual review; never retry with another model."""


def validate_draft(
    draft: RecipeDraft,
    *,
    source: Source,
    provenance: Provenance,
    duration_seconds: float,
    marker_seconds: Collection[int],
    frame_seconds: Collection[int],
    non_recipe_frame_seconds: Collection[int] = (),
    sent_evidence: Sequence[str] | None = None,
) -> Recipe:
    """Apply the rules the model cannot be trusted with (ADR 0004) and return the full recipe.

    ``marker_seconds``, ``frame_seconds``, ``non_recipe_frame_seconds`` and ``sent_evidence`` are what synthesis sent
    and classified (``SynthesisResult``). Unusable values are repaired: set to null with a warning, or re-split without
    loss. A draft without a title, ingredients or steps raises RecipeValidationError. With ``sent_evidence``, check
    each quantity against its source wording and recover clearly supported ingredients from shared lines. Rules:
    docs/ARCHITECTURE.md §4.
    """
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, (int, float)) or not (
        0 < duration_seconds < math.inf
    ):
        raise ValueError(f"duration_seconds must be a positive finite number, got {duration_seconds!r}")

    def in_video(seconds: Collection[int]) -> set[int]:
        return {second for second in seconds if 0 <= second <= duration_seconds}

    markers = in_video(marker_seconds)
    recipe_frames = in_video(frame_seconds) - set(non_recipe_frame_seconds)
    repairs: list[str] = []

    ingredients = [_resplit(ingredient) for ingredient in draft.ingredients if ingredient.name.strip()]
    if dropped := len(draft.ingredients) - len(ingredients):
        repairs.append(f"Dropped {_plural(dropped, 'ingredient')} without a name.")
    steps = [step for step in draft.steps if step.instruction.strip()]
    if dropped := len(draft.steps) - len(steps):
        repairs.append(f"Dropped {_plural(dropped, 'empty step')}.")

    problems = [
        problem
        for problem, missing in (("no title", not draft.title.strip()), ("no ingredients", not ingredients),
                                 ("no steps", not steps))
        if missing
    ]
    if problems:
        raise RecipeValidationError(
            f"The recipe draft is unusable ({', '.join(problems)}); check that the video shows a recipe and flag the "
            "import for manual review."
        )

    if sent_evidence:
        ingredients = _recover_shared_ingredients(ingredients, steps, sent_evidence)

    unlinked, out_of_order, without_image = [], [], []
    last_link = -1
    for index, step in enumerate(steps):
        update: dict[str, Any] = {}
        link = step.timestamp_seconds
        if link is not None:
            if link not in markers and not (link == step.image_timestamp_seconds and link in recipe_frames):
                update["timestamp_seconds"] = None
                unlinked.append(index + 1)
            elif link < last_link:
                update["timestamp_seconds"] = None
                out_of_order.append(index + 1)
            else:
                last_link = link
        if step.image_timestamp_seconds is not None and step.image_timestamp_seconds not in recipe_frames:
            update["image_timestamp_seconds"] = None
            without_image.append(index + 1)
        steps[index] = step.model_copy(update=update)
    if unlinked:
        repairs.append(f"Removed the video link from {_numbered('step', unlinked)}: "
                       "its time matched neither a sent transcript marker nor the step's sent recipe frame.")
    if out_of_order:
        repairs.append(f"Removed the video link from {_numbered('step', out_of_order)}: "
                       "its time was earlier than a preceding step's link.")
    if without_image:
        repairs.append(f"Removed the image from {_numbered('step', without_image)}: "
                       "it was not a recipe frame of the video.")
    cover = draft.cover_image_timestamp_seconds
    if cover is not None and cover not in recipe_frames:
        cover = None
        repairs.append("Removed the cover frame: it was not a recipe frame of the video.")
    if non_recipe_frame_seconds:
        times = ", ".join(_clock(second) for second in sorted(set(non_recipe_frame_seconds)))
        repairs.append(f"Frames at {times} were ignored because they do not show this recipe.")

    # "Quantity not stated" warnings come from code (the model omits some); the model's own copies are dropped, but a
    # model warning for an ingredient that does have a quantity is the strongest sign of an invented one: keep it.
    not_stated = []
    unquantified = set()
    stated = {}
    stated_by_section = {}
    for ingredient in ingredients:
        name = ingredient.name.strip()
        if ingredient.quantity is None:
            unquantified.add(_warning_key(name))
            if _warning_key(ingredient.notes or "") not in _STATED_AMOUNT_NOTES:
                not_stated.append(f"{_NOT_STATED}{name}")
        else:
            stated[_warning_key(name)] = name
            section = (ingredient.section or "").strip()
            if section:
                label = f"{name} ({section})"
                stated_by_section[_section_warning_key(_warning_key(label))] = label
    model_warnings = []
    for warning in draft.warnings:
        if _mentions_any(warning, non_recipe_frame_seconds):
            continue
        key = _warning_key(warning)
        name = None
        if key.startswith(_NOT_STATED_KEY):
            name_key = key.removeprefix(_NOT_STATED_KEY)
            if name_key in unquantified:
                continue
            name = stated.get(name_key)
            if name is None and re.fullmatch(r".+ \(.+\)", name_key):
                name = stated_by_section.get(_section_warning_key(name_key))
                if name is None:
                    continue  # the row check already covers unquantified rows; absent rows have no quantity to check
        model_warnings.append(f"Check the quantity of {name}: the model reported it as not stated." if name
                              else warning)
    ingredients, steps, metric_warnings, supported_metric = normalize_measurements(
        ingredients, steps, sent_evidence,
    )
    unsupported = _evidence_warnings(ingredients, sent_evidence, supported_metric) if sent_evidence is not None else []
    warnings = _unique(model_warnings + not_stated + unsupported + repairs + metric_warnings)

    repaired = draft.model_copy(update={
        "ingredients": ingredients,
        "steps": steps,
        "cover_image_timestamp_seconds": cover,
        "warnings": warnings,
    })
    return Recipe.from_draft(repaired, source=source, provenance=provenance)


_NOT_STATED = "Quantity not stated for "
_NOT_STATED_KEY = _NOT_STATED.casefold()
_STATED_AMOUNT_NOTES = {"to taste", "as needed", "pinch", "a pinch", "1 pinch", "one pinch"}
# A number as written in ingredient lines: 2, 1.5, 1/2, and mixed numbers "1 1/2" and "1と1/2" (Japanese "and").
_AMOUNT = r"\d+(?:\.\d+)?(?:/\d+)?(?:(?:\s+|と)\d+/\d+)?"
# One amount or a range ("2-3", "2〜3"), read with amount_value() after fold_fractions(); shared with the stage-3
# caption check. A unit never starts with a dash: "1-inch piece" is a size, not "1 -inch".
AMOUNT_OR_RANGE = rf"(?P<amount>{_AMOUNT})(?:\s*[-–~〜]\s*(?P<upper>{_AMOUNT}))?"
# One comma or point that could mark thousands ("1,500" or "1.500"), or multiple separators.
UNSURE_NUMBER = r"(?<![\d.,])(?:[1-9]\d{0,2}[.,]\d{3}(?![.,]?\d)|\d+(?:[.,]\d+){2,})"
_GLUED = (
    re.compile(AMOUNT_OR_RANGE),
    re.compile(rf"{AMOUNT_OR_RANGE}\s*(?P<unit>[^\d\s\-–~〜][^\d]*)"),  # 15cm, 2 tbsp, 1/2 cup, 2〜3片
    re.compile(rf"(?P<unit>[^\d\s][^\d]*?)\s*{AMOUNT_OR_RANGE}"),  # 大さじ2, 小さじ1/2, 大さじ1〜2 (Japanese order)
)
# NFKC turns "1½" into "11⁄2": a digit directly before a vulgar fraction gets a space first ("1 ½" -> "1 1/2").
_DIGIT_BEFORE_FRACTION = re.compile(r"(\d)(?=[\u00bc-\u00be\u2150-\u215e\u2189])")
# Only exact equivalents (大さじ = 15 ml, 小さじ = 5 ml); other units stay as stated (docs/FINDINGS.md §4: English units).
_UNIT_NAMES = {"大さじ": "tbsp", "小さじ": "tsp"}


def _resplit(ingredient: Ingredient) -> Ingredient:
    """Split a quantity glued into the unit ("15cm", "大さじ2") into quantity and unit, without losing anything.

    A glued range ("2〜3片") keeps its lower bound as the quantity and the range text in the notes. If the glued
    number contradicts a stated quantity (e.g. 2 × "15cm"), the quantity stays and the glued text moves to the notes.
    An amount with ambiguous separators or a nonfinite value (division by zero, hundreds of digits) is left as stated.
    """
    if ingredient.unit is None:
        return ingredient
    text = fold_fractions(ingredient.unit).strip()
    match = next((m for pattern in _GLUED if (m := pattern.fullmatch(text))), None)
    if match is None:
        unit = _UNIT_NAMES.get(text)
        return ingredient.model_copy(update={"unit": unit}) if unit else ingredient
    amount_text, upper_text = match["amount"], match["upper"]
    if any(re.search(UNSURE_NUMBER, part) for part in (amount_text, upper_text) if part):
        return ingredient
    amount = amount_value(amount_text)
    upper = amount_value(upper_text) if upper_text else None
    if amount is None or (upper_text and (upper is None or upper <= amount)):
        return ingredient
    unit = (match.groupdict().get("unit") or "").strip()
    unit = _UNIT_NAMES.get(unit, unit) or None
    stated_text = f"{ingredient.unit}, {ingredient.notes}" if ingredient.notes else ingredient.unit
    if ingredient.quantity is None or math.isclose(ingredient.quantity, amount):
        notes = stated_text if upper is not None else ingredient.notes
        return ingredient.model_copy(update={"quantity": amount, "unit": unit, "notes": notes})
    return ingredient.model_copy(update={"unit": None, "notes": stated_text})


def fold_fractions(text: str) -> str:
    """NFKC, with vulgar fractions as ASCII fractions: "1½" -> "1 1/2", "大さじ１½" -> "大さじ1 1/2"."""
    return unicodedata.normalize("NFKC", _DIGIT_BEFORE_FRACTION.sub(r"\1 ", text)).replace("\u2044", "/")


def amount_value(text: str) -> float | None:
    """The value of an ``AMOUNT_OR_RANGE`` amount ("1 1/2" -> 1.5), or None when it is not a finite number."""
    total = 0.0
    for part in re.split(r"\s+|と", text):
        numerator, _, denominator = part.partition("/")
        values = float(numerator), float(denominator or 1)
        if not all(map(math.isfinite, values)) or values[1] == 0:  # float("9" * 400) is inf; 1/inf would be 0
            return None
        total += values[0] / values[1]
    return total if math.isfinite(total) else None


# Han, hiragana and katakana: scripts written without spaces between words, so each character is a token.
_CJK = "\u3005-\u3007\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"
# One form per kind of separator between digits: fraction slash and range dash (fold_fractions handles U+2044).
_DIGIT_SEPARATORS = str.maketrans({"\u2215": "/", **dict.fromkeys("\u2010\u2012\u2013\u2014\u2212~\u301c", "-")})
# Spacing around a separator between digits: any around "/", and on both sides or neither around "," and ".", so
# "1 , 5" is "1,5" but "1, 5" stays two numbers.
_SPACED_SEPARATOR = re.compile(r"(?<=\d)(?:\s*(/)\s*|\s+([.,])\s+)(?=\d)")
_LEADING_POINT = re.compile(r"(?<![\d.])\.(?=\d)")  # ".5" is "0.5"
# Normalize decimal commas only where the original notation is unambiguous.
_DECIMAL_COMMA = re.compile(rf"(?!{UNSURE_NUMBER})(?<![\d.,])(\d+),(?=\d+(?![.,]?\d))")
_SWAP_MARKS = str.maketrans(",.", ".,")
_GROUPED_NUMBER = re.compile(r"-?(?:\d+|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?")
WORD = re.compile(rf"[^\W\d_{_CJK}]+")  # a run of letters other than Chinese or Japanese characters
# A number (with a leading minus, unsure, or an amount or range as validate_draft reads them), one Chinese or Japanese
# character, or a word.
_TOKEN = re.compile(
    rf"(?P<sign>(?<![\w.])-)?(?:(?P<unsure>{UNSURE_NUMBER})|{AMOUNT_OR_RANGE})|(?![\W_])[{_CJK}]|{WORD.pattern}"
)


def comparable(text: str) -> str:
    """Tokens separated by single spaces, ignoring case, punctuation and character width, with numbers by value.

    A quote matches only whole tokens. Each Chinese or Japanese character, each number and each run of other letters
    is a token, so spacing matters only inside a number or a run of letters: "Skin-on" equals "skin on", "500g" equals
    "500 g" and "みりん 大さじ2" equals "みりん大さじ２", but "soy sauce" differs from "soysauce".

    Numbers are read as ``validate_draft`` reads amounts: "1½", "1 1/2" and "1.5" are equal, and so are "1 / 2" and
    "1/2", "2 - 3", "2-3" and "2〜3", "1 , 5", "1,5" and "1.5". "1/2" never equals "12" or "1.2", ".5" never equals
    "5", and "-18" never equals "18". An unsure number ("1,500", "1.500") is kept as written and marked with "?", so it
    equals only the same notation. Accents stay: "açúcar" differs from "acucar".
    """
    folded = fold_fractions(text).casefold().translate(_DIGIT_SEPARATORS)
    folded = _LEADING_POINT.sub("0.", _SPACED_SEPARATOR.sub(r"\1\2", folded))
    return " ".join(map(_token, _TOKEN.finditer(_DECIMAL_COMMA.sub(r"\1.", folded))))


def _token(match: re.Match[str]) -> str:
    if match["amount"] is None:  # a word, a Chinese or Japanese character, or an unsure number
        return match[0] + "?" * bool(match["unsure"])
    values = [amount_value(text) for text in (match["amount"], match["upper"]) if text]
    if None in values:  # not a finite number: compared only as written
        return "".join(match[0].split()) + "?"
    if match["sign"]:
        values[0] = -values[0]
    return "-".join(f"{value:.12g}" for value in values)  # "1.5", "2-3"


def number_readings(token: str) -> set[str]:
    """Canonical readings of a single amount; ranges and unreadable values have no scalar readings."""
    if not token.endswith("?"):
        # A normalized number can have a leading minus or a minus in its exponent. Other dashes mark a range.
        if token.lstrip("-")[:1].isdigit() and not re.search(r"(?<!e)-", token[1:]):
            return {token}
        return set()
    text = token[:-1]
    readings = set()
    for notation in (text, text.translate(_SWAP_MARKS)):
        if _GROUPED_NUMBER.fullmatch(notation):
            value = amount_value(notation.replace(",", ""))
            if value is not None:
                readings.add(f"{value:.12g}")  # same precision as _token
    return readings


# Number words a source wording may use (English, Portuguese, Japanese), by comparable token.
_NUMBER_WORDS = {
    **{word: value for value, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen".split())},
    **{word: 10 * tens for tens, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)},
    "half": 0.5, "quarter": 0.25, "couple": 2, "dozen": 12,
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "três": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8,
    "nove": 9, "dez": 10, "meio": 0.5, "meia": 0.5, "metade": 0.5,
}
_KANJI_NUMBERS = dict(zip("一二三四五六七八九", range(1, 10))) | {"十": 10, "百": 100}
_KANA_NUMBERS = {"ひとつ": 1, "ふたつ": 2, "みっつ": 3, "よっつ": 4, "いつつ": 5}
_VAGUE_AMOUNTS = {"few", "little", "bit", "lot", "splash", "drizzle", "dash", "touch", "gosto"}  # "a few" is not 1
# The units the recipe prompt names, and other common ones, with their spellings in the sources (plural -s/-es aside).
_UNIT_WORDS = [{comparable(word) for word in words} for words in (
    ("tbsp", "tbs", "tablespoon", "大さじ", "colher de sopa"),
    ("tsp", "teaspoon", "小さじ", "colher de chá"),
    ("cup", "カップ", "xícara"),
    ("g", "gram", "gramme", "grama", "グラム"),
    ("kg", "kilo", "kilogram", "quilo", "キロ"),
    ("ml", "milliliter", "millilitre", "mililitro", "cc", "ミリリットル"),
    ("l", "liter", "litre", "litro", "リットル"),
    ("lb", "pound"),
    ("oz", "ounce"),
    ("clove", "片", "dente"),
    ("leaf", "leaves", "folha"),
    ("pinch", "つまみ", "pitada"),
    ("piece", "個", "切れ", "pedaço"),
    ("slice", "枚", "fatia"),
    ("can", "缶", "lata"),
    ("cm", "centimeter", "centimetre", "センチ", "centímetro"),
)]
_MEASURE_WORDS = {word for words in _UNIT_WORDS for word in words if WORD.fullmatch(word)}  # "cup", "xícara"


def _says(tokens: Sequence[str], phrase: str) -> bool:
    """Whether the phrase's tokens occur in ``tokens`` in a row; a word may carry a plural -s or -es."""
    words = phrase.split()
    return any(
        all(token in (word, f"{word}s", f"{word}es") for token, word in zip(tokens[start:start + len(words)], words))
        for start in range(len(tokens) - len(words) + 1)
    )


def _unit_words(unit: str) -> set[str]:
    """The comparable spellings of a draft unit: as written and, for a known unit, all its synonyms."""
    written = comparable(unit)
    known = next((words for words in _UNIT_WORDS if any(
        len(word.split()) == len(written.split()) and _says(written.split(), word) for word in words
    )), set())
    return known | {written}


def _token_numbers(token: str) -> set[float]:
    """The values a comparable token states: a number, a range's lower bound, each reading of an unsure number."""
    readings = number_readings(token)
    if not readings and token.lstrip("-")[:1].isdigit() and not token.endswith("?"):
        readings = {re.split(r"(?<=\d)-", token, maxsplit=1)[0]}  # "2-3": the lower bound
    return {float(reading) for reading in readings}


def _stated_numbers(tokens: Sequence[str]) -> set[float]:
    """Every value a source wording states, on its comparable tokens.

    Numbers as ``comparable`` reads them, "1 and 1/2", and number words: "two", "twenty five", "two hundred", "half a",
    "a cup", "one and a half", "a cup and a half", "three quarters", "uma xícara e meia", "十二", "2分の1", "ひとつ".
    """
    def half_follows(start: int) -> bool:  # "and a half" or "e meia", directly or after one measure word
        for at in (start, start + 1):
            if tokens[at:at + 3] == ["and", "a", "half"] or tokens[at:at + 2] in (
                ["and", "half"], ["e", "meia"], ["e", "meio"],
            ):
                return at == start or any(_says(tokens[start:start + 1], word) for word in _MEASURE_WORDS)
        return False

    values: set[float] = set()
    for i, token in enumerate(tokens):
        after = tokens[i + 1:i + 4]
        numbers = _token_numbers(token)
        if numbers:
            if after[:1] == ["and"] and len(after) > 1:  # "1 and 1/2"
                values |= {n + f for n in numbers for f in _token_numbers(after[1]) if f < 1}
            if after[:2] == ["分", "の"] and len(after) > 2:  # 2分の1
                values |= {m / n for n in numbers if n for m in _token_numbers(after[2])}
        elif token in _NUMBER_WORDS:
            number = _NUMBER_WORDS[token]
            if number >= 20 and after and _NUMBER_WORDS.get(after[0], 10) < 10:
                number += _NUMBER_WORDS[after[0]]  # twenty five
            if after[:1] == ["hundred"]:
                number *= 100
            if after[:1] in (["quarter"], ["quarters"]) and number >= 1:
                number *= 0.25  # three quarters
            numbers = {number}
        elif token in ("a", "an") and after and after[0] not in _VAGUE_AMOUNTS | _NUMBER_WORDS.keys() and tokens[
            i - 1:i
        ] not in (["half"], ["quarter"]):
            numbers = {1}  # "a cup", "an onion"; not "a few", "a half", or the "a" of "half a cup"
        elif token in _KANJI_NUMBERS and tokens[i - 1:i] and tokens[i - 1] in _KANJI_NUMBERS:
            continue  # inside a run read from its start
        elif token in _KANJI_NUMBERS:  # 十二 is 12, 二十 is 20
            total = current = 0
            for kanji in itertools.takewhile(_KANJI_NUMBERS.__contains__, tokens[i:]):
                if _KANJI_NUMBERS[kanji] >= 10:
                    total, current = total + (current or 1) * _KANJI_NUMBERS[kanji], 0
                else:
                    current = _KANJI_NUMBERS[kanji]
            numbers = {total + current}
        elif token == "半":
            numbers = {0.5}
        else:
            numbers = {value for kana, value in _KANA_NUMBERS.items() if "".join(tokens[i:i + len(kana)]) == kana}
        values |= numbers | {n + 0.5 for n in numbers if half_follows(i + 1)}
    return values


_INGREDIENT_ROW = re.compile(r"^\s*(?:ingredients\s*:?\s*|[•*;]\s*|[-–]\s*)(?:[-–]\s*)?(?=\d)", re.I)
_INGREDIENT_BOUNDARY = re.compile(r"\r?\n|(?=[•*;])")
_ATTACHED_LIST_DASH = re.compile(r"(?<![^\s•*;:])[-–](?=\d)")


def _quantity_evidence(text: str, ingredient_starts: set[str]) -> str:
    if not _ATTACHED_LIST_DASH.search(text):
        return comparable(text)

    def amount_first(text: str) -> bool:
        tokens = comparable(text).split(maxsplit=3)
        if len(tokens) < 2 or (len(tokens) > 2 and tokens[2].lstrip("-")[:1].isdigit()):
            return False
        word = tokens[1]
        return (
            word in ingredient_starts or word.removesuffix("s") in _MEASURE_WORDS
            or word.removesuffix("es") in _MEASURE_WORDS
        )

    def without_list_dash(line: str) -> str:
        row = _INGREDIENT_ROW.match(line)
        if not row or not amount_first(line[row.end():]):
            return line

        def replace(dash: re.Match[str]) -> str:
            # A measurement or ingredient name makes this look like a list item. Leave range dashes alone.
            if not line[:dash.start()].rstrip()[-1:].isdigit() and amount_first(line[dash.end():]):
                return " "
            return dash[0]

        return _ATTACHED_LIST_DASH.sub(replace, line)

    return comparable(" ".join(map(without_list_dash, _INGREDIENT_BOUNDARY.split(text))))


def _evidence_warnings(
    ingredients: Sequence[Ingredient], sent_evidence: Sequence[str], supported_metric: set[int],
) -> list[str]:
    """Warnings for quantities that their source wording does not support (docs/ARCHITECTURE.md §4).

    An ingredient with a quantity needs an originalText that is found, as whole words and numbers (``comparable``), in
    a text synthesis sent, and that states the quantity (a range by its lower bound) and the unit (as written or a
    known synonym). Values never change: the warning only asks to check them.
    """
    ingredient_starts = _MEASURE_WORDS | {
        words[0] for ingredient in ingredients if (words := comparable(ingredient.name).split())
    }
    sent = [f" {_quantity_evidence(text, ingredient_starts)} " for text in sent_evidence]
    warnings = []
    for index, ingredient in enumerate(ingredients):
        if ingredient.quantity is None:
            continue
        name, original = ingredient.name.strip(), ingredient.original_text or ""
        quoted = _quantity_evidence(original, ingredient_starts)
        original = " ".join(original.split())
        in_evidence = any(f" {quoted} " in text for text in sent)
        if not in_evidence:
            quoted = comparable(original)
            in_evidence = any(f" {quoted} " in text for text in sent)
        if not quoted:
            warnings.append(f"Check the quantity of {name}: no source wording was given for it.")
            continue
        if not in_evidence:
            warnings.append(f'Check the quantity of {name}: its source wording "{original}" is not in the video '
                            "evidence.")
            continue
        if index in supported_metric:
            continue
        tokens = quoted.split()
        missing = []
        if not any(math.isclose(ingredient.quantity, value, abs_tol=0.005) for value in _stated_numbers(tokens)):
            missing.append(f"{ingredient.quantity:g}")  # abs_tol: 0.33 for 1/3
        if ingredient.unit and not any(_says(tokens, word) for word in _unit_words(ingredient.unit)):
            missing.append(f'"{ingredient.unit.strip()}"')
        if missing:
            warnings.append(f"Check the quantity of {name}: {' and '.join(missing)} "
                            f"{'is' if len(missing) == 1 else 'are'} not in its source wording \"{original}\".")
    return warnings


_SHARED_INGREDIENT_TAIL = re.compile(
    rf"(?P<amount>{_AMOUNT})\s*(?P<unit>g|kg|ml|l|oz|lb|tbsp|tsp|cups?)\s+(?:of )?(?P<name>[a-z]+(?: [a-z]+)*)"
)
_ADD_CLAUSE = re.compile(r"(?:^|[.!?]\s+)add\s+([^.!?;:\n]+)", re.IGNORECASE)


def _recover_shared_ingredients(
    ingredients: list[Ingredient], steps: Sequence[Step], sent_evidence: Sequence[str],
) -> list[Ingredient]:
    """Recover a measured final item on a quoted English line when the method explicitly adds it."""
    added = set()
    for step in steps:
        for clause in _ADD_CLAUSE.findall(step.instruction.strip().lower()):
            if not re.search(r"\b(?:or|instead|if)\b", clause):
                added.update(item.strip() for item in re.split(r",|\band\b", clause))

    evidence_lines = {line.strip() for text in sent_evidence for line in text.splitlines()}
    names = [comparable(ingredient.name).split() for ingredient in ingredients]
    row_quotes = {comparable(ingredient.original_text or "") for ingredient in ingredients}
    recovered = []
    for ingredient in ingredients:
        recovered.append(ingredient)
        quote = (ingredient.original_text or "").strip()
        if ingredient.optional or ingredient.quantity is None or quote not in evidence_lines:
            continue
        head, _, tail = quote.rpartition(", ")
        match = _SHARED_INGREDIENT_TAIL.fullmatch(fold_fractions(tail).lower())
        if not head or match is None or match["name"] not in added:
            continue
        # A comma inside parentheses can be part of a conversion; don't recover from a bracketed phrase.
        unbracketed = re.sub(r"\([^()]*\)", "", head)
        if re.search(r"[\[\]{}()]|\b(?:or|instead)\s*$", unbracketed, re.IGNORECASE):
            continue
        name = match["name"]
        if not _says(comparable(unbracketed).split(), comparable(ingredient.name)):
            continue
        if _says(comparable(head).split(), name) or comparable(tail) in row_quotes:
            continue
        if any(_says(tokens, name) or _says(name.split(), " ".join(tokens)) for tokens in names if tokens):
            continue
        if re.search(UNSURE_NUMBER, match["amount"]) or (quantity := amount_value(match["amount"])) is None:
            continue
        recovered.append(Ingredient(
            name=name, quantity=quantity, unit=match["unit"].removesuffix("s"),
            notes=None, section=ingredient.section, optional=False, originalText=tail,
        ))
        names.append(name.split())
    return recovered


def _mentions_any(warning: str, seconds: Collection[int]) -> bool:
    """Whether the warning names one of these video times as synthesis sent it ("t=150s", "150s") or as a clock."""
    for second in seconds:
        minutes, rest = divmod(second, 60)
        hours, minutes = divmod(minutes, 60)
        clock = f"{hours}:{minutes:02d}:{rest:02d}" if hours else f"0?{minutes}:{rest:02d}"
        if re.search(rf"(?:\bt\s*=\s*|(?<![\w.:])){second}\s*s\b|(?<![\d:]){clock}(?![\d:])", warning):
            return True
    return False


def _warning_key(warning: str) -> str:
    return " ".join(warning.casefold().split()).rstrip(".!")


def _section_warning_key(key: str) -> str:
    return re.sub(r"(?<=\() | (?=\))", "", key)


def _unique(warnings: list[str]) -> list[str]:
    """Non-blank warnings, stripped, without repeats (ignoring case, spacing and a final full stop)."""
    seen: set[str] = set()
    unique = []
    for warning in (warning.strip() for warning in warnings):
        if warning and (key := _warning_key(warning)) not in seen:
            seen.add(key)
            unique.append(warning)
    return unique


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _numbered(noun: str, numbers: list[int]) -> str:
    return f"{noun} {numbers[0]}" if len(numbers) == 1 else f"{noun}s {', '.join(map(str, numbers))}"


# Only the constructs of the Phase 0 recipe schema (37/37 schema-valid runs, docs/FINDINGS.md §6), in the order
# they are written.
_SCHEMA_KEYWORDS = ("type", "additionalProperties", "properties", "required", "items")


def draft_json_schema() -> dict[str, Any]:
    """JSON Schema of ``RecipeDraft`` for Ollama's ``format``.

    Self-contained (no ``$ref``/``$defs``), nullable scalars as ``["T", "null"]``, no titles, property order kept.
    Raises ValueError if the model ever needs a construct outside ``_SCHEMA_KEYWORDS``.
    """
    return grammar_safe_json_schema(RecipeDraft)


def grammar_safe_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON Schema of any model for Ollama's ``format``, with the same rules as ``draft_json_schema()``."""
    schema = model.model_json_schema(by_alias=True)
    return _grammar_safe(schema, schema.get("$defs", {}))


def _grammar_safe(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in node:
        node = defs[node["$ref"].removeprefix("#/$defs/")]
    if "anyOf" in node:
        options = [_grammar_safe(option, defs) for option in node["anyOf"]]
        others = [option for option in options if option != {"type": "null"}]
        if len(options) != 2 or len(others) != 1 or set(others[0]) != {"type"}:
            raise ValueError("only scalar types may be nullable in the model-facing schema")
        node = {key: value for key, value in node.items() if key != "anyOf"} | {"type": [others[0]["type"], "null"]}

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("title", "description", "$defs"):  # metadata (pydantic fills it from names and docstrings)
            continue
        if key not in _SCHEMA_KEYWORDS:
            raise ValueError(f"JSON Schema keyword not allowed in the model-facing schema: {key}")
        if key == "properties":
            value = {name: _grammar_safe(sub, defs) for name, sub in value.items()}
        elif key == "items":
            value = _grammar_safe(value, defs)
        out[key] = value
    return {key: out[key] for key in _SCHEMA_KEYWORDS if key in out}


def draft_json_schema_text() -> str:
    """The committed form of the schema: importer/prompts/recipe.schema.v1.json."""
    return json.dumps(draft_json_schema(), indent=2, ensure_ascii=False) + "\n"


def section_titles(ingredients: Sequence[Ingredient]) -> list[str | None]:
    """The Mealie section ``title`` for each ingredient: set on the first ingredient of each section, else None.

    A Mealie section runs until the next title (docs/FINDINGS.md §4), so ungrouped ingredients after a named section
    get the title "Other"; ungrouped ingredients before the first named section stay untitled. Source order is kept.
    """
    titles: list[str | None] = []
    current: str | None = None
    for ingredient in ingredients:
        section = (ingredient.section or "").strip() or (OTHER_SECTION if current is not None else None)
        titles.append(section if section != current else None)
        current = section
    return titles


def youtube_url(video_id: str) -> str:
    """Canonical watch URL; Mealie's orgURL duplicate lookup matches only this form (docs/FINDINGS.md §4)."""
    if not _VIDEO_ID.fullmatch(video_id):
        raise ValueError(f"not a YouTube video id: {video_id!r}")
    return f"https://www.youtube.com/watch?v={video_id}"


def timestamp_link(video_id: str, seconds: int) -> str:
    """Markdown link that opens the video at ``seconds``.

    ``[▶ 03:08](https://www.youtube.com/watch?v=<id>&t=188s)``; from one hour on the label is ``H:MM:SS``.
    """
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        raise ValueError(f"seconds must be a non-negative integer, got {seconds!r}")
    return f"[▶ {_clock(seconds)}]({youtube_url(video_id)}&t={seconds}s)"


def _clock(seconds: int) -> str:
    """``MM:SS``, from one hour on ``H:MM:SS``."""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


if __name__ == "__main__":
    # Regenerate the committed schema: uv run python -m importer.recipe > importer/prompts/recipe.schema.v1.json
    print(draft_json_schema_text(), end="")
