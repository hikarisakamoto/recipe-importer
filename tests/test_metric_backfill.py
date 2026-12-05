import pytest

from importer import metric_backfill as backfill
from importer.recipe import timestamp_link


UUID = "c50a1289-da2b-44db-a0f9-72e047224a16"
VIDEO = "STGmetric01"
RECIPE = {
    "id": UUID,
    "extras": {"youtubeId": VIDEO},
    "assets": [{"fileName": "step-1.webp", "name": "Step 1"}],
    "recipeIngredient": [],
}


def test_mixed_oven_setting_and_unresolved_liquids():
    text = ("Bake at 375°F for 20 minutes and brush with 2 tablespoons oil. "
            "Add 2 metric cups (200 mL) broth. Stir in 100 g vinegar.")
    after, held = backfill._step_change(text, RECIPE, None)
    assert after == text.replace("375°F", "191 °C")
    assert [hold["diagnostic"] for hold in held] == ["liquidVolume"] * 3
    assert backfill._step_change(after, RECIPE, None) == (None, held)


@pytest.mark.parametrize("text", [
    "Roast at 375°F or 180°C.",
    "Roast at 375°F for 20 minutes or at 350°F for 30 minutes.",
    "Cook until the internal temperature reaches 155°F-165°F.",
])
def test_alternative_and_doneness_fahrenheit_is_held(text):
    after, held = backfill._step_change(text, RECIPE, None)
    assert after is None
    assert any(hold.get("diagnostic") == "fahrenheit" for hold in held)


def test_reviewed_temperature_replaces_only_unique_exact_span_and_preserves_suffix():
    body = "Sear for about 2-3 minutes per side until fully cooked (internal temp 155°F-165°F). Remove and let rest."
    suffix = (f' {timestamp_link(VIDEO, 120)}\n\n<img src="/api/media/recipes/{UUID}/assets/step-1.webp" '
              'width="100%" alt="Step 1">')
    step = {"text": body + suffix, "id": "d17c8075-358c-48af-a1e9-ceff219b3046"}
    recipe = RECIPE | {"recipeInstructions": [step]}
    replacement = {"uuid": UUID, "step": 1, "before": "155°F-165°F", "after": "at least 74 °C at the thickest point"}
    changes, held = backfill._changes(recipe, [], replacement)
    expected = body.replace(replacement["before"], replacement["after"]) + suffix
    assert changes == [{"field": "recipeInstructions", "index": 0, "before": {"text": step["text"]},
                        "after": {"text": expected}}]
    assert not held
    after = RECIPE | {"recipeInstructions": [step | {"text": expected}]}
    assert backfill._changes(after, []) == ([], [])
    for changed_text in (expected, body + " " + body + suffix):
        with pytest.raises(backfill.BackfillError, match="missing, ambiguous or already converted"):
            backfill._changes(RECIPE | {"recipeInstructions": [step | {"text": changed_text}]}, [], replacement)
