import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from importer.recipe import (
    Ingredient,
    Provenance,
    Recipe,
    RecipeDraft,
    RecipeValidationError,
    Source,
    draft_json_schema,
    draft_json_schema_text,
    section_titles,
    timestamp_link,
    validate_draft,
    youtube_url,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "recipe"
SCHEMA_FILE = ROOT / "importer" / "prompts" / "recipe.schema.v1.json"
VIDEO_ID = "AbCdEfGhI_0"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# --- valid fixtures ---------------------------------------------------------------------------------------------


def test_model_reply_fixture_is_a_valid_draft():
    draft = RecipeDraft.model_validate_json((FIXTURES / "draft.json").read_text(encoding="utf-8"))
    salt = draft.ingredients[4]
    assert (salt.quantity, salt.unit, salt.notes) == (None, None, None)
    assert draft.ingredients[3].quantity == 2  # range 2-3 keeps its lower bound
    assert draft.ingredients[5].optional is True
    assert draft.steps[3].timestamp_seconds is None


def test_recipe_fixture_is_valid_and_round_trips():
    recipe = Recipe.model_validate_json((FIXTURES / "recipe.json").read_text(encoding="utf-8"))
    assert recipe.schema_version == 1
    assert recipe.source.video_id == VIDEO_ID
    assert recipe.provenance.transcript == "whisper"
    dumped = json.loads(recipe.model_dump_json())
    assert dumped == load("recipe.json")  # camelCase keys out, same values
    assert Recipe.model_validate(dumped) == recipe


def test_from_draft_adds_importer_owned_fields():
    draft = RecipeDraft.model_validate(load("draft.json"))
    full = load("recipe.json")
    recipe = Recipe.from_draft(
        draft,
        source=Source.model_validate(full["source"]),
        provenance=Provenance.model_validate(full["provenance"]),
    )
    assert recipe == Recipe.model_validate(full)


# --- invalid fixtures: one defect each, applied to the valid recipe -------------------------------------------


def _set(path, value):
    def mutate(data):
        *parents, last = path
        for key in parents:
            data = data[key]
        data[last] = value

    return mutate


def _delete(path):
    def mutate(data):
        *parents, last = path
        for key in parents:
            data = data[key]
        del data[last]

    return mutate


def _rename(path, new_key):
    def mutate(data):
        *parents, last = path
        for key in parents:
            data = data[key]
        data[new_key] = data.pop(last)

    return mutate


INVALID = {
    "missing key (unknown must be explicit null)": _delete(["description"]),
    "unknown top-level key": _set(["calories"], 500),
    "unknown ingredient key": _set(["ingredients", 0, "brand"], "x"),
    "title null": _set(["title"], None),
    "schemaVersion 2": _set(["schemaVersion"], 2),
    "schemaVersion true": _set(["schemaVersion"], True),
    "schemaVersion 1.0": _set(["schemaVersion"], 1.0),
    "schemaVersion string": _set(["schemaVersion"], "1"),
    "snake_case top-level key": _rename(["cookTimeMinutes"], "cook_time_minutes"),
    "snake_case ingredient key": _rename(["ingredients", 0, "originalText"], "original_text"),
    "snake_case step key": _rename(["steps", 0, "timestampSeconds"], "timestamp_seconds"),
    "snake_case source key": _rename(["source", "videoId"], "video_id"),
    "snake_case schemaVersion": _rename(["schemaVersion"], "schema_version"),
    "quantity as string": _set(["ingredients", 0, "quantity"], "500"),
    "quantity range string": _set(["ingredients", 3, "quantity"], "2-3"),
    "negative quantity": _set(["ingredients", 0, "quantity"], -1),
    "NaN quantity": _set(["ingredients", 0, "quantity"], float("nan")),
    "optional as string": _set(["ingredients", 5, "optional"], "yes"),
    "optional missing": _delete(["ingredients", 5, "optional"]),
    "fractional timestamp": _set(["steps", 0, "timestampSeconds"], 45.5),
    "negative timestamp": _set(["steps", 0, "timestampSeconds"], -3),
    "boolean servings": _set(["servings"], True),
    "negative cook time": _set(["cookTimeMinutes"], -10),
    "tags null": _set(["tags"], None),
    "warning not a string": _set(["warnings"], [42]),
    "source type vimeo": _set(["source", "type"], "vimeo"),
    "video id too short": _set(["source", "videoId"], "abc"),
    "video id with markdown": _set(["source", "videoId"], "abc)def[ghi"),
    "url not canonical (youtu.be)": _set(["source", "url"], f"https://youtu.be/{VIDEO_ID}"),
    "url for another video": _set(["source", "url"], youtube_url("ZZZZZZZZZZZ")),
    "source missing": _delete(["source"]),
    "unknown transcript source": _set(["provenance", "transcript"], "auto-translated"),
}


@pytest.mark.parametrize("mutate", INVALID.values(), ids=INVALID.keys())
def test_invalid_recipe_is_rejected(mutate):
    data = copy.deepcopy(load("recipe.json"))
    mutate(data)
    with pytest.raises(ValidationError):
        Recipe.model_validate(data)


@pytest.mark.parametrize("mutate", INVALID.values(), ids=INVALID.keys())
def test_invalid_recipe_json_is_rejected(mutate):
    data = copy.deepcopy(load("recipe.json"))
    mutate(data)
    with pytest.raises(ValidationError):
        Recipe.model_validate_json(json.dumps(data))


def test_draft_rejects_snake_case_keys():
    data = load("draft.json")
    data["prep_time_minutes"] = data.pop("prepTimeMinutes")
    with pytest.raises(ValidationError, match="prep_time_minutes"):
        RecipeDraft.model_validate_json(json.dumps(data))


def test_draft_rejects_importer_owned_fields():
    data = load("draft.json") | {"schemaVersion": 1}
    with pytest.raises(ValidationError):
        RecipeDraft.model_validate(data)


def test_recipe_requires_importer_owned_fields():
    with pytest.raises(ValidationError) as exc:
        Recipe.model_validate(load("draft.json"))
    assert {error["loc"][0] for error in exc.value.errors()} == {"schemaVersion", "source", "provenance"}


# --- validation (rules that need the synthesis context) --------------------------------------------------------

# draft.json: step times 45, 188, 412 and null; step images 50 and 415; cover 610; salt has a null quantity.
CONTEXT = {"duration_seconds": 700, "marker_seconds": (0, 45, 188, 412), "frame_seconds": (50, 415, 610)}
SPOON_WARNINGS = [
    "Check metric measurement for soy sauce (Braising liquid): no reliable conversion for 3 tbsp.",
    "Check metric measurement for mirin (Braising liquid): no reliable conversion for 2.5 tbsp.",
]


def validate(data, **context):
    full = load("recipe.json")
    return validate_draft(
        RecipeDraft.model_validate(data),
        source=Source.model_validate(full["source"]),
        provenance=Provenance.model_validate(full["provenance"]),
        **(CONTEXT | context),
    )


def test_valid_draft_keeps_fields_and_adds_metric_review_warnings():
    recipe = validate(load("draft.json"))
    expected = load("recipe.json")
    expected["warnings"] += SPOON_WARNINGS
    assert json.loads(recipe.model_dump_json()) == expected
    assert Recipe.model_validate_json(recipe.model_dump_json()) == recipe


def metric_draft(rows, instructions):
    return load("draft.json") | {
        "ingredients": [
            {"name": name, "quantity": quantity, "unit": unit, "originalText": quote,
             "section": "Batter", "optional": True, "notes": notes}
            for name, quantity, unit, quote, notes in rows
        ],
        "steps": [
            {"instruction": instruction, "timestampSeconds": 45, "imageTimestampSeconds": 50}
            for instruction in instructions
        ],
        "warnings": [],
    }


def test_liquid_measurements_use_explicit_capacities_before_named_conventions():
    rows = [
        ("oil", 2, "tbsp", "2 Australian tablespoons oil", None),
        ("water", 1, "cup", "1 metric cup water (235 mL)", None),
        ("broth", 1, "pint", "1 pint broth", None),
        ("vinegar", 100, "g", "100 g vinegar", None),
        ("milk", 1, "imperial pint", "1 imperial pint milk", None),
        ("flour", 2, "tbsp", "2 Australian tablespoons flour", None),
        ("juice", 1, "tbsp", "1 heaped Australian tablespoon juice", None),
    ]
    steps = [
        "Mix 2 Australian tablespoons oil with 2 Australian tablespoons flour. Add 1 imperial pint milk.",
        "Add 1 metric cup water (235 mL) and 1 pint broth. Add a splash of juice.",
        "Stir in 100 g vinegar and 1 heaped Australian tablespoon juice.",
        "Pour 1 US customary cup milk, then add 2 metric cups (200 mL) broth.",
    ]
    data = metric_draft(rows, steps)
    evidence = (*(row[3] for row in rows), steps[3])
    result = validate(data, sent_evidence=evidence)
    assert [(row.quantity, row.unit) for row in result.ingredients] == [
        (40, "mL"), (235, "mL"), (1, "pint"), (100, "g"), (568.26125, "mL"), (2, "tbsp"), (1, "tbsp"),
    ]
    assert result.ingredients[0].notes == "2 Australian tablespoons; about 40 mL"
    assert result.ingredients[1].notes == "1 metric cup"
    assert [step.instruction for step in result.steps] == [
        "Mix about 40 mL (2 Australian tablespoons) oil with 2 Australian tablespoons flour. Add 568.26125 mL milk.",
        "Add 235 mL (1 metric cup) water and 1 pint broth. Add a splash of juice.",
        steps[2],
        "Pour about 237 mL (1 US customary cup) milk, then add 2 metric cups (200 mL) broth.",
    ]
    assert any("no evidenced mL for 100 g" in warning for warning in result.warnings)
    repeated = validate({key: value for key, value in result.model_dump().items() if key in data}, sent_evidence=evidence)
    assert repeated.steps == result.steps
    assert repeated.ingredients == result.ingredients


def test_liquid_conventions_cannot_resolve_disagreement_in_recipe_capacities():
    rows = [("water", 1, "cup", "1 metric cup water", None)]
    data = metric_draft(rows, ["Add 1 metric cup water."])
    result = validate(data, sent_evidence=("Cup: 200 mL\nCup: 240 mL", rows[0][3]))
    assert result.ingredients[0].unit == "cup"
    assert result.steps[0].instruction == data["steps"][0]["instruction"]
    assert len(result.warnings) == 2
    unsupported = validate(data, sent_evidence=("1 cup water",))
    assert unsupported.ingredients[0].unit == "cup"
    assert unsupported.steps[0].instruction == data["steps"][0]["instruction"]


def test_metric_measurements_prefer_creator_evidence_and_round_trip():
    rows = [
        ("oil", 1, "cup", "1 xícara de óleo", "divided"),
        ("sugar", 2, "cups", "2xícaras(220ml)ou 320g", None),
        ("butter", 2, "tbsp", "2 well-filled tablespoons butter (about 90 g)", "unsalted"),
        ("flour", 2.5, "cups", "2 1/2 xícaras de farinha de trigo | 300 g", None),
        ("whole milk", 880, "ml", "880 mL | 4 cups whole milk", "room temperature"),
        ("broth", 0.5, "L", "0.5–1 L broth", None),
        ("chicken", 1, "lb", "1 lb chicken (450 g)", None),
        ("vinegar", 2, "US fl oz", "2 US fl oz vinegar", None),
        ("soy sauce", 1, "tsp", "1 tsp soy sauce", None),
    ]
    data = metric_draft(rows, [
        "Add 1 cup oil and 2 cups sugar; stir in 2 well-filled tablespoons butter.",
        "Add 0.5–1 L broth and roughly 2 US fl oz vinegar.",
        "Add 1–2 tbsp soy sauce. Bake at 350–365 °F for about 35 minutes. Rotate the pan 180 degrees.",
        "Chill at -4°F. Add 4 cups whole milk and 2 1/2 cups flour.",
        "For [reference](https://example.test/1lb), see `2 kg` and https://example.test/2kg.",
    ])
    evidence = ("A medida da xícara é de 240 mL\n1 tsp = 5 mL", *(row[3] for row in rows))
    result = validate(data, sent_evidence=evidence)
    assert [(row.quantity, row.unit) for row in result.ingredients] == [
        (240, "mL"), (320, "g"), (90, "g"), (300, "g"), (880, "mL"), (500, "mL"),
        (450, "g"), (59.147059125, "mL"), (5, "mL"),
    ]
    assert [row.notes for row in result.ingredients[:6]] == [
        "divided; 1 xícara", "2xícaras", "unsalted; 2 well-filled tablespoons; about 90 g",
        "2 1/2 xícaras", "room temperature; 4 cups", "500–1000 mL",
    ]
    assert [(row.name, row.original_text, row.section, row.optional) for row in result.ingredients] == [
        (name, quote, "Batter", True) for name, _, _, quote, _ in rows
    ]
    assert [step.instruction for step in result.steps] == [
        "Add 240 mL (1 cup) oil and 320 g (2 cups) sugar; stir in about 90 g (2 well-filled tablespoons) butter.",
        "Add 500–1000 mL broth and roughly 59.147059125 mL vinegar.",
        "Add 1–2 tbsp soy sauce. Bake at 177–185 °C for about 35 minutes. Rotate the pan 180 degrees.",
        "Chill at -20 °C. Add 880 mL (4 cups) whole milk and 300 g (2 1/2 cups) flour.",
        data["steps"][4]["instruction"],
    ]
    assert [(s.timestamp_seconds, s.image_timestamp_seconds) for s in result.steps] == [(45, 50)] * 5
    assert result.warnings == ['Check metric measurement in step 3: no reliable conversion for "1–2 tbsp".']
    assert validate(result.model_dump(exclude={"source", "provenance", "schema_version"}), sent_evidence=evidence) == result


def test_metric_ambiguity_is_reviewable_without_guessing():
    rows = [
        ("milk", 1, "cup", "1 cup milk", None),
        ("sugar", 1, "cup", "1 cup sugar (190 g)", None),
        ("water", 2, "cups", "2 cups water (240 mL)", None),
        ("chocolate", 4, "oz", "4 oz chocolate", None),
        ("juice", 3, "fl oz", "3 fl oz juice", None),
        ("oil", 1, "tbsp", "1 heaped tablespoon oil", "heaped"),
        ("flour", 1, "cup", "1 cup flour (120 g)", None),
    ]
    data = metric_draft(rows, [
        "Preheat to 180 degrees and bake for 35 minutes.",
        "Stir 1 cup flour and 1 cup milk into the chocolate, then add 3 fl oz juice.",
        "Pour 1 cup milk or 200 g cream into the pan. Let it cool for 15 minutes.",
    ])
    evidence = ("Cup: 200 mL\nCup: 240 mL\n1 tbsp = 15 mL",
                "t=45s | on-screen text: forno preaquecido a 180 graus | quantities shown: 35 min",
                *(row[3] for row in rows[:-1]))
    result = validate(data, sent_evidence=evidence)
    assert [(row.quantity, row.unit) for row in result.ingredients] == [
        (1, "cup"), (190, "g"), (2, "cups"), (4, "oz"), (3, "fl oz"), (1, "tbsp"), (1, "cup"),
    ]
    assert result.steps == RecipeDraft.model_validate(data).steps
    assert len([warning for warning in result.warnings if warning.startswith("Check metric measurement")]) == 10
    assert any("not in the video evidence" in warning for warning in result.warnings)


def test_linked_recipe_frame_can_supply_an_explicit_temperature_scale():
    data = metric_draft([("salt", 1, "pinch", "1 pinch salt", None)], ["Preheat to 356 degrees for 35 minutes."])
    frame = "t={}s | on-screen text: Preheat the oven to 356 °F"
    result = validate(data, sent_evidence=(frame.format(45), "1 pinch salt"))
    assert result.steps[0].instruction == "Preheat to 180 °C for 35 minutes."
    assert not result.warnings
    assert validate(data, sent_evidence=(frame.format(50),)).steps[0] == result.steps[0]
    assert validate(data, sent_evidence=(frame.format(46),)).steps[0].instruction == data["steps"][0]["instruction"]
    inferred = "t=45s | Oven set to 356 °F | on-screen text: Preheat the oven to 356 degrees"
    assert validate(data, sent_evidence=(inferred,)).steps[0].instruction == data["steps"][0]["instruction"]


def test_metric_measurements_use_the_recipe_capacity_and_keep_preparation_specific_weights():
    rows = [
        ("oil", 0.33, "cup", "about 1/3 cup oil", None),
        ("flour", 1, "cup", "1 cup flour (125 g)", None),
        ("butter", 1, "tbsp", "1 tbsp butter (14 g)", "melted"),
        ("sugar", 1, "cup", "1 cup sugar", None),
        ("chicken", 0.5, "kg", "up to 0.5 kg chicken", None),
    ]
    data = metric_draft(rows, [
        "Add about 1/3 cup oil, 1 cup flour, sifted, and 1 tbsp butter.",
        "Bake at 325 F–365 F for 30 minutes. Stir in 1.500 lb more flour.",
    ])
    evidence = ("I use a 200 mL cup", *(row[3] for row in rows))
    result = validate(data, sent_evidence=evidence)
    oil, flour, butter, sugar, chicken = result.ingredients
    assert (oil.quantity, oil.unit, oil.notes) == (pytest.approx(200 / 3), "mL", "1/3 cup; about 66.6666666667 mL")
    assert (flour.quantity, flour.unit) == (125, "g")
    assert (butter.quantity, butter.unit) == (14, "g")
    assert (sugar.quantity, sugar.unit) == (1, "cup")
    assert (chicken.quantity, chicken.unit, chicken.notes) == (500, "g", "up to 500 g")
    assert result.steps[0].instruction == "Add about 66.6666666667 mL (1/3 cup) oil, 1 cup flour, sifted, and 1 tbsp butter."
    assert result.steps[1].instruction == "Bake at 163–185 °C for 30 minutes. Stir in 1.500 lb more flour."
    assert 'Check metric measurement in step 2: no reliable conversion for "1.500 lb".' in result.warnings


def test_metric_spoon_and_cup_totals_are_distinguished_from_capacities():
    rows = [
        ("oil", 2, "tbsp", "2 tablespoons (30 mL) oil", None),
        ("water", 2, "cups", "2 cups (480 mL total) water", None),
        ("milk", 2, "cups", "2 cups (200 mL each) milk", None),
        ("vinegar", 2, "tsp", "2 teaspoons (5 mL per teaspoon) vinegar", None),
        ("broth", 2, "cups", "2 cups (200 mL) broth", None),
        ("juice", 1, "tbsp", "up to 1–2 tablespoons (15–30 mL) juice", None),
    ]
    evidence = tuple(row[3] for row in rows)
    data = metric_draft(rows, [
        "Add 1 cup (120 g) flour and 2 tablespoons (30 mL) oil.",
        "Add 2 cups (480 mL total) water and 2 cups (200 mL each) milk.",
        "Add 2 teaspoons (5 mL per teaspoon) vinegar and 2 cups (200 mL) broth.",
        "Add up to 1–2 tablespoons (15–30 mL) juice.",
    ])
    result = validate(data, sent_evidence=evidence)
    assert [(row.quantity, row.unit, row.notes) for row in result.ingredients] == [
        (30, "mL", "2 tablespoons"),
        (480, "mL", "2 cups"),
        (400, "mL", "2 cups"),
        (10, "mL", "2 teaspoons"),
        (2, "cups", None),
        (15, "mL", "1–2 tablespoons; up to 15–30 mL"),
    ]
    assert [step.instruction for step in result.steps] == [
        "Add 120 g (1 cup) flour and 30 mL (2 tablespoons) oil.",
        "Add 480 mL (2 cups) water and 400 mL (2 cups) (200 mL each) milk.",
        "Add 10 mL (2 teaspoons) (5 mL per teaspoon) vinegar and 2 cups (200 mL) broth.",
        "Add up to 15–30 mL (1–2 tablespoons) juice.",
    ]
    assert [warning for warning in result.warnings if warning.startswith("Check metric measurement")] == [
        "Check metric measurement for broth (Batter): no reliable conversion for 2 cups.",
        'Check metric measurement in step 3: no reliable conversion for "2 cups".',
    ]
    assert validate(result.model_dump(exclude={"source", "provenance", "schema_version"}), sent_evidence=evidence) == result


def test_metric_fixed_equivalents_review_conflicts_and_allow_rounded_pairs():
    rows = [
        ("butter", 1, "lb", "1 lb of butter (250 g)", None),
        ("broth", 250, "mL", "250 mL broth (1 L)", None),
        ("chicken", 1, "lb", "1 lb chicken (450 g)", None),
        ("vinegar", 0.5, "L", "0.5–1 L vinegar (500–600 mL)", None),
        ("chocolate", 1, "oz by weight", "1 oz by weight (30 g) chocolate", None),
    ]
    evidence = tuple(row[3] for row in rows)
    instructions = [
        "Add 1 lb of butter (250 g) and 250 mL broth (1 L). Then add 1 lb chicken (450 g).",
        "Add 0.5–1 L vinegar (500–600 mL). Preheat to 350 °F / 100 °C.",
        "Bake at 350 °F / 180 °C for 20 minutes. Then bake at about 350 °F for 5 minutes.",
        "Chill between 34–34.5 °F for 10 minutes. Heat to 180.5 degrees Celsius. Add 1 oz by weight (30 g) chocolate.",
    ]
    result = validate(metric_draft(rows, instructions), sent_evidence=evidence)
    assert [(row.quantity, row.unit, row.original_text) for row in result.ingredients] == [
        (1, "lb", evidence[0]), (250, "mL", evidence[1]), (450, "g", evidence[2]), (0.5, "L", evidence[3]),
        (30, "g", evidence[4]),
    ]
    assert [step.instruction for step in result.steps] == [
        "Add 1 lb of butter (250 g) and 250 mL broth (1 L). Then add 450 g (1 lb) chicken.",
        instructions[1],
        "Bake at 180 °C (350 °F) for 20 minutes. Then bake at about 177 °C for 5 minutes.",
        "Chill between 1.1–1.4 °C for 10 minutes. Heat to 180.5 °C. Add 30 g (1 oz by weight) chocolate.",
    ]
    assert result.warnings == [
        "Check metric measurement for butter: conflicting equivalents in its source wording.",
        "Check metric measurement for broth: conflicting equivalents in its source wording.",
        "Check metric measurement for vinegar: conflicting equivalents in its source wording.",
        'Check metric measurement in step 1: conflicting equivalents in "1 lb of butter (250 g)".',
        'Check metric measurement in step 1: conflicting equivalents in "250 mL broth (1 L)".',
        'Check metric measurement in step 2: conflicting equivalents in "0.5–1 L vinegar (500–600 mL)".',
        'Check metric measurement in step 2: conflicting equivalents in "350 °F / 100 °C".',
    ]
    assert validate(result.model_dump(exclude={"source", "provenance", "schema_version"}), sent_evidence=evidence) == result


def test_step_time_is_not_snapped_to_a_nearby_transcript_marker():
    recipe = validate(load("draft.json"), marker_seconds=(45, 412, 189))
    assert [step.timestamp_seconds for step in recipe.steps] == [45, None, 412, None]
    assert ("Removed the video link from step 2: "
            "its time matched neither a sent transcript marker nor the step's sent recipe frame.") in recipe.warnings


def test_times_beyond_the_video_are_removed_even_if_sent():
    recipe = validate(load("draft.json"), duration_seconds=400.5)
    assert [step.timestamp_seconds for step in recipe.steps] == [45, 188, None, None]
    assert [step.image_timestamp_seconds for step in recipe.steps] == [50, None, None, None]
    assert recipe.cover_image_timestamp_seconds is None
    assert ("Removed the video link from step 3: "
            "its time matched neither a sent transcript marker nor the step's sent recipe frame.") in recipe.warnings
    assert "Removed the image from step 3: it was not a recipe frame of the video." in recipe.warnings


def test_step_images_must_be_sent_recipe_frames():
    recipe = validate(load("draft.json"), frame_seconds=(50, 610, 416), non_recipe_frame_seconds=(50,))
    assert [step.image_timestamp_seconds for step in recipe.steps] == [None, None, None, None]
    assert "Removed the image from steps 1, 3: it was not a recipe frame of the video." in recipe.warnings


@pytest.mark.parametrize("context", [
    {"frame_seconds": (50, 415)},
    {"non_recipe_frame_seconds": (610,)},
    {"frame_seconds": ()},
])
def test_cover_must_be_a_sent_recipe_frame(context):
    recipe = validate(load("draft.json"), **context)
    assert recipe.cover_image_timestamp_seconds is None
    assert any(warning.startswith("Removed the cover frame") for warning in recipe.warnings)


def test_non_recipe_frames_are_reported():
    recipe = validate(load("draft.json"), frame_seconds=(50, 150, 415, 610, 3725), non_recipe_frame_seconds=(3725, 150),
                      duration_seconds=4000)
    assert recipe.warnings[-3:] == [
        "Frames at 02:30, 1:02:05 were ignored because they do not show this recipe.", *SPOON_WARNINGS,
    ]


def test_ignored_black_opening_frame_gets_a_neutral_warning():
    data = load("draft.json") | {"warnings": ["An advert at t=0s was ignored."]}
    recipe = validate(data, frame_seconds=(0, 50, 415, 610), non_recipe_frame_seconds=(0,))
    assert recipe.warnings == [
        "Quantity not stated for salt",
        "Frames at 00:00 were ignored because they do not show this recipe.",
        *SPOON_WARNINGS,
    ]


@pytest.mark.parametrize(("change", "problems"), [
    ({"ingredients": []}, "no ingredients"),
    ({"steps": []}, "no steps"),
    ({"title": "  "}, "no title"),
    ({"title": "", "ingredients": [], "steps": []}, "no title, no ingredients, no steps"),
])
def test_unusable_draft_is_rejected(change, problems):
    with pytest.raises(RecipeValidationError, match=f"unusable \\({problems}\\).*manual review"):
        validate(load("draft.json") | change)


def test_blank_ingredients_and_steps_are_dropped():
    data = load("draft.json")
    blank_ingredient = data["ingredients"][0] | {"name": " "}
    data["ingredients"] = [blank_ingredient, *data["ingredients"], blank_ingredient]
    data["steps"].insert(1, {"instruction": "", "timestampSeconds": 45, "imageTimestampSeconds": None})
    recipe = validate(data)
    assert len(recipe.ingredients) == 6 and len(recipe.steps) == 4
    assert recipe.warnings[-4:] == ["Dropped 2 ingredients without a name.", "Dropped 1 empty step.", *SPOON_WARNINGS]
    with pytest.raises(RecipeValidationError, match="no ingredients"):
        validate(data | {"ingredients": [blank_ingredient]})


@pytest.mark.parametrize(("quantity", "unit", "notes", "expected"), [
    (None, "15cm", None, (15, "cm", None)),
    (None, "大さじ2", None, (2, "tbsp", None)),
    (None, "小さじ1/2", None, (0.5, "tsp", None)),
    (None, "大さじ1と1/2", None, (1.5, "tbsp", None)),
    (None, "１５ｃｍ", None, (15, "cm", None)),  # full-width
    (None, "½ cup", None, (0.5, "cup", None)),
    (None, "1 1/2 cups", None, (1.5, "cups", None)),
    (None, "3", None, (3, None, None)),
    (2, "2tbsp", None, (2, "tbsp", None)),
    (3, "大さじ", None, (3, "tbsp", None)),
    (2, "15cm", "kombu pieces", (2, None, "15cm, kombu pieces")),  # contradicts the quantity: kept in notes
    (2, "g", None, (2, "g", None)),
    (None, "1.5 kg", None, (1500, "g", None)),
    (None, "0.500 kg", None, (500, "g", None)),
    (None, "1.500 g", None, (None, "1.500 g", None)),
    (None, "1,500 g", None, (None, "1,500 g", None)),
    (None, "1,5 kg", None, (None, "1,5 kg", None)),
    (1500, "1.500 g", "sliced", (1500, "1.500 g", "sliced")),
    (None, "大さじ１．５００", None, (None, "大さじ１．５００", None)),
    (None, "tbsp.1.500", None, (None, "tbsp.1.500", None)),
    (None, "1.500–2 g", None, (None, "1.500–2 g", None)),
    (None, "1–2.500 g", None, (None, "1–2.500 g", None)),
    # mixed numbers with a vulgar fraction: NFKC alone would read "1½" as "11/2"
    (None, "1½ cups", None, (1.5, "cups", None)),
    (None, "大さじ1½", None, (1.5, "tbsp", None)),
    (1.5, "1½ cups", None, (1.5, "cups", None)),
    (None, "2¾ cups", None, (2.75, "cups", None)),
    (None, "１½ cups", None, (1.5, "cups", None)),  # full-width digit
    # glued ranges: lower bound in quantity, the range as stated in notes
    (None, "2〜3片", None, (2, "片", "2〜3片")),
    (None, "2-3", "crushed", (2, None, "2-3, crushed")),
    (None, "大さじ1～2", None, (1, "tbsp", "大さじ1～2")),
    (2, "2 – 3 cloves", None, (2, "cloves", "2 – 3 cloves")),
    (3, "2〜3片", None, (3, None, "2〜3片")),  # contradicts the lower bound: kept in notes
    (None, "3-2 cloves", None, (None, "3-2 cloves", None)),  # not a range: left as stated
    # sizes are not amounts
    (None, "1-inch piece", None, (None, "1-inch piece", None)),
    (1, "5-cm piece", None, (1, "5-cm piece", None)),
    (1, "1/0 cup", None, (1, "1/0 cup", None)),  # not a finite number: left as stated
])
def test_glued_quantity_and_unit_are_resplit(quantity, unit, notes, expected):
    data = load("draft.json")
    data["ingredients"][0] |= {"quantity": quantity, "unit": unit, "notes": notes}
    recipe = validate(data)
    first = recipe.ingredients[0]
    assert (first.quantity, first.unit, first.notes) == expected
    assert ("Quantity not stated for pork belly" in recipe.warnings) == (expected[0] is None)


@pytest.mark.parametrize("unit", ["小さじ2｜小さじ4", "1 tsp|2 tsp", "190 g | 1 1/2 cups"])
def test_two_glued_amounts_are_never_read_as_one(unit):
    # Two amounts separated by "｜" or "|" (two uses, or two units of the same quantity; recipe-2ns.11, 2ns.13) are
    # not a range: the text is left as stated, never cut to one amount.
    data = load("draft.json")
    data["ingredients"][0] |= {"quantity": None, "unit": unit, "notes": None}
    first = validate(data).ingredients[0]
    assert (first.quantity, first.unit, first.notes) == (None, unit, None)


HUGE = "9" * 400  # float(HUGE) is inf


@pytest.mark.parametrize("unit", [HUGE + "g", f"1/{HUGE} cup", f"大さじ1〜{HUGE}"],
                         ids=["huge amount", "huge denominator", "huge upper bound"])
def test_amount_that_is_not_a_finite_number_is_left_as_stated(unit):
    data = load("draft.json")
    data["ingredients"][0] |= {"quantity": None, "unit": unit}
    recipe = validate(data)
    assert (recipe.ingredients[0].quantity, recipe.ingredients[0].unit) == (None, unit)
    assert "Quantity not stated for pork belly" in recipe.warnings


# Synthesis's sent title, description and transcript with draft.json's source wording; spring onion has none.
SENT_EVIDENCE = ("Kakuni", "醤油 大さじ3\nみりん 大さじ2と1/2\nにんにく 2〜3片\n塩 少々", "豚バラ肉 500gを切ります。")
SPRING_ONION = "Check the quantity of spring onion: no source wording was given for it."


def evidence_warnings(recipe):
    return [warning for warning in recipe.warnings if warning.startswith("Check the quantity of")]


def test_quantities_are_checked_against_their_source_wording_only_with_the_sent_evidence():
    checked = validate(load("draft.json"), sent_evidence=SENT_EVIDENCE)
    assert evidence_warnings(checked) == [SPRING_ONION]
    unchecked = validate(load("draft.json"))
    assert evidence_warnings(unchecked) == []
    assert checked.ingredients == unchecked.ingredients  # warnings only: no value changes


def first_ingredient(name, quantity, unit, original_text):
    data = load("draft.json")
    data["ingredients"][0] |= {"name": name, "quantity": quantity, "unit": unit, "notes": None,
                               "originalText": original_text}
    return data


@pytest.mark.parametrize(("evidence", "quote"), [
    ("-250 g pasta\n-1 tbsp oil", "250 g pasta"),
    ("Side dishes\n  -250 g pasta", "-250 g pasta"),
    ("- 250 g pasta", "- 250 g pasta"),
    ("–250 g pasta", "–250 g pasta"),
    ("•250 g pasta", "•250 g pasta"),
    ("Pasta quantities •-250 g pasta", "250 g pasta"),
    ("Ingredients: -250 g pasta", "-250 g pasta"),
    ("Ingredients: 1 tbsp oil -250 g pasta", "250 g pasta"),
])
def test_ingredient_list_markers_support_positive_quantities(evidence, quote):
    data = first_ingredient("pasta", 250, "g", quote)
    checked = validate(data, sent_evidence=(*SENT_EVIDENCE, evidence))
    assert evidence_warnings(checked) == [SPRING_ONION]
    assert checked.ingredients == validate(data).ingredients


@pytest.mark.parametrize("amount", ["1 1/4", "1¼", "1.25"])
def test_recovers_missing_ingredient_from_shared_source_line(amount):
    water = f"{amount} cups water"
    quote = (
        "400g/ 14 oz broccoli florets, broken/cut into small bite size pieces (2 medium heads, ~5 cups) "
        f"COOKED (steam/boil), {water}"
    )
    data = first_ingredient("broccoli florets", 400, "g", quote)
    data["ingredients"][0]["section"] = "Stir Fry"
    data["steps"][0]["instruction"] = "Add broccoli, water and Sauce. Stir, simmer 2 min."
    recipe = validate(data, sent_evidence=(f"STIR FRY:\n{quote}\n",))
    baseline = validate(data)
    assert recipe.ingredients[:2] == [
        baseline.ingredients[0],
        Ingredient(name="water", quantity=1.25, unit="cup", notes=None, section="Stir Fry",
                   optional=False, originalText=water),
    ]
    assert recipe.ingredients[2:] == baseline.ingredients[1:]
    assert recipe.steps == baseline.steps
    assert not any(warning.startswith("Check the quantity of water") for warning in recipe.warnings)


@pytest.mark.parametrize(("quote", "step", "evidence"), [
    ("200 g butter (7 oz)", "Add butter.", None),
    ("200 g butter, 7 oz butter", "Add butter.", None),
    ("200 g butter or oil", "Add oil.", None),
    ("200 g butter or 2 tbsp oil", "Add oil.", None),
    ("200 g butter or, 2 tbsp oil", "Add oil.", None),
    ("200 g butter, 2 tbsp oil or stock", "Add oil.", None),
    ("200 g butter, 2 tbsp oil", "Add butter or oil.", None),
    ("200 g butter, 2 tbsp oil", "Reserve the oil.", None),
    ("200 g butter, 2 tbsp oil", "Do not add oil.", None),
    ("200 g butter, 2 tbsp oil", "Add oil.", "200 g butter, 2 tbsp oil or stock"),
    ("200 g butter, 2 tbsp oil", "Add oil.", "200 g butter\n2 tbsp oil"),
    ("200 g butter, 1,500 g oil", "Add oil.", None),
    ("200 g butter, 1.500 g oil", "Add oil.", None),
    ("200 g butter, 1/0 cup oil", "Add oil.", None),
    ("200 g butter (or 7 oz), 2 tbsp oil (optional)", "Add oil.", None),
])
def test_shared_source_recovery_leaves_conversions_alternatives_and_uncertain_items_alone(quote, step, evidence):
    data = first_ingredient("butter", 200, "g", quote)
    data["ingredients"] = data["ingredients"][:1]
    data["steps"][0]["instruction"] = step
    assert validate(data, sent_evidence=(evidence or quote,)).ingredients == validate(data).ingredients


@pytest.mark.parametrize("existing_name", ["water", "cold water", "water for the stir fry", "eau"])
def test_shared_source_recovery_does_not_duplicate_a_row(existing_name):
    quote = "400 g broccoli florets, 1¼ cups water"
    data = first_ingredient("broccoli florets", 400, "g", quote)
    data["ingredients"][-1] |= {
        "name": existing_name, "originalText": "1¼ cups water" if existing_name == "eau" else None,
    }
    data["steps"][0]["instruction"] = "Add broccoli, water and sauce."
    assert validate(data, sent_evidence=(quote,)).ingredients == validate(data).ingredients


def test_attached_bullet_before_ingredient_count():
    data = first_ingredient("chicken breasts", 2, None, "2 chicken breasts")
    checked = validate(data, sent_evidence=(*SENT_EVIDENCE, "-2 chicken breasts"))
    assert evidence_warnings(checked) == [SPRING_ONION]


@pytest.mark.parametrize(("evidence", "quote"), [
    ("-18 °C", "18 °C"),
    ("Chill at -18 °C.", "18 °C"),
    ("-5 + 2 = -3", "5 + 2"),
    ("-5 g + 2 g", "5 g + 2 g"),
    ("The calculation starts at -5 and adds 2.", "5 and adds 2"),
    ("The net weight changed by -5 g of pasta.", "5 g of pasta"),
    ("250 g of pasta was reduced by -5 g.", "5 g"),
])
def test_signed_numbers_do_not_support_positive_quantities(evidence, quote):
    data = first_ingredient("pasta", float(quote.split()[0]), None, quote)
    checked = validate(data, sent_evidence=(*SENT_EVIDENCE, evidence))
    assert evidence_warnings(checked) == [
        f'Check the quantity of pasta: its source wording "{quote}" is not in the video evidence.', SPRING_ONION,
    ]


def test_quoted_negative_weight_in_prose_still_fails_the_quantity_check():
    quote = "-5 g of pasta"
    checked = validate(
        first_ingredient("pasta", 5, "g", quote),
        sent_evidence=(*SENT_EVIDENCE, f"The net weight changed by {quote}."),
    )
    assert evidence_warnings(checked) == [
        'Check the quantity of pasta: 5 is not in its source wording "-5 g of pasta".', SPRING_ONION,
    ]


@pytest.mark.parametrize("evidence", ["-2-3 cloves garlic", "-2 - 3 cloves garlic", "-2 -3 cloves garlic"])
def test_list_marker_preserves_range_and_unit_checks(evidence):
    quote = "2-3 cloves garlic"
    checked = validate(first_ingredient("garlic", 2, "clove", quote), sent_evidence=(*SENT_EVIDENCE, evidence))
    assert evidence_warnings(checked) == [SPRING_ONION]
    checked = validate(first_ingredient("garlic", 3, "cup", quote), sent_evidence=(*SENT_EVIDENCE, evidence))
    assert evidence_warnings(checked) == [
        'Check the quantity of garlic: 3 and "cup" are not in its source wording "2-3 cloves garlic".', SPRING_ONION,
    ]


@pytest.mark.parametrize(("original_text", "quantity", "unit"), [
    # English number words
    ("one pound of chicken thighs", 1, "lb"),
    ("half a tablespoon of soy sauce", 0.5, "tbsp"),
    ("one and a half cups of water", 1.5, "cup"),
    ("two cups and a half of flour", 2.5, "cups"),
    ("a quarter of an onion", 0.25, None),
    ("an onion", 1, None),
    ("twenty five grams of butter", 25, "g"),
    ("three quarters cup of milk", 0.75, "cup"),
    ("a pinch of salt", 1, "pinch"),
    ("1 and 1/2 tablespoons of oil", 1.5, "Tbsp."),
    # Japanese
    ("砂糖 小さじ1と1/2", 1.5, "tsp"),
    ("ごま油 大さじ1½", 1.5, "tbsp"),
    ("醤油 小さじ2分の1", 0.5, "tsp"),
    ("卵 十二個", 12, None),
    ("卵 ひとつ", 1, None),
    ("塩 ひとつまみ", 1, "pinch"),
    ("米 2合", 2, "合"),  # a unit without an English equivalent, as written
    # Portuguese
    ("uma xícara e meia de leite", 1.5, "cup"),
    ("duas colheres de sopa de azeite", 2, "tbsp"),
    ("meia xícara de açúcar", 0.5, "cup"),
    ("metade da pera", 0.5, None),
    ("4 folhas de hortelã", 4, "leaf"),
    ("4 folhas de hortelã", 4, "leaves"),
    ("3 dentes de alho", 3, "clove"),
    ("1,5 kg de frango", 1.5, "kg"),
    # ranges by their lower bound, unsure numbers by each reading, thirds rounded
    ("にんにく 2〜3片", 2, "clove"),
    ("2 - 3 cloves garlic", 2, "clove"),
    ("1.500 g de farinha", 1500, "g"),
    ("1.500 g de farinha", 1.5, "g"),
    ("1/3 cup of sugar", 0.33, "cup"),
])
def test_quantity_stated_in_its_source_wording_passes(original_text, quantity, unit):
    data = first_ingredient("pork belly", quantity, unit, original_text)
    recipe = validate(data, sent_evidence=(*SENT_EVIDENCE, f"Add {original_text}."))
    assert evidence_warnings(recipe) == [SPRING_ONION]


@pytest.mark.parametrize(("name", "quantity", "unit", "original_text", "warning"), [
    ("cinnamon", 2.1, "tsp", "シナモン 小さじ2強",  # a little over 2 tsp
     'Check the quantity of cinnamon: 2.1 is not in its source wording "シナモン 小さじ2強".'),
    ("maple syrup", 0.5, "tbsp", "1/2 of maple syrup",  # missing unit
     'Check the quantity of maple syrup: "tbsp" is not in its source wording "1/2 of maple syrup".'),
    ("garlic", 3, "cup", "2-3 cloves garlic",  # a range's quantity is its lower bound
     'Check the quantity of garlic: 3 and "cup" are not in its source wording "2-3 cloves garlic".'),
    ("rice", 2, "cups", "米 2合",
     'Check the quantity of rice: "cups" is not in its source wording "米 2合".'),
    ("flour", 15, "g", "1,500 g flour",
     'Check the quantity of flour: 15 is not in its source wording "1,500 g flour".'),
    ("pear", 1, None, "metade da pera",
     'Check the quantity of pear: 1 is not in its source wording "metade da pera".'),
    ("mint", 5, "tsp", "4 folhas de hortelã",
     'Check the quantity of mint: 5 and "tsp" are not in its source wording "4 folhas de hortelã".'),
])
def test_quantity_or_unit_missing_from_its_source_wording_is_warned(name, quantity, unit, original_text, warning):
    data = first_ingredient(name, quantity, unit, original_text)
    recipe = validate(data, sent_evidence=(*SENT_EVIDENCE, original_text))
    assert evidence_warnings(recipe) == [warning, SPRING_ONION]
    assert (recipe.ingredients[0].quantity, recipe.ingredients[0].unit) == (quantity, unit)


@pytest.mark.parametrize(("original_text", "warning"), [
    (None, "Check the quantity of pork belly: no source wording was given for it."),
    ("  ", "Check the quantity of pork belly: no source wording was given for it."),
    ("豚バラ肉 600g", 'Check the quantity of pork belly: its source wording "豚バラ肉 600g" is not in the video evidence.'),
    ("500g", 'Check the quantity of pork belly: its source wording "500g" is not in the video evidence.'),  # "1500g"
])
def test_quantity_without_source_wording_in_the_evidence_is_warned(original_text, warning):
    data = first_ingredient("pork belly", 500, "g", original_text)
    recipe = validate(data, sent_evidence=(*SENT_EVIDENCE[:2], "豚バラ肉 1500gを切ります。"))
    assert evidence_warnings(recipe) == [warning, SPRING_ONION]


@pytest.mark.parametrize(("original_text", "notes", "missing"), [
    ("Pimenta branca qb", "to taste", False),
    ("sal a gosto", "  To Taste. ", False),
    ("oil as needed", "as needed", False),
    ("1 pitada de sal", "1 pinch", False),
    ("uma pitada de sal", "a pinch", False),
    ("chocolate granulado", None, True),
    ("chocolate granulado", "for garnish", True),
])
def test_missing_quantity_warning_distinguishes_stated_amount_notes(original_text, notes, missing):
    data = load("draft.json")
    data["ingredients"][4] |= {"originalText": original_text, "notes": notes}
    recipe = validate(data)
    assert recipe.ingredients[4].model_dump() == data["ingredients"][4]
    assert recipe.warnings == (["Quantity not stated for salt"] if missing else []) + SPOON_WARNINGS


def test_pinch_can_be_a_structured_measure():
    data = load("draft.json")
    data["ingredients"][4] |= {"quantity": 1, "unit": "pinch", "notes": None, "originalText": "1 pitada de sal"}
    recipe = validate(data | {"warnings": []})
    assert recipe.ingredients[4].model_dump() == data["ingredients"][4]
    assert recipe.warnings == SPOON_WARNINGS


def test_quantity_not_stated_warnings_come_from_code():
    data = load("draft.json")
    data["ingredients"][0]["quantity"] = None  # pork belly: the model wrote no warning
    data["ingredients"][4]["notes"] = "to taste"
    data["warnings"] = [
        "quantity not stated for Salt.",  # salt is to taste: this warning is dropped
        "Quantity not stated for Soy  Sauce",  # soy sauce has a quantity: a sign of an invented one, kept
        "Quantity not stated for kombu",  # no such ingredient: kept as written
        "Sponsor segment ignored.",
        "sponsor segment ignored",
        "  ",
    ]
    recipe = validate(data)
    assert recipe.ingredients[1].quantity == 3
    assert recipe.warnings == [
        "Check the quantity of soy sauce: the model reported it as not stated.",
        "Quantity not stated for kombu",
        "Sponsor segment ignored.",
        "Quantity not stated for pork belly",
        *SPOON_WARNINGS,
    ]


def test_section_qualified_quantity_warnings_are_reconciled_with_the_matching_row():
    rows = [
        ("lemon juice", "Dressing", None, "to taste"),
        ("lemon juice", "Filling", 2, None),
        ("sugar", "Filling", None, None),
        ("sugar", "Topping", None, None),
        ("cream", "Dressing", None, "as needed"),
    ]
    data = load("draft.json") | {"ingredients": [
        {"name": name, "section": section, "quantity": quantity, "notes": notes, "unit": None,
         "originalText": None, "optional": False}
        for name, section, quantity, notes in rows
    ], "warnings": [
        "Quantity not stated for lemon juice (dressing)",
        "quantity not stated for Lemon  Juice ( FILLING ).",
        "Quantity not stated for lemon juice (topping)",
        "Quantity not stated for sugar (filling)",
        "Quantity not stated for sugar (topping)",
        "Quantity not stated for cream (dressing)",
        "Quantity not stated for cream (topping)",
    ]}

    assert validate(data).warnings == [
        "Check the quantity of lemon juice (Filling): the model reported it as not stated.",
        "Quantity not stated for sugar",
        "Check liquid volume for lemon juice: no evidenced mL for 2.",
    ]


NON_RECIPE_NOTICE = "Frames at 02:30, 1:02:05 were ignored because they do not show this recipe."


@pytest.mark.parametrize(("warning", "kept"), [
    ("Frames at t=150s and t=3725s were classified as non-recipe content and left out.", False),  # prompt rule 13
    ("Advert at 150s ignored", False),
    ("Advert shown at 2:30 ignored.", False),
    ("Promotion at 1:02:05 ignored.", False),
    ("Sponsor segment at t=1150s ignored.", True),  # another time
    ("Simmer for 150 seconds (derived from the video).", True),
    ("Rest 12:30 minutes.", True),
])
def test_model_warnings_about_non_recipe_frames_are_left_to_the_code_warning(warning, kept):
    data = load("draft.json")
    data["warnings"] = [warning]
    recipe = validate(data, frame_seconds=(50, 150, 415, 610, 3725), non_recipe_frame_seconds=(150, 3725),
                      duration_seconds=4000)
    assert recipe.warnings == ([warning] if kept else []) + [
        "Quantity not stated for salt", NON_RECIPE_NOTICE, *SPOON_WARNINGS,
    ]


def test_repairs_are_revalidated():
    recipe = Recipe.model_validate(load("recipe.json"))
    ingredient = recipe.ingredients[0].model_copy(update={"quantity": float("inf")})  # model_copy does not validate
    with pytest.raises(ValidationError, match="finite"):
        Recipe.from_draft(recipe.model_copy(update={"ingredients": [ingredient]}), source=recipe.source,
                          provenance=recipe.provenance)


def test_duration_must_be_positive():
    for duration in (0, -1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="duration_seconds"):
            validate(load("draft.json"), duration_seconds=duration)


def test_synthetic_draft_keeps_valid_fields_and_adds_missing_warnings():
    markers = (0, 7, 42, 48, 57, 73, 91, 107, 126, 146, 166, 188, 208, 229, 253, 276, 291, 310, 330)
    recipe = validate(
        load("v1-draft.json"),
        duration_seconds=333,
        marker_seconds=markers,
        frame_seconds=tuple(range(0, 331, 10)),
        non_recipe_frame_seconds=(140, 240),
    )
    draft = RecipeDraft.model_validate(load("v1-draft.json"))
    draft.ingredients[4] = draft.ingredients[4].model_copy(update={"quantity": 226.796185, "unit": "g"})
    assert recipe.ingredients == draft.ingredients
    assert recipe.steps == draft.steps
    assert recipe.cover_image_timestamp_seconds == 300
    assert recipe.warnings == [
        "Quantity not stated for chili flakes",
        "Quantity not stated for flaky salt",
        "Frames at 02:20, 04:00 were ignored because they do not show this recipe.",
        "Check metric measurement for cannellini beans (Bean spread): no reliable conversion for 1 cups.",
        "Check metric measurement for lemon juice (Bean spread): no reliable conversion for 1 tbsp.",
        "Check metric measurement for plain yogurt (Bean spread): no reliable conversion for 2 tbsp.",
        "Check metric measurement for dijon mustard (Pear topping): no reliable conversion for 0.5 tsp.",
        "Check metric measurement for cheddar (Pear topping): no reliable conversion for 1 cups.",
        "Check metric measurement for maple syrup (Pear topping): no reliable conversion for 1 tsp.",
        "Check metric measurement for walnuts (Pear topping): no reliable conversion for 2 tbsp.",
        "Check metric measurement for dried thyme (Pear topping): no reliable conversion for 0.25 tsp.",
        "Check metric measurement for dill (Salad): no reliable conversion for 2 tbsp.",
        "Check metric measurement for sunflower oil (Cooking): no reliable conversion for 1 tbsp.",
        "Check metric measurement for lemon juice (Dressing): no reliable conversion for 2 tbsp.",
    ]
    assert section_titles(recipe.ingredients) == [
        "Toast", "Bean spread", None, None, "Pear topping", None, None, None, None, None, None, None,
        "Salad", None, None, None, "Cooking", "Dressing", "Finishing",
    ]


def test_synthetic_draft_with_an_image_from_a_non_recipe_frame():
    data = load("v1-draft.json")
    data["steps"][3]["imageTimestampSeconds"] = 140
    recipe = validate(data, duration_seconds=333, marker_seconds=(42, 57, 73, 91, 107, 126, 146, 166, 188, 208, 229,
                      253, 276), frame_seconds=tuple(range(0, 331, 10)), non_recipe_frame_seconds=(140, 240))
    assert recipe.steps[3].image_timestamp_seconds is None
    assert "Removed the image from step 4: it was not a recipe frame of the video." in recipe.warnings


def test_per_use_amounts_stay_separate_rows():
    """Validation keeps paired per-use amounts in separate rows with their own quantities and sections (recipe-2ns.11)."""
    rows = [
        ("Honey", 2.0, "tsp", "Filling", "はちみつ 小さじ2"),
        ("Yogurt", 3.0, "tsp", "Filling", "ヨーグルト 小さじ3"),
        ("Lemon juice", 2.0, "tsp", "Filling", "レモン汁 小さじ2"),
        ("Sesame paste", 2.0, "tbsp", "Glaze", "練りごま 大さじ2"),
        ("Lemon juice", 4.0, "tsp", "Glaze", "レモン汁 小さじ4"),
        ("Yogurt", 1.0, "tbsp", "Glaze", "ヨーグルト 大さじ1"),
        ("Honey", 1.0, "tbsp", "Glaze", "はちみつ 大さじ1"),
    ]
    data = load("draft.json") | {"warnings": [], "ingredients": [
        {"name": name, "quantity": quantity, "unit": unit, "notes": None, "section": section, "optional": False,
         "originalText": text}
        for name, quantity, unit, section, text in rows
    ]}
    recipe = validate(data)
    assert [(i.name, i.quantity, i.unit, i.section, i.original_text) for i in recipe.ingredients] == rows
    assert recipe.warnings == [
        f"Check metric measurement for {name} ({section}): no reliable conversion for {quantity:g} {unit}."
        for name, quantity, unit, section, _ in rows
    ]
    assert section_titles(recipe.ingredients) == ["Filling", None, None, "Glaze", None, None, None]


# --- Mealie section titles -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("sections", "titles"), [
    ([None, None], [None, None]),
    (["Sauce", "Sauce", "Topping"], ["Sauce", None, "Topping"]),
    ([None, "Sauce", "Sauce", None, None, "Topping", None], [None, "Sauce", None, "Other", None, "Topping", "Other"]),
    (["Sauce", "  ", ""], ["Sauce", "Other", None]),  # blank counts as ungrouped
    (["Other", None], ["Other", None]),  # an explicit "Other" section continues
    (["Sauce", "Topping", "Sauce"], ["Sauce", "Topping", "Sauce"]),  # sections are runs, never merged or reordered
    ([], []),
])
def test_section_titles(sections, titles):
    ingredients = [
        Ingredient.model_validate({
            "name": f"item {index}", "quantity": None, "unit": None, "notes": None, "section": section,
            "optional": False, "originalText": None,
        })
        for index, section in enumerate(sections)
    ]
    assert section_titles(ingredients) == titles


def test_fixture_titles_keep_leading_ungrouped_ingredient_untitled():
    draft = RecipeDraft.model_validate(load("draft.json"))
    assert section_titles(draft.ingredients) == [None, "Braising liquid", None, None, None, "To serve"]


# --- model-facing JSON Schema -----------------------------------------------------------------------------------


def test_committed_schema_matches_the_model():
    assert SCHEMA_FILE.read_text(encoding="utf-8") == draft_json_schema_text(), (
        "importer/prompts/recipe.schema.v1.json is out of date: "
        "uv run python -m importer.recipe > importer/prompts/recipe.schema.v1.json"
    )


def _walk(schema):
    yield schema
    for sub in schema.get("properties", {}).values():
        yield from _walk(sub)
    if "items" in schema:
        yield from _walk(schema["items"])


def test_schema_uses_only_grammar_safe_constructs():
    for node in _walk(draft_json_schema()):
        assert set(node) <= {"type", "additionalProperties", "properties", "required", "items"}
        if node["type"] == "object":
            assert node["additionalProperties"] is False
            assert node["required"] == list(node["properties"])  # every key, so unknown is an explicit null
        if isinstance(node["type"], list):
            assert node["type"][1] == "null" and isinstance(node["type"][0], str)


def test_schema_leaves_out_importer_owned_fields():
    properties = draft_json_schema()["properties"]
    assert list(properties) == [
        "title",
        "description",
        "servings",
        "prepTimeMinutes",
        "cookTimeMinutes",
        "ingredients",
        "steps",
        "tags",
        "coverImageTimestampSeconds",
        "warnings",
    ]


# --- timestamp links --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "label"),
    [(0, "00:00"), (45, "00:45"), (188, "03:08"), (3599, "59:59"), (3600, "1:00:00"), (3723, "1:02:03"),
     (36000, "10:00:00")],
)
def test_timestamp_link(seconds, label):
    expected = f"[▶ {label}](https://www.youtube.com/watch?v={VIDEO_ID}&t={seconds}s)"
    assert timestamp_link(VIDEO_ID, seconds) == expected


@pytest.mark.parametrize("seconds", [-1, 1.5, True, None])
def test_timestamp_link_rejects_bad_seconds(seconds):
    with pytest.raises(ValueError):
        timestamp_link(VIDEO_ID, seconds)


@pytest.mark.parametrize("video_id", ["", "abc", "abc)def[ghi", "AbCdEfGhI_0&t=1", "AbCdEfGhI_0\n"])
def test_timestamp_link_rejects_bad_video_id(video_id):
    with pytest.raises(ValueError):
        timestamp_link(video_id, 45)


@pytest.mark.parametrize(("frame_seconds", "non_recipe_frame_seconds", "expected"), [
    ((10, 20, 40), (), [0, None, 10, 20, 20, None, None, None]),
    ((10, 20, 40), (10,), [0, None, None, 20, 20, None, None, None]),
    ((10, 40), (), [0, None, 10, None, None, None, None, None]),
])
def test_silent_step_links_require_the_steps_own_in_range_recipe_frame(
    frame_seconds, non_recipe_frame_seconds, expected,
):
    data = load("draft.json")
    data["steps"] = [
        {"instruction": "Load the blender.", "timestampSeconds": 0, "imageTimestampSeconds": 0},
        {"instruction": "Start blending.", "timestampSeconds": None, "imageTimestampSeconds": 10},
        {"instruction": "Blend until smooth.", "timestampSeconds": 10, "imageTimestampSeconds": 10},
        {"instruction": "Lift the lid.", "timestampSeconds": 20, "imageTimestampSeconds": 20},
        {"instruction": "Check the texture.", "timestampSeconds": 20, "imageTimestampSeconds": 20},
        {"instruction": "Pour into the bowl.", "timestampSeconds": 20, "imageTimestampSeconds": 10},
        {"instruction": "Sift the flour.", "timestampSeconds": 20, "imageTimestampSeconds": None},
        {"instruction": "Add the flour.", "timestampSeconds": 40, "imageTimestampSeconds": 40},
    ]
    recipe = validate(data, marker_seconds=(), frame_seconds=(0, *frame_seconds),
                      non_recipe_frame_seconds=non_recipe_frame_seconds, duration_seconds=35)
    assert [step.timestamp_seconds for step in recipe.steps] == expected


def test_frame_can_link_a_silent_action_in_a_narrated_video():
    data = load("draft.json")
    data["steps"] = [
        {"instruction": "Poke the cake.", "timestampSeconds": 336, "imageTimestampSeconds": None},
        {"instruction": "Pour the glaze.", "timestampSeconds": 360, "imageTimestampSeconds": 360},
        {"instruction": "Let the glaze cool.", "timestampSeconds": 369, "imageTimestampSeconds": 360},
        {"instruction": "Slice the cake.", "timestampSeconds": 368, "imageTimestampSeconds": 370},
    ]
    recipe = validate(data, marker_seconds=(336, 359, 369, 370), frame_seconds=(360, 370))
    assert [step.timestamp_seconds for step in recipe.steps] == [336, 360, 369, None]


def test_backward_transcript_and_frame_links_are_removed_without_reordering_steps():
    data = load("draft.json")
    data["steps"] = [
        {"instruction": "Mix.", "timestampSeconds": 20, "imageTimestampSeconds": None},
        {"instruction": "Rest.", "timestampSeconds": 19, "imageTimestampSeconds": 19},
        {"instruction": "Bake.", "timestampSeconds": 18, "imageTimestampSeconds": None},
        {"instruction": "Serve.", "timestampSeconds": 22, "imageTimestampSeconds": 22},
    ]
    recipe = validate(data, marker_seconds=(18, 20), frame_seconds=(19, 22))
    assert [step.instruction for step in recipe.steps] == ["Mix.", "Rest.", "Bake.", "Serve."]
    assert [step.timestamp_seconds for step in recipe.steps] == [20, None, None, 22]
    assert recipe.steps[1].image_timestamp_seconds == 19
    assert ("Removed the video link from steps 2, 3: "
            "its time was earlier than a preceding step's link.") in recipe.warnings
