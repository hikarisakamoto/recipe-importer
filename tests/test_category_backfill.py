from collections import Counter
from uuid import uuid4

import httpx
import pytest

from importer import category_backfill


TARGET = {key: str(uuid4()) for key in ("userId", "groupId", "householdId")}
CREATED = "2026-12-11T00:00:00Z"
SAVED = "2026-12-11T00:00:03Z"
CATEGORY = {"id": str(uuid4()), "name": "Soup & Stew", "slug": "soup-stew"}


def recipe(video_id, *, name="Tomato Soup", **fields):
    org_url = f"https://www.youtube.com/watch?v={video_id}"
    ref = str(uuid4())
    return {
        **TARGET, "id": str(uuid4()), "slug": video_id, "orgURL": org_url, "name": name,
        "extras": {"importer": "recipe-importer", "youtubeId": video_id, "publicationKey": "a" * 64},
        "createdAt": CREATED, "dateUpdated": SAVED, "updatedAt": SAVED,
        "settings": {"locked": False, "public": False}, "recipeCategory": [],
        "notes": [{"title": "Source", "text": f"- Video: {org_url}", "referenceId": str(uuid4())}],
        "recipeIngredient": [{"referenceId": ref}],
        "recipeInstructions": [{"id": str(uuid4()), "ingredientReferences": [{"referenceId": ref}],
                                "noteReferences": [], "text": "Simmer the tomatoes."}],
        **fields,
    }


def run(recipes, catalog, *, change=None):
    requests = Counter()
    details = {row["id"]: row for row in recipes}
    summaries = [{key: row[key] for key in ("id", "slug", "updatedAt", "orgURL")} for row in recipes]
    for row in summaries:
        # RecipeSummary serializes UTC differently than RecipeOut in pinned Mealie.
        row["updatedAt"] = row["updatedAt"].replace("Z", "+00:00")

    def handle(request):
        assert request.method == "GET"
        path = request.url.path
        requests[path] += 1
        match path:
            case "/api/users/self":
                value = {"id": TARGET["userId"], "admin": False, **TARGET}
            case "/api/app/about":
                value = {"version": "v3.31.0"}
            case "/api/organizers/categories" | "/api/recipes":
                assert request.url.params["perPage"] == "-1"
                items = summaries if path.endswith("/recipes") else catalog
                value = {"items": items, "total": len(items)}
            case _:
                value = details[path.rsplit("/", 1)[1]]
        if change:
            value = change(path, requests[path], value)
        return httpx.Response(200, json=value)

    with httpx.Client(base_url="http://mealie.test", transport=httpx.MockTransport(handle)) as api:
        result = category_backfill.preview(api)
    return result["counts"], {entry["id"]: entry for entry in result["recipes"]}


def test_preview_only_proposes_for_confirmed_uncategorized_imports():
    eligible = recipe("Eligible001")
    preserved = recipe("Preserved01", recipeCategory=[CATEGORY])
    ambiguous = recipe("Ambiguous01", name="Soup with Garlic Bread")
    drifted = recipe("Drifted0001", dateUpdated="2026-12-11T00:01:00Z", updatedAt="2026-12-11T00:01:00Z")
    broken = recipe("Badsource01", orgURL=None)
    old = recipe("Oldimport01")
    del old["extras"]["publicationKey"]
    duplicate = recipe("Duplicate01")
    unrelated = recipe("Duplicate01", extras={})
    counts, rows = run([eligible, preserved, ambiguous, drifted, broken, old, duplicate, unrelated], [CATEGORY])
    assert counts == {"listed": 8, "review": 1, "preserve": 1, "held": 5, "unmarked": 1, "inventoryDrift": 0}
    assert rows[eligible["id"]] == {
        "id": eligible["id"], "status": "review", "before": eligible,
        "proposedCategory": {"name": CATEGORY["name"], "id": CATEGORY["id"]},
    }
    assert rows[preserved["id"]]["categories"] == [CATEGORY]
    assert rows[ambiguous["id"]]["reason"] == "no unambiguous supported dish category"
    assert rows[drifted["id"]]["reason"] == "possible edit since publication"
    assert rows[broken["id"]]["reason"] == "not a confirmed completed import"
    assert rows[old["id"]]["reason"] == "missing or invalid recipe evidence"
    assert rows[duplicate["id"]]["reason"] == "duplicate source URL"
    assert unrelated["id"] not in rows


@pytest.mark.parametrize("endpoint", ["recipes", "organizers/categories", "detail"])
def test_preview_withholds_proposals_after_concurrent_changes(endpoint):
    eligible = recipe("Eligible001")
    path = "/api/" + (f"recipes/{eligible['id']}" if endpoint == "detail" else endpoint)

    def change(request_path, count, value):
        if request_path != path or count != 2:
            return value
        if endpoint == "detail":
            return value | {"description": "Edited during review."}
        return {"items": [], "total": 0}

    counts, rows = run([eligible], [CATEGORY], change=change)
    assert counts.get("review", 0) == 0
    assert rows[eligible["id"]]["status"] == "held"


@pytest.mark.parametrize(("fields", "reason"), [
    ({"userId": str(uuid4())}, "not a confirmed completed import"),
    ({"settings": {"locked": True, "public": False}}, "public or locked"),
    ({"recipeIngredient": [], "recipeInstructions": []}, "missing recipe contents"),
])
def test_preview_holds_recipe_outside_safe_review_scope(fields, reason):
    eligible = recipe("Eligible001", **fields)
    _, rows = run([eligible], [])
    assert rows[eligible["id"]] == {"id": eligible["id"], "status": "held", "reason": reason}


def test_preview_shows_new_name_without_creating_category():
    eligible = recipe("Eligible001", name="Chocolate Brownies")
    _, rows = run([eligible], [])
    assert rows[eligible["id"]]["proposedCategory"] == {"name": "Desserts"}
