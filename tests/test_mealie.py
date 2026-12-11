import copy
import json
import re
import traceback
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs

import httpx
import pytest

from importer import logs
from importer.config import Config, ConfigError
from importer.mealie import (
    IMPORTER,
    SETTINGS,
    ImporterUser,
    MealieError,
    StoredRecipe,
    _slug,
    find_existing,
    importer_user,
    publish,
    recipe_payload,
    server_version,
    stored_images,
)
from importer.recipe import Provenance, Recipe, RecipeDraft, Source, validate_draft

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "recipe"
TOKEN = "test-token-3f9a1c"  # a fake token, so leaks are detectable
BASE = "http://mealie.test"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16
# What Mealie keeps of an uploaded cover (FINDINGS §4): three WebP files of different sizes.
STORED_IMAGES = {"original.webp": WEBP, "min-original.webp": WEBP + b"\x00" * 100, "tiny-original.webp": WEBP[:20]}
DEFAULT_SETTINGS = {key: True for key in SETTINGS}  # what a partial settings object resets to (public: true!)
STEP_PICTURES = {1: WEBP + b"step one", 3: WEBP + b"step three"}  # from media.write_step_images()
TOAST_VIDEO_ID = "TestToast_0"
TOAST_MARKERS = (0, 7, 42, 48, 57, 73, 91, 107, 126, 146, 166, 188, 208, 229, 253, 276, 291, 310, 330)


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def config(**changes):
    values = {
        "mealie_url": BASE, "mealie_token": TOKEN, "ollama_url": "http://127.0.0.1:11434", "ollama_model": "m",
        "work_root": Path("/nonexistent"), "env_file": Path("/nonexistent/importer.env"),
    }
    return Config(**(values | changes))


def kakuni():
    return Recipe.model_validate(load("recipe.json"))


def toast_recipe():
    """Validate the synthetic draft as the pipeline would before publishing."""
    return validate_draft(
        RecipeDraft.model_validate(load("v1-draft.json")),
        source=Source.model_validate({"type": "youtube", "videoId": TOAST_VIDEO_ID,
                                      "url": f"https://www.youtube.com/watch?v={TOAST_VIDEO_ID}",
                                      "channel": "Example"}),
        provenance=Provenance.model_validate({"transcript": "whisper", "transcriptLanguage": "en"}),
        duration_seconds=333,
        marker_seconds=TOAST_MARKERS,
        frame_seconds=tuple(range(0, 331, 10)),
        non_recipe_frame_seconds=(140, 240),
    )


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")


# Computed with python-slugify 9.1.3 (text-unidecode) inside the Mealie v3.31.0 image, 2026-11-30.
MEALIE_SLUGS = {
    "Jalapeño": "jalapeno", "Café": "cafe", "CAFÉ": "cafe", "Crème brûlée": "creme-brulee", "Straße": "strasse",
    "Smørrebrød": "smorrebrod", "Œufs": "oeufs", "Ærø": "aero", "Łódź": "lodz", "Þorri": "thorri",
    "Grandma's": "grandma-s", "1,000 Island": "1000-island", "One Pot": "one-pot", "one-pot": "one-pot",
    "naïve": "naive", "ﬁsh": "fish", "Ĳssel": "ijssel", "x_y": "x-y",
}


def mealie_slug(name):
    """Mealie's python-slugify result: from the table above, or the plain ASCII rule."""
    if name in MEALIE_SLUGS:
        return MEALIE_SLUGS[name]
    assert name.isascii(), f"add Mealie's slug for {name!r} to MEALIE_SLUGS"
    return slugify(name)


def sqlite_lower(text):
    return "".join(char.lower() if char.isascii() else char for char in text)  # SQLite lower() folds ASCII only


class FakeMealie:
    """httpx.MockTransport handler with the Mealie v3.31 behaviour the publisher depends on (docs/FINDINGS.md §4)."""

    def __init__(self, *, units=(), foods=(), categories=(), admin=False, can_organize=True, fail=None, mutate=None,
                 meanwhile=(), version="v3.31.0"):
        self.records = {"units": [dict(item) for item in units], "foods": [dict(item) for item in foods]}
        self.recipes = {}
        self.tags = {}
        self.categories = {row["slug"]: row for row in categories}
        self.requests = []
        self.asset_files = {}  # (recipe id, file name) -> bytes, stored as uploaded like Mealie's assets
        self.version = version
        self.admin = admin
        self.can_organize = can_organize
        self.fail = fail or {}  # (method, path regex) -> (status, json body)
        self.mutate = mutate  # called with the stored recipe after a PATCH
        self.meanwhile = list(meanwhile)  # (kind, record) another client creates just before the importer does

    def __call__(self, request):
        path = request.url.path
        if path == "/api/app/about":  # public: the token is not sent
            assert "authorization" not in request.headers
        else:
            assert request.headers["authorization"] == f"Bearer {TOKEN}"
        self.requests.append((request.method, path))
        for (method, pattern), (status, body) in self.fail.items():
            if method == request.method and re.fullmatch(pattern, path):
                return httpx.Response(status, json=body(request) if callable(body) else body)
        query = parse_qs(request.url.query.decode())
        match request.method, path.split("/")[2:]:
            case "GET", ["app", "about"]:
                return httpx.Response(200, json={"production": True, "version": self.version, "allowSignup": False})
            case "GET", ["users", "self"]:
                return httpx.Response(200, json={
                    "groupSlug": "home", "admin": self.admin, "canOrganize": self.can_organize, "canManage": False,
                })
            case "GET", [("units" | "foods") as kind]:
                return self.lookup(kind, query)
            case "GET", ["organizers", "categories"]:
                assert query == {"perPage": ["-1"]}
                return httpx.Response(200, json={"items": list(self.categories.values()), "total": len(self.categories)})
            case "POST", [("units" | "foods") as kind]:
                return self.create(kind, json.loads(request.content))
            case "GET", ["recipes"]:
                assert query["perPage"] == ["-1"]
                items = [{"id": r["id"], "orgURL": r["orgURL"]} for r in self.recipes.values()]  # no extras
                if "queryFilter" in query:
                    (expression,) = query["queryFilter"]
                    url = re.fullmatch(r'orgURL = "([^"]+)"', expression)[1]
                    items = [item for item in items if (item["orgURL"] or "").lower() == url.lower()]
                return httpx.Response(200, json={"items": items})
            case "POST", ["recipes"]:
                name = json.loads(request.content)["name"]
                base = mealie_slug(name)
                slug = base[:250]
                suffix = 0
                while slug in self.recipes:  # like Mealie: a taken slug gives "<name> (n)" and "<slug>-n"
                    suffix += 1
                    ending = f"-{suffix}"
                    slug = base[:250 - len(ending)].rstrip("-") + ending
                if suffix:
                    name = f"{name} ({suffix})"
                self.recipes[slug] = {
                    "id": str(uuid.uuid4()), "slug": slug, "name": name, "description": "", "orgURL": None,
                    "recipeServings": 0.0, "prepTimeSeconds": None, "performTimeSeconds": None,
                    "totalTimeSeconds": None, "extras": {}, "recipeIngredient": [], "recipeInstructions": [],
                    "tags": [], "recipeCategory": [], "notes": [], "settings": dict(DEFAULT_SETTINGS), "image": None,
                    "assets": [],
                }
                return httpx.Response(201, json=slug)
            case "POST", ["recipes", ref, "assets"]:
                recipe = self.recipes.get(ref)  # the publisher uploads by staging slug
                if recipe is None:
                    return httpx.Response(404, json={})
                fields = multipart(request)
                name, extension = fields["name"].decode(), fields["extension"].decode()
                assert fields["icon"] == b"mdi-image" and extension == "webp"
                file_name = f"{mealie_slug(name)}.{extension}"
                if (recipe["id"], file_name) in self.asset_files:  # like Mealie: a taken name gets a random suffix
                    file_name = f"{mealie_slug(name)}_{uuid.uuid4().hex[:8]}.{extension}"
                self.asset_files[(recipe["id"], file_name)] = fields["file"]
                asset = {"name": name, "icon": "mdi-image", "fileName": file_name}
                recipe["assets"].append(asset)
                return httpx.Response(200, json=asset)
            case "GET", ["media", "recipes", recipe_id, "assets", file_name]:
                data = self.asset_files.get((recipe_id, file_name))  # media needs no token in Mealie either
                return httpx.Response(404) if data is None else httpx.Response(200, content=data)
            case "PATCH", ["recipes", ref]:
                return self.patch(self.find(ref), json.loads(request.content))
            case "PUT", ["recipes", ref, "image"]:
                recipe = self.recipes.get(ref)  # the real route only resolves slugs (by id: HTTP 500)
                if recipe is None:
                    return httpx.Response(500, json={"detail": {"message": "Unknown Error",
                                                                "exception": "NoResultFound"}})
                body = request.content
                assert b'name="extension"\r\n\r\npng' in body and PNG in body
                recipe["image"] = "k3y"
                return httpx.Response(200, json={"image": "k3y"})
            case "GET", ["recipes", ref]:
                recipe = self.find(ref)
                return httpx.Response(200, json=recipe) if recipe else httpx.Response(404, json={})
            case "DELETE", ["recipes", ref]:
                recipe = self.find(ref)
                if recipe is None:
                    return httpx.Response(404, json={})
                del self.recipes[recipe["slug"]]
                for file_key in [key for key in self.asset_files if key[0] == recipe["id"]]:
                    del self.asset_files[file_key]  # Mealie removes the recipe's directory
                return httpx.Response(200, json=recipe)
            case "GET", ["media", "recipes", recipe_id, "images", name] if name in STORED_IMAGES:
                recipe = next((r for r in self.recipes.values() if r["id"] == recipe_id), None)
                if not recipe or not recipe["image"]:
                    return httpx.Response(404)
                return httpx.Response(200, content=STORED_IMAGES[name])
        raise AssertionError(f"unexpected request {request.method} {path}")

    def find(self, ref):
        return self.recipes.get(ref) or next((r for r in self.recipes.values() if r["id"] == ref), None)

    def lookup(self, kind, query):
        assert query == {"perPage": ["-1"]}  # one lookup path: the full list, matched by the publisher
        items = self.records[kind]
        return httpx.Response(200, json={"page": 1, "perPage": -1, "total": len(items), "items": items})

    def create(self, kind, body):
        if not self.can_organize:
            return httpx.Response(403, json={"detail": {"message": "You do not have permission to perform this "
                                                                   "action"}})
        for other in [(k, r) for k, r in self.meanwhile if k == kind and r["name"] == body["name"]]:
            self.meanwhile.remove(other)
            self.records[kind].append(other[1])
        if any(item["name"] == body["name"] for item in self.records[kind]):  # unique (name, group): exact names
            return httpx.Response(409, json={"detail": {"message": "Already exists"}})
        item = {"id": str(uuid.uuid4()), "name": body["name"], "pluralName": None, "aliases": []}
        self.records[kind].append(item)
        return httpx.Response(201, json=item)

    def patch(self, recipe, body):
        if "name" in body:
            assert set(body) == {"name", "orgURL", "extras"}
            slug = mealie_slug(body["name"])[:250]
            if slug in self.recipes and self.recipes[slug] is not recipe:
                return httpx.Response(400, json={"detail": {"message": "Recipe already exists"}})
            del self.recipes[recipe["slug"]]
            recipe["slug"] = slug
            self.recipes[slug] = recipe
            recipe.update(body)
            return httpx.Response(200, json=recipe)
        for key, value in body.items():
            if key == "settings" and set(value) != set(SETTINGS):
                value = DEFAULT_SETTINGS | value  # Mealie resets the missing settings to model defaults
            if key == "recipeIngredient":
                value = [self.resolve_ingredient(item) for item in value]
            if key == "tags":
                value = [self.resolve_tag(tag["name"]) for tag in value]
            if key == "recipeCategory":
                value = [self.resolve_category(category) for category in value]
            if key == "notes":
                value = [note | {"referenceId": str(uuid.uuid4())} for note in value]
            if key == "assets":  # like Mealie: files the list no longer names are deleted
                listed = {asset["fileName"] for asset in value}
                for file_key in [k for k in self.asset_files if k[0] == recipe["id"] and k[1] not in listed]:
                    del self.asset_files[file_key]
            if key == "recipeInstructions":
                value = [{"id": str(uuid.uuid4()), "title": None, "summary": None, "ingredientReferences": [],
                          "durationSeconds": None} | step for step in value]
            recipe[key] = value
        if self.mutate:
            self.mutate(recipe)
        return httpx.Response(200, json=recipe)

    def resolve_tag(self, name):
        # Like Mealie's _resolve_organizer: by name (SQLite lower() against Python's lower()), then by slug.
        name, slug = name.strip(), mealie_slug(name.strip())
        existing = next((tag for tag in self.tags.values() if sqlite_lower(tag["name"]) == name.lower()), None)
        return existing or self.tags.setdefault(slug, {"id": str(uuid.uuid4()), "name": name, "slug": slug})

    def resolve_category(self, ref):
        if "id" in ref:
            return next(row for row in self.categories.values() if row["id"] == ref["id"])
        name, slug = ref["name"], mealie_slug(ref["name"])
        return self.categories.setdefault(slug, {"id": str(uuid.uuid4()), "name": name, "slug": slug})

    def resolve_ingredient(self, item):
        def record(kind, ref):
            if ref is None:
                return None
            assert set(ref) == {"id", "name"}  # the real Mealie answers 422 without the name
            found = next((r for r in self.records[kind] if r["id"] == ref["id"]), None)
            assert found, f"{kind} must exist and be referenced by id"
            return found

        quantity = item["quantity"]
        if isinstance(quantity, float):
            quantity = round(quantity, 3)  # validate_quantity: INGREDIENT_QTY_PRECISION = 3
        return item | {"quantity": quantity, "unit": record("units", item["unit"]),
                       "food": record("foods", item["food"]), "display": "...", "referenceId": str(uuid.uuid4())}

    def paths(self, method=None):
        return [path for m, path in self.requests if method in (None, m)]


def run(fake, recipe=None, *, cover=None, step_images=None):
    with TemporaryDirectory() as work_root:
        return publish(recipe or kakuni(), cover=cover, config=config(work_root=Path(work_root)),
                       step_images=step_images, transport=httpx.MockTransport(fake))


@pytest.mark.parametrize("existing", [False, True])
def test_publish_files_a_validated_legacy_draft_separately_from_tags(existing):
    catalog = [{"id": str(uuid.uuid4()), "name": "sOuPs AND sTeWs", "slug": "soups-and-stews"}] if existing else []
    recipe = toast_recipe().model_copy(update={"title": "Tomato Soup"})
    fake = FakeMealie(categories=catalog)
    url = run(fake, recipe)
    stored = fake.recipes["tomato-soup"]
    assert [row["name"] for row in stored["tags"]] == recipe.tags
    (category,) = stored["recipeCategory"]
    assert category["name"] == (catalog[0]["name"] if existing else "Soups & Stews")
    if existing:
        assert category["id"] == catalog[0]["id"]
    fake.requests.clear()
    assert run(fake, recipe) == url
    assert all(method == "GET" for method, _ in fake.requests)
    assert "/api/organizers/categories" not in fake.paths()


def test_publish_stops_if_category_was_not_saved():
    fake = FakeMealie(mutate=lambda stored: stored.update(recipeCategory=[]))
    with pytest.raises(MealieError, match=r"as sent \(category\)"):
        run(fake, toast_recipe().model_copy(update={"title": "Tomato Soup"}))
    assert fake.recipes == {}


def test_publish_abstains_without_even_reading_the_catalog():
    fake = FakeMealie()
    run(fake, toast_recipe().model_copy(update={"title": "Soup and Salad"}))
    assert fake.recipes["soup-and-salad"]["recipeCategory"] == []
    assert "/api/organizers/categories" not in fake.paths()


def multipart(request):
    """The fields of a multipart/form-data request body, as bytes."""
    boundary = re.search(r"boundary=([^;\s]+)", request.headers["content-type"])[1].encode()
    fields = {}
    for part in request.content.split(b"--" + boundary):
        head, separator, body = part.partition(b"\r\n\r\n")
        if separator and (match := re.search(rb'name="([^"]+)"', head)):
            fields[match[1].decode()] = body.removesuffix(b"\r\n")
    return fields


@pytest.fixture
def cover(tmp_path):
    path = tmp_path / "cover.png"
    path.write_bytes(PNG)
    return path


# --- payload mapping --------------------------------------------------------------------------------------------


def test_payload_maps_the_contract():
    recipe = kakuni()
    units = {name: {"id": f"u-{name}", "name": name} for name in ("g", "tbsp", "clove")}
    foods = {name: {"id": f"f-{name}", "name": name.title()}
             for name in ("pork belly", "soy sauce", "mirin", "garlic", "salt", "spring onion")}
    link = "https://www.youtube.com/watch?v=AbCdEfGhI_0"
    assert recipe_payload(recipe, units=units, foods=foods) == {
        "description": "Pork belly simmered until tender in a soy, mirin and sugar glaze.",
        "recipeServings": 4,
        "prepTimeSeconds": 900,
        "performTimeSeconds": 7200,
        "totalTimeSeconds": 8100,
        "orgURL": link,
        "extras": {"importer": "recipe-importer", "youtubeId": "AbCdEfGhI_0"},
        "recipeIngredient": [
            {"title": None, "quantity": 500, "unit": {"id": "u-g", "name": "g"},
             "food": {"id": "f-pork belly", "name": "Pork Belly"},
             "note": "cut into 5 cm cubes", "originalText": "豚バラ肉 500g"},
            {"title": "Braising liquid", "quantity": 3, "unit": {"id": "u-tbsp", "name": "tbsp"},
             "food": {"id": "f-soy sauce", "name": "Soy Sauce"},
             "note": "", "originalText": "醤油 大さじ3"},
            {"title": None, "quantity": 2.5, "unit": {"id": "u-tbsp", "name": "tbsp"},
             "food": {"id": "f-mirin", "name": "Mirin"},
             "note": "", "originalText": "みりん 大さじ2と1/2"},
            {"title": None, "quantity": 2, "unit": {"id": "u-clove", "name": "clove"},
             "food": {"id": "f-garlic", "name": "Garlic"},
             "note": "2-3 cloves, crushed", "originalText": "にんにく 2〜3片"},
            {"title": None, "quantity": None, "unit": None, "food": {"id": "f-salt", "name": "Salt"},
             "note": "",
             "originalText": None},
            {"title": "To serve", "quantity": 1, "unit": None, "food": {"id": "f-spring onion", "name": "Spring Onion"},
             "note": "optional, thinly sliced, to garnish", "originalText": None},
        ],
        "recipeInstructions": [
            {"text": f"Cut the pork belly into 5 cm cubes. [▶ 00:45]({link}&t=45s)"},
            {"text": f"Sear the cubes on all sides until browned. [▶ 03:08]({link}&t=188s)"},
            {"text": f"Add the braising liquid, cover and simmer for 2 hours. [▶ 06:52]({link}&t=412s)"},
            {"text": "Garnish with spring onion and serve."},
        ],
        "tags": [{"name": "Japanese"}, {"name": "Pork"}],
        "notes": [
            {"title": "Source", "text": f"- Channel: Example Kitchen\n- Video: {link}\n"
                                        "- Transcript: whisper.cpp transcript (ja)"},
            {"title": "Import warnings", "text": "- Quantity not stated for salt"},
        ],
        "settings": SETTINGS,
    }


def test_payload_leaves_out_unknowns_and_has_no_warnings_note_without_warnings():
    data = load("recipe.json") | {"description": None, "servings": None, "prepTimeMinutes": 10,
                                  "cookTimeMinutes": None, "warnings": [], "tags": ["One Pot", "one-pot", " ", "Rice"]}
    data["source"]["channel"] = None
    data["provenance"] = {"transcript": "none", "transcriptLanguage": None}
    data["ingredients"][4]["optional"] = True  # optional without notes: "optional"
    data["ingredients"][4]["notes"] = None
    recipe = Recipe.model_validate(data)
    ref = {"id": "x", "name": "x"}
    payload = recipe_payload(recipe, units={"g": ref, "tbsp": ref, "clove": ref},
                             foods={i.name: ref for i in recipe.ingredients})
    assert "description" not in payload and "recipeServings" not in payload
    assert payload["prepTimeSeconds"] == 600
    assert "performTimeSeconds" not in payload and "totalTimeSeconds" not in payload
    assert payload["notes"] == [{"title": "Source", "text": "- Video: https://www.youtube.com/watch?v=AbCdEfGhI_0\n"
                                                            "- Transcript: none"}]
    assert payload["tags"] == [{"name": "One Pot"}, {"name": "Rice"}]  # one slug once: Mealie would create it twice
    assert payload["recipeIngredient"][4]["note"] == "optional"


def test_payload_uses_the_other_section_after_a_named_one():
    data = load("recipe.json")
    data["ingredients"][5]["section"] = None
    ref = {"id": "x", "name": "x"}
    payload = recipe_payload(Recipe.model_validate(data), units={"g": ref, "tbsp": ref, "clove": ref},
                             foods={i["name"]: ref for i in data["ingredients"]})
    assert [i["title"] for i in payload["recipeIngredient"]] == [None, "Braising liquid", None, None, None, "Other"]


# --- publishing -------------------------------------------------------------------------------------------------


def test_publishes_the_validated_draft_and_verifies_it(cover):
    fake = FakeMealie()
    url = run(fake, toast_recipe(), cover=cover)

    assert url == f"{BASE}/g/home/r/pear-and-cheddar-toasts-with-radish-salad"
    (stored,) = fake.recipes.values()
    assert stored["settings"] == SETTINGS and stored["settings"]["public"] is False
    assert stored["image"] == "k3y"
    assert [u["name"] for u in fake.records["units"]] == ["cups", "tbsp", "g", "tsp", "clove"]
    assert stored["recipeIngredient"][4]["quantity"] == pytest.approx(226.796185)
    assert len(fake.records["foods"]) == 18  # "lemon juice" appears twice but is created once
    lemon = [i["food"]["id"] for i in stored["recipeIngredient"] if i["food"]["name"] == "lemon juice"]
    assert len(lemon) == 2 and lemon[0] == lemon[1]
    assert stored["recipeInstructions"][0]["text"] == (
        "Toast the sourdough lightly on both sides. "
        f"[▶ 00:42](https://www.youtube.com/watch?v={TOAST_VIDEO_ID}&t=42s)"
    )
    assert stored["extras"]["importer"] == "recipe-importer"
    assert stored["extras"]["youtubeId"] == TOAST_VIDEO_ID
    key = stored["extras"]["publicationKey"]
    stage = f"recipe-importer-pending-{key}"
    assert [n["title"] for n in stored["notes"]] == ["Source", "Import warnings"]
    recipe_requests = [(m, p) for m, p in fake.requests if "/recipes" in p or "/media/" in p]
    rid = stored["id"]
    assert recipe_requests == [
        ("GET", "/api/recipes"),
        ("GET", f"/api/recipes/{stage}"),
        ("POST", "/api/recipes"),
        ("PATCH", f"/api/recipes/{stage}"),
        ("PUT", f"/api/recipes/{stage}/image"),
        ("GET", f"/api/recipes/{rid}"),
        ("GET", f"/api/media/recipes/{rid}/images/original.webp"),
        ("PATCH", f"/api/recipes/{rid}"),
    ]
    assert fake.requests[0] == ("GET", "/api/users/self")


def test_recipe_whose_slug_is_taken_is_published_with_a_numbered_suffix(cover):
    # "Braised pork belly kakuni!" has the slug of the fixture's "Braised Pork Belly (Kakuni)".
    fake = FakeMealie()
    first = Recipe.model_validate(load("recipe.json") | {"title": "Braised pork belly kakuni!"})
    third = Recipe.model_validate(load("recipe.json") | {"description": "A different publication."})
    urls = [run(fake, recipe, cover=cover) for recipe in (first, kakuni(), third)]
    assert urls == [f"{BASE}/g/home/r/braised-pork-belly-kakuni", f"{BASE}/g/home/r/braised-pork-belly-kakuni-1",
                    f"{BASE}/g/home/r/braised-pork-belly-kakuni-2"]
    assert [(r["slug"], r["name"]) for r in fake.recipes.values()] == [
        ("braised-pork-belly-kakuni", "Braised pork belly kakuni!"),
        ("braised-pork-belly-kakuni-1", "Braised Pork Belly (Kakuni) (1)"),
        ("braised-pork-belly-kakuni-2", "Braised Pork Belly (Kakuni) (2)"),
    ]
    assert all(r["image"] == "k3y" for r in fake.recipes.values())
    assert "DELETE" not in [method for method, _ in fake.requests]


def test_long_slug_collisions_preserve_titles_and_retry_without_creating_recipes(cover):
    fake = FakeMealie()
    common = "a" * 250
    title = f"{common} first"
    other_title = f"{common} second"
    first = Recipe.model_validate(load("recipe.json") | {"title": title})
    same_title = Recipe.model_validate(load("recipe.json") | {"title": title, "description": "A different recipe."})
    different_title = Recipe.model_validate(load("recipe.json") | {"title": other_title})
    recipes = (first, same_title, different_title)
    assert mealie_slug(title) != mealie_slug(other_title)

    urls = [run(fake, recipe, cover=cover) for recipe in recipes]
    slugs = [common, f"1-{'a' * 248}", f"2-{'a' * 248}"]
    assert urls == [f"{BASE}/g/home/r/{slug}" for slug in slugs]
    assert [r["name"] for r in fake.recipes.values()] == [title, f"(1) {title}", f"(2) {other_title}"]
    assert all(r["image"] == "k3y" for r in fake.recipes.values())
    assert "DELETE" not in [method for method, _ in fake.requests]

    request_count = len(fake.requests)
    assert [run(fake, recipe, cover=cover) for recipe in recipes] == urls
    assert all(method == "GET" for method, _ in fake.requests[request_count:])
    assert len(fake.recipes) == 3


def test_failed_long_slug_rename_leaves_existing_recipe_and_can_be_retried(cover):
    fake = FakeMealie()
    common = "a" * 250
    first = Recipe.model_validate(load("recipe.json") | {"title": f"{common} first"})
    second = Recipe.model_validate(load("recipe.json") | {"title": f"{common} second"})
    first_url = run(fake, first, cover=cover)
    before = copy.deepcopy(fake.recipes)

    def transport(request):
        if request.method == "PATCH" and json.loads(request.content).get("name", "").startswith("(1) "):
            response = fake(request)
            assert response.status_code == 200 and len(fake.recipes) == 2
            raise httpx.ReadTimeout("response lost", request=request)
        return fake(request)

    with pytest.raises(MealieError, match=r"finalize the recipe.*was deleted"):
        run(transport, second, cover=cover)
    assert fake.recipes == before

    second_url = run(fake, second, cover=cover)
    assert second_url != first_url
    assert run(fake, second, cover=cover) == second_url
    assert len(fake.recipes) == 2


def test_every_patch_carries_the_full_settings_object(cover):
    bodies = []

    def record(recipe):
        bodies.append(copy.deepcopy(recipe["settings"]))

    run(FakeMealie(mutate=record), cover=cover)
    assert bodies == [SETTINGS]


def test_publishes_without_a_cover():
    fake = FakeMealie()
    url = run(fake)
    assert url == f"{BASE}/g/home/r/braised-pork-belly-kakuni"
    assert not any("/image" in path or "/media/" in path for path in fake.paths())


def test_existing_units_and_foods_are_matched_by_name_plural_abbreviation_or_alias():
    units = [
        {"id": "u-tbsp-name", "name": "TBSP", "abbreviation": "x", "aliases": []},
        {"id": "u-tablespoon", "name": "tablespoon", "abbreviation": "tbsp", "aliases": []},
        {"id": "u-gram", "name": "gram", "pluralName": "grams", "abbreviation": "g", "aliases": []},
        {"id": "u-clove", "name": "piece", "aliases": [{"name": "Clove"}]},
    ]
    foods = [{"id": "f-garlic", "name": "Garlic", "aliases": []},
             {"id": "f-onion", "name": "spring onion", "pluralName": "spring onions", "aliases": []}]
    fake = FakeMealie(units=units, foods=foods)
    run(fake)
    (stored,) = fake.recipes.values()
    by_food = {i["food"]["name"]: i["unit"] and i["unit"]["id"] for i in stored["recipeIngredient"]}
    assert by_food["pork belly"] == "u-gram"
    assert by_food["soy sauce"] == "u-tbsp-name"  # a name match beats an abbreviation match
    assert by_food["Garlic"] == "u-clove"
    assert [u["id"] for u in fake.records["units"]] == ["u-tbsp-name", "u-tablespoon", "u-gram", "u-clove"]
    assert {f["name"] for f in fake.records["foods"]} == {"Garlic", "spring onion", "pork belly", "soy sauce",
                                                          "mirin", "salt"}
    assert fake.paths("GET").count("/api/units") == 1  # the list is fetched once per publish
    assert fake.paths("GET").count("/api/foods") == 1


def test_case_variants_in_any_script_reuse_the_existing_records():
    # Mealie's names are unique only exactly: creating "CRÈME FRAÎCHE" next to "Crème fraîche" gives no 409 but a
    # duplicate food, and its queryFilter folds ASCII case only.
    units = [{"id": "u-g", "name": "G", "aliases": []}]
    foods = [{"id": "f-pork", "name": "PORK BELLY", "aliases": []},
             {"id": "f-creme", "name": "Crème fraîche", "aliases": []}]
    data = load("recipe.json")
    data["ingredients"][1]["name"] = "CRÈME FRAÎCHE"
    fake = FakeMealie(units=units, foods=foods)
    run(fake, Recipe.model_validate(data))
    (stored,) = fake.recipes.values()
    assert [i["food"]["id"] for i in stored["recipeIngredient"][:2]] == ["f-pork", "f-creme"]
    assert stored["recipeIngredient"][0]["unit"]["id"] == "u-g"
    assert [f["name"] for f in fake.records["foods"]] == [
        "PORK BELLY", "Crème fraîche", "mirin", "garlic", "salt", "spring onion"]


def test_conflict_on_create_fetches_the_list_again():
    # Another client creates "salt" after the importer fetched the foods: the create answers 409.
    fake = FakeMealie(meanwhile=[("foods", {"id": "f-salt", "name": "salt", "aliases": []})])
    run(fake)
    (stored,) = fake.recipes.values()
    assert [i["food"]["id"] for i in stored["recipeIngredient"]][4] == "f-salt"
    assert [f["name"] for f in fake.records["foods"]].count("salt") == 1
    assert fake.paths("GET").count("/api/foods") == 2


def test_conflict_without_a_listed_record_fails_before_creating_the_recipe():
    fake = FakeMealie(fail={("POST", "/api/foods"): (409, {"detail": {"message": "exists"}})})
    with pytest.raises(MealieError, match=r"food 'pork belly' as existing \(HTTP 409\)"):
        run(fake)
    assert "/api/recipes" not in fake.paths("POST")


def test_names_mealie_could_not_quote_in_a_filter_are_matched():
    data = load("recipe.json")
    data["ingredients"][0]["name"] = 'pork belly "skin-on"'
    fake = FakeMealie(foods=[{"id": "f-pork", "name": 'Pork belly "skin-on"', "aliases": []}])
    run(fake, Recipe.model_validate(data))
    (stored,) = fake.recipes.values()
    assert stored["recipeIngredient"][0]["food"]["id"] == "f-pork"


def test_fractional_quantities_are_sent_and_verified_at_mealie_precision():
    data = load("recipe.json")
    for index, quantity in ((0, 1 / 3), (1, 2 / 3), (2, 1 / 16)):  # e.g. "小さじ1/3" after validation
        data["ingredients"][index]["quantity"] = quantity
    recipe = Recipe.model_validate(data)
    ref = {"id": "x", "name": "x"}
    payload = recipe_payload(recipe, units={"g": ref, "tbsp": ref, "clove": ref},
                             foods={i.name: ref for i in recipe.ingredients})
    assert [i["quantity"] for i in payload["recipeIngredient"]] == [0.333, 0.667, 0.062, 2, None, 1]
    fake = FakeMealie()
    run(fake, recipe)
    (stored,) = fake.recipes.values()
    assert [i["quantity"] for i in stored["recipeIngredient"][:3]] == [0.333, 0.667, 0.062]


@pytest.mark.parametrize(("name", "slug"), MEALIE_SLUGS.items())
def test_tag_slugs_match_mealie_for_latin_script(name, slug):
    assert _slug(name) == slug


def test_accented_tags_match_existing_accent_variants_and_are_sent_once():
    fake = FakeMealie()
    fake.tags["jalapeno"] = {"id": "t-jalapeno", "name": "jalapeno", "slug": "jalapeno"}
    recipe = Recipe.model_validate(load("recipe.json") | {"tags": ["Jalapeño", "Café", "cafe", "Crème brûlée"]})
    run(fake, recipe)
    (stored,) = fake.recipes.values()
    assert [(t["id"], t["name"], t["slug"]) for t in stored["tags"]] == [
        ("t-jalapeno", "jalapeno", "jalapeno"),
        (fake.tags["cafe"]["id"], "Café", "cafe"),
        (fake.tags["creme-brulee"]["id"], "Crème brûlée", "creme-brulee"),
    ]


def test_missing_organize_permission_is_actionable_and_creates_nothing():
    fake = FakeMealie(can_organize=False)
    with pytest.raises(MealieError, match=r"may not create the missing unit 'g' \(HTTP 403\).*can organize"):
        run(fake)
    assert "/api/recipes" not in fake.paths("POST")


# --- rollback ---------------------------------------------------------------------------------------------------


def test_failed_image_upload_deletes_the_recipe(cover):
    fake = FakeMealie(fail={("PUT", r"/api/recipes/.*/image"): (500, {"detail": {"message": "Unknown Error"}})})
    with pytest.raises(MealieError) as raised:
        run(fake, cover=cover)
    assert str(raised.value) == (
        "Mealie returned HTTP 500 when trying to upload the cover image: Unknown Error. "
        "The half-created recipe was deleted."
    )
    assert fake.recipes == {}
    assert fake.requests[-1][0] == "DELETE"


def test_failed_patch_deletes_the_recipe_by_slug():
    body = {"detail": [{"loc": ["body", "recipeIngredient", 0, "quantity"], "msg": "Input should be a number"}]}
    fake = FakeMealie(fail={("PATCH", "/api/recipes/.*"): (422, body)})
    with pytest.raises(MealieError, match=r"HTTP 422 when trying to fill in the recipe: "
                                          r"body\.recipeIngredient\.0\.quantity: Input should be a number\. "
                                          r"The half-created recipe was deleted\."):
        run(fake)
    (deleted,) = fake.paths("DELETE")
    assert deleted.startswith("/api/recipes/recipe-importer-pending-")
    assert fake.recipes == {}


@pytest.mark.parametrize(("method", "path", "step"), [  # every publish request, in order
    ("GET", "/api/users/self", "read the importer's Mealie user"),
    ("GET", "/api/recipes", "look up completed publications"),
    ("GET", "/api/units", "list the units"),
    ("POST", "/api/units", "create the unit"),
    ("GET", "/api/foods", "list the foods"),
    ("POST", "/api/foods", "create the food"),
    ("GET", r"/api/recipes/recipe-importer-pending-.*", "find the staging recipe"),
    ("POST", "/api/recipes", "create the recipe"),
    ("PATCH", r"/api/recipes/recipe-importer-pending-.*", "fill in the recipe"),
    ("PUT", r"/api/recipes/recipe-importer-pending-.*/image", "upload the cover image"),
    ("GET", r"/api/recipes/[0-9a-f-]{36}", "read the recipe back"),
    ("GET", r"/api/media/recipes/[0-9a-f-]{36}/images/original.webp", "fetch the stored cover image"),
    ("PATCH", r"/api/recipes/[0-9a-f-]{36}", "finalize the recipe"),
])
def test_http_failure_leaves_no_partial_recipe_and_retry_publishes(method, path, step, cover):
    fake = FakeMealie(fail={(method, path): (503, {})})
    with pytest.raises(MealieError, match=rf"HTTP 503 when trying to {step}"):
        run(fake, cover=cover)
    assert fake.recipes == {}

    fake.fail.clear()
    url = run(fake, cover=cover)
    assert run(fake, cover=cover) == url
    (stored,) = fake.recipes.values()
    assert stored["image"] and stored["orgURL"] == kakuni().source.url


@pytest.mark.parametrize("reply", ["timeout", "server error", "malformed"])
def test_create_commits_before_its_reply_fails(reply, cover):
    fake = FakeMealie()

    def transport(request):
        response = fake(request)
        if request.method == "POST" and request.url.path == "/api/recipes":
            assert response.status_code == 201 and len(fake.recipes) == 1
            if reply == "timeout":
                raise httpx.ReadTimeout("response lost", request=request)
            if reply == "server error":
                return httpx.Response(500, json={})
            return httpx.Response(201, content=b"")
        return response

    with pytest.raises(MealieError, match=r"create the recipe.*The half-created recipe was deleted"):
        run(transport, cover=cover)
    assert fake.recipes == {}
    assert run(fake, cover=cover) == f"{BASE}/g/home/r/braised-pork-belly-kakuni"


def test_retry_can_find_a_bare_staging_recipe_after_an_outage(cover):
    fake = FakeMealie()
    offline = False

    def transport(request):
        nonlocal offline
        if offline:
            raise httpx.ConnectError("offline", request=request)
        response = fake(request)
        if request.method == "POST" and request.url.path == "/api/recipes":
            offline = True
            raise httpx.ReadTimeout("response lost", request=request)
        return response

    with pytest.raises(MealieError, match="rollback could not be confirmed"):
        run(transport, cover=cover)
    (pending,) = fake.recipes.values()
    assert pending["extras"] == {} and pending["recipeIngredient"] == []

    url = run(fake, cover=cover)
    (stored,) = fake.recipes.values()
    assert url.endswith("/braised-pork-belly-kakuni")
    assert stored["id"] == pending["id"] and stored["image"]
    assert fake.paths("POST").count("/api/recipes") == 1


def test_retry_after_a_lost_finalization_reply_and_failed_rollback_returns_existing_url(cover):
    fake = FakeMealie(fail={("DELETE", r"/api/recipes/.*"): (503, {})})

    def transport(request):
        response = fake(request)
        if request.method == "PATCH" and "name" in json.loads(request.content):
            assert response.status_code == 200 and len(fake.recipes) == 1
            raise httpx.ReadTimeout("response lost", request=request)
        return response

    with pytest.raises(MealieError, match="finalize the recipe.*rollback could not be confirmed"):
        run(transport, cover=cover)
    (stored,) = fake.recipes.values()
    assert stored["image"] and stored["orgURL"] == kakuni().source.url
    request_count = len(fake.requests)
    assert run(fake, cover=cover) == f"{BASE}/g/home/r/{stored['slug']}"
    assert all(method == "GET" for method, _ in fake.requests[request_count:])


def test_lost_delete_reply_leaves_nothing_for_the_retry_to_remove(cover):
    fake = FakeMealie(fail={("PUT", r"/api/recipes/.*/image"): (503, {})})

    def transport(request):
        response = fake(request)
        if request.method == "DELETE":
            assert response.status_code == 200
            raise httpx.ReadTimeout("response lost", request=request)
        return response

    with pytest.raises(MealieError, match="rollback could not be confirmed"):
        run(transport, cover=cover)
    assert fake.recipes == {}
    fake.fail.clear()
    run(fake, cover=cover)
    assert len(fake.recipes) == 1


@pytest.mark.parametrize(("field", "value", "problem"), [
    ("orgURL", None, "orgURL"),
    ("extras", {}, "extras.youtubeId"),
    ("image", "", "cover image"),
])
def test_finalization_verifies_source_and_cover(field, value, problem, cover):
    fake = FakeMealie()

    def transport(request):
        response = fake(request)
        if request.method == "PATCH" and "name" in json.loads(request.content):
            stored = next(iter(fake.recipes.values()))
            stored[field] = value
            return httpx.Response(200, json=stored)
        return response

    with pytest.raises(MealieError, match=rf"finalized recipe as sent \(.*{re.escape(problem)}"):
        run(transport, cover=cover)
    assert fake.recipes == {}


def test_rollback_of_a_same_title_import_leaves_the_existing_recipe_untouched(cover):
    fake = FakeMealie()
    url = run(fake, cover=cover)
    before = copy.deepcopy(fake.recipes)
    new = Recipe.model_validate(load("recipe.json") | {"description": "A different publication."})
    fake.fail[("PUT", r"/api/recipes/.*/image")] = (503, {})
    with pytest.raises(MealieError, match="was deleted"):
        run(fake, new, cover=cover)
    assert fake.recipes == before

    fake.fail.clear()
    assert run(fake, new, cover=cover) == f"{url}-1"
    assert fake.recipes[next(iter(before))] == next(iter(before.values()))


@pytest.mark.parametrize(("mutate", "field"), [
    (lambda r: r["settings"].update(public=True), "settings"),
    (lambda r: r["recipeIngredient"].pop(), "ingredients"),
    (lambda r: r["recipeIngredient"][1].update(quantity=30), "ingredients"),
    (lambda r: r["recipeIngredient"][1].update(title=None), "ingredients"),
    (lambda r: r["recipeInstructions"][0].update(text="Cut the pork."), "instructions"),
    (lambda r: r["tags"].pop(), "tags"),
    (lambda r: r["notes"].clear(), "notes"),
    (lambda r: r.update(name="Other"), "name"),
    (lambda r: r.update(performTimeSeconds=None), "performTimeSeconds"),
])
def test_read_back_differences_fail_and_delete_the_recipe(mutate, field):
    fake = FakeMealie(mutate=mutate)
    with pytest.raises(MealieError, match=rf"did not store the recipe as sent \({re.escape(field)}\)"):
        run(fake)
    assert fake.recipes == {}


def test_tags_matched_by_slug_to_a_differently_spelled_tag_pass_verification():
    fake = FakeMealie()
    fake.tags["japanese"] = {"id": "t1", "name": "japanese", "slug": "japanese"}
    run(fake)
    (stored,) = fake.recipes.values()
    assert [t["name"] for t in stored["tags"]] == ["japanese", "Pork"]


def test_cover_that_mealie_did_not_store_fails_verification(cover):
    fake = FakeMealie(fail={("GET", r"/api/media/.*"): (404, {})})
    with pytest.raises(MealieError, match=r"fetch the stored cover image.*was deleted"):
        run(fake, cover=cover)
    assert fake.recipes == {}


def test_cover_missing_from_the_recipe_fails_verification(cover):
    fake = FakeMealie(fail={("PUT", r"/api/recipes/.*/image"): (200, {"image": "k3y"})})  # answered, not stored
    with pytest.raises(MealieError, match=r"did not store the recipe as sent \(cover image not set\).*was deleted"):
        run(fake, cover=cover)
    assert fake.recipes == {}


def test_stored_cover_that_is_not_webp_fails_verification(cover):
    fake = FakeMealie(fail={("GET", r"/api/media/.*"): (200, {"not": "an image"})})
    with pytest.raises(MealieError, match=r"did not store the recipe as sent \(stored cover image is not WebP\)"):
        run(fake, cover=cover)
    assert fake.recipes == {}


def test_failed_delete_can_resume_the_same_recipe(cover):
    fake = FakeMealie(fail={("PUT", r"/api/recipes/.*/image"): (500, {}),
                            ("DELETE", r"/api/recipes/.*"): (500, {})})
    with pytest.raises(MealieError, match=r"rollback could not be confirmed.*retry with the same recipe and cover"):
        run(fake, cover=cover)
    (pending,) = fake.recipes.values()
    assert pending["orgURL"] is None
    assert pending["extras"] == {"importer": "recipe-importer"}
    rid = pending["id"]

    fake.fail.clear()
    assert run(fake, cover=cover) == f"{BASE}/g/home/r/braised-pork-belly-kakuni"
    (stored,) = fake.recipes.values()
    assert stored["id"] == rid and stored["image"] == "k3y"
    assert fake.paths("POST").count("/api/recipes") == 1


@pytest.mark.parametrize("error", [RuntimeError("boom"), KeyboardInterrupt()])  # a bug, or Ctrl-C mid-publish
def test_unexpected_errors_after_the_create_also_delete_the_recipe(error):
    def explode(recipe):
        raise error

    fake = FakeMealie(mutate=explode)
    with pytest.raises(type(error)) as raised:
        run(fake)
    assert raised.value.__notes__ == ["The half-created recipe was deleted."]
    assert fake.recipes == {}
    fake.mutate = None
    assert run(fake) == f"{BASE}/g/home/r/braised-pork-belly-kakuni"  # nothing left behind blocks the retry


# --- token and configuration ------------------------------------------------------------------------------------


def all_text(error):
    return "".join(traceback.format_exception(error)) + repr(error)


def test_token_never_appears_in_errors_even_when_mealie_echoes_it(cover):
    def echo(request):
        return {"detail": {"message": f"bad header {request.headers['authorization']}", "exception": TOKEN}}

    fake = FakeMealie(fail={("PUT", r"/api/recipes/.*/image"): (500, echo)})
    with pytest.raises(MealieError) as raised:
        run(fake, cover=cover)
    assert TOKEN not in all_text(raised.value)
    assert "bad header Bearer <token> <token>" in str(raised.value)


def test_publish_logs_safe_diagnostics_without_response_or_recipe_content(cover, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    signed_url = "https://media.example/?signature=secret-value"
    response_text = "transcript text echoed by server"

    def echo(request):
        return {"detail": f"{response_text} {signed_url} Authorization: {request.headers['authorization']}"}

    fake = FakeMealie(fail={("PUT", r"/api/recipes/.*/image"): (500, echo)})
    recipe = kakuni()
    with logs.file_logging(token=TOKEN), pytest.raises(MealieError):
        run(fake, recipe, cover=cover)

    text = logs.log_path().read_text()
    assert f"video_id={recipe.source.video_id} cover_bytes={len(PNG)}" in text
    assert "Mealie upload the cover image HTTP 500 elapsed_s=" in text
    assert "Mealie rollback removed the staging recipe" in text
    assert "Mealie publish failed cause=MealieError" in text
    for private in (TOKEN, "Authorization", "Bearer", signed_url, response_text, recipe.steps[0].instruction):
        assert private not in text


def test_rejected_token_is_actionable_without_showing_it():
    fake = FakeMealie(fail={("GET", "/api/users/self"): (401, {"detail": "Unauthorized"})})
    with pytest.raises(MealieError, match="rejected the API token.*RECIPE_MEALIE_TOKEN") as raised:
        run(fake)
    assert TOKEN not in all_text(raised.value)
    assert fake.paths() == ["/api/users/self"]


def test_unreachable_mealie_does_not_show_the_token(tmp_path):
    def refuse(request):
        raise httpx.ConnectError(f"refused {request.headers}", request=request)

    with pytest.raises(MealieError, match=r"Cannot reach Mealie to read the importer's Mealie user \(ConnectError\)"
                       ) as raised:
        publish(kakuni(), cover=None, config=config(work_root=tmp_path), transport=httpx.MockTransport(refuse))
    assert TOKEN not in all_text(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_missing_configuration_sends_nothing():
    fake = FakeMealie()
    with pytest.raises(ConfigError, match="RECIPE_MEALIE_TOKEN"):
        publish(kakuni(), cover=None, config=config(mealie_token=None), transport=httpx.MockTransport(fake))
    assert fake.requests == []
    assert TOKEN not in repr(config())


def test_unreadable_or_unsupported_cover_fails_before_any_request(tmp_path):
    fake = FakeMealie()
    transport = httpx.MockTransport(fake)
    with pytest.raises(MealieError, match="Cannot read the cover"):
        publish(kakuni(), cover=tmp_path / "missing.png", config=config(), transport=transport)
    for name in ("cover.jpg", "cover.webp"):  # media.write_cover() writes PNG only
        (tmp_path / name).write_bytes(b"x")
        with pytest.raises(MealieError, match="not a PNG file"):
            publish(kakuni(), cover=tmp_path / name, config=config(), transport=transport)
    assert fake.requests == []



# Duplicate check before an import


def existing(fake, url):
    return find_existing(url, config=config(), transport=httpx.MockTransport(fake))


def add_recipe(fake, slug, org_url, **fields):
    fake.recipes[slug] = {"id": str(uuid.uuid4()), "slug": slug, "name": slug, "orgURL": org_url, "extras": {}} | fields


def test_find_existing_returns_only_exact_source_matches():
    fake = FakeMealie()
    url = kakuni().source.url
    assert existing(fake, url) == []
    published = run(fake)
    add_recipe(fake, "typed-by-hand", url)  # not made by the importer: still the same video
    add_recipe(fake, "other-case", url.swapcase())  # Mealie's filter matches it; YouTube IDs are case-sensitive
    add_recipe(fake, "recipe-importer-pending-abc", None)  # a staging recipe has no source yet
    fake.requests.clear()
    assert existing(fake, url) == [published, f"{BASE}/g/home/r/typed-by-hand"]
    assert {method for method, _ in fake.requests} == {"GET"}


def test_find_existing_skips_a_recipe_deleted_since_listing():
    fake = FakeMealie()
    url = kakuni().source.url
    add_recipe(fake, "gone", url, id="0d6c1b9e-0000-4000-8000-000000000000")
    fake.fail = {("GET", "/api/recipes/0d6c1b9e-0000-4000-8000-000000000000"): (404, {})}
    assert existing(fake, url) == []


@pytest.mark.parametrize("fail, message", [
    ({("GET", "/api/recipes"): (500, {"detail": f"boom {TOKEN}"})},
     "Mealie returned HTTP 500 when trying to look up existing recipes: boom <token>."),
    ({("GET", "/api/users/self"): (401, {})}, "Mealie rejected the API token (HTTP 401)"),
    ({("GET", "/api/recipes"): (200, {"items": "not a list"})},
     "Mealie returned an invalid list when trying to look up existing recipes."),
])
def test_find_existing_raises_instead_of_reporting_nothing(fail, message):
    with pytest.raises(MealieError) as caught:
        existing(FakeMealie(fail=fail), kakuni().source.url)
    assert str(caught.value).startswith(message)
    assert TOKEN not in str(caught.value)


def test_find_existing_when_mealie_is_unreachable():
    def unreachable(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(MealieError, match=r"Cannot reach Mealie to read the importer's Mealie user \(ConnectError\)"):
        find_existing(kakuni().source.url, config=config(), transport=httpx.MockTransport(unreachable))



# Mealie storage of the importer's recipes (recipe storage)


def storage(fake):
    return stored_images(config(), transport=httpx.MockTransport(fake))


def test_stored_images_counts_the_image_files_of_the_importers_recipes(cover):
    fake = FakeMealie()
    assert storage(fake) == []
    with_cover = run(fake, cover=cover)
    without_cover = run(fake, toast_recipe())
    youtube = "https://www.youtube.com/watch?v=AbCdEfGhI_0"
    add_recipe(fake, "typed-by-hand", youtube, image="k3y")  # a YouTube source, but not the importer's
    add_recipe(fake, "other-source", "https://example.com/recipe", extras={"importer": IMPORTER}, image="k3y")
    add_recipe(fake, "recipe-importer-pending-abc", None, extras={"importer": IMPORTER})  # staging
    fake.requests.clear()
    assert storage(fake) == [
        StoredRecipe(kakuni().title, with_cover, sum(len(image) for image in STORED_IMAGES.values())),
        StoredRecipe(toast_recipe().title, without_cover, 0),  # no cover: Mealie has no image files
    ]
    assert {method for method, _ in fake.requests} == {"GET"}
    assert ("GET", "/api/recipes/typed-by-hand") not in fake.requests  # listed items are read by id
    assert not any("other-source" in path or "pending" in path for _, path in fake.requests)


def test_stored_images_counts_the_step_pictures_too(cover, tmp_path):
    fake = FakeMealie()
    pictures = {}
    for number, data in STEP_PICTURES.items():
        pictures[number] = tmp_path / f"step-{number}.webp"
        pictures[number].write_bytes(data)
    url = run(fake, cover=cover, step_images=pictures)
    covers = sum(len(image) for image in STORED_IMAGES.values())
    assert storage(fake) == [StoredRecipe(kakuni().title, url, covers + sum(map(len, STEP_PICTURES.values())))]


def test_stored_images_skips_a_recipe_deleted_since_listing():
    fake = FakeMealie()
    add_recipe(fake, "gone", "https://www.youtube.com/watch?v=AbCdEfGhI_0", id="0d6c1b9e-0000-4000-8000-0000000000aa",
               extras={"importer": IMPORTER})
    fake.fail = {("GET", "/api/recipes/0d6c1b9e-0000-4000-8000-0000000000aa"): (404, {})}
    assert storage(fake) == []


@pytest.mark.parametrize("fail, message", [
    ({("GET", "/api/recipes"): (500, {"detail": f"boom {TOKEN}"})},
     "Mealie returned HTTP 500 when trying to read the stored recipes: boom <token>."),
    ({("GET", "/api/media/recipes/.*"): (500, {})},
     "Mealie returned HTTP 500 when trying to read the stored image sizes"),
    ({("GET", "/api/recipes/[0-9a-f-]+"): (403, {})}, "The Mealie user may not read the stored recipes (HTTP 403)"),
    ({("GET", "/api/users/self"): (401, {})}, "Mealie rejected the API token (HTTP 401)"),
])
def test_stored_images_errors(cover, fail, message):
    fake = FakeMealie()
    run(fake, cover=cover)
    fake.fail = fail
    with pytest.raises(MealieError) as caught:
        storage(fake)
    assert str(caught.value).startswith(message)
    assert TOKEN not in str(caught.value)


# Mealie's version and the token's user for recipe doctor


def test_server_version_is_read_without_the_token():
    fake = FakeMealie(version=" v3.31.0 ")
    assert server_version(config(), transport=httpx.MockTransport(fake)) == "v3.31.0"
    assert fake.requests == [("GET", "/api/app/about")]


@pytest.mark.parametrize("fail, message", [
    ({("GET", "/api/app/about"): (200, {"production": True})}, "Mealie returned no version in /api/app/about"),
    ({("GET", "/api/app/about"): (502, {"detail": "Bad gateway"})},
     "Mealie returned HTTP 502 when trying to read Mealie's version: Bad gateway."),
])
def test_server_version_errors(fail, message):
    with pytest.raises(MealieError) as caught:
        server_version(config(), transport=httpx.MockTransport(FakeMealie(fail=fail)))
    assert str(caught.value).startswith(message)


@pytest.mark.parametrize(("admin", "can_organize"), [(False, True), (True, False)])
def test_importer_user_reads_only_the_users_own_record(admin, can_organize):
    fake = FakeMealie(admin=admin, can_organize=can_organize)
    user = importer_user(config(), transport=httpx.MockTransport(fake))
    assert user == ImporterUser("home", admin=admin, can_organize=can_organize)
    assert fake.requests == [("GET", "/api/users/self")]


@pytest.mark.parametrize("fail, message", [
    ({("GET", "/api/users/self"): (401, {"detail": f"bad {TOKEN}"})}, "Mealie rejected the API token (HTTP 401)"),
    ({("GET", "/api/users/self"): (200, {"admin": False})}, "Mealie returned no group for the importer's user"),
])
def test_importer_user_errors_never_show_the_token(fail, message):
    with pytest.raises(MealieError) as caught:
        importer_user(config(), transport=httpx.MockTransport(FakeMealie(fail=fail)))
    assert str(caught.value).startswith(message)
    assert TOKEN not in all_text(caught.value)


def test_importer_user_needs_the_mealie_settings():
    with pytest.raises(ConfigError, match="RECIPE_MEALIE_URL, RECIPE_MEALIE_TOKEN"):
        importer_user(config(mealie_url=None, mealie_token=None))


# Step pictures (recipe-i8j.6)


@pytest.fixture
def step_images(tmp_path):
    paths = {}
    for number, data in STEP_PICTURES.items():
        paths[number] = tmp_path / f"step-{number}.webp"
        paths[number].write_bytes(data)
    return paths


def picture(recipe_id, number, file_name=None):
    file_name = file_name or f"step-{number}.webp"
    return f'\n\n<img src="/api/media/recipes/{recipe_id}/assets/{file_name}" width="100%" alt="Step {number}">'


def test_step_pictures_are_uploaded_embedded_and_verified(cover, step_images):
    fake = FakeMealie()
    url = run(fake, cover=cover, step_images=step_images)
    (stored,) = fake.recipes.values()
    assert stored["assets"] == [
        {"name": "Step 1", "icon": "mdi-image", "fileName": "step-1.webp"},
        {"name": "Step 3", "icon": "mdi-image", "fileName": "step-3.webp"},
    ]
    assert {key[1]: data for key, data in fake.asset_files.items()} == {
        "step-1.webp": STEP_PICTURES[1], "step-3.webp": STEP_PICTURES[3],
    }
    reference = FakeMealie()  # the same recipe without step pictures
    run(reference, cover=cover)
    (text_only,) = reference.recipes.values()
    plain = [step["text"] for step in text_only["recipeInstructions"]]
    assert [step["text"] for step in stored["recipeInstructions"]] == [
        plain[0] + picture(stored["id"], 1), plain[1], plain[2] + picture(stored["id"], 3), plain[3],
    ]
    uploads = [path for method, path in fake.requests if method == "POST" and path.endswith("/assets")]
    assert len(uploads) == 2 and all(re.fullmatch(r"/api/recipes/recipe-importer-pending-[0-9a-f]+/assets", path)
                                     for path in uploads)
    assert [path for method, path in fake.requests if "/assets/" in path] == [
        f"/api/media/recipes/{stored['id']}/assets/step-{number}.webp" for number in (1, 3)
    ]
    fake.requests.clear()
    assert run(fake, cover=cover, step_images=step_images) == url  # the same input: only lookups, no upload
    assert {method for method, _ in fake.requests} == {"GET"}
    assert len(fake.asset_files) == 2


def test_step_pictures_are_part_of_the_publication(cover, step_images):
    fake = FakeMealie()
    with_pictures = run(fake, cover=cover, step_images=step_images)
    without = run(fake, cover=cover)
    assert without != with_pictures  # a different publication: the text-only recipe is published too
    assert [len(recipe["assets"]) for recipe in fake.recipes.values()] == [2, 0]


def test_a_resumed_stage_keeps_no_earlier_step_picture(cover, step_images):
    fake = FakeMealie(fail={
        ("GET", r"/api/media/recipes/.*/assets/step-3\.webp"): (503, {}),
        ("DELETE", r"/api/recipes/.*"): (503, {}),
    })
    with pytest.raises(MealieError, match=r"fetch the stored step pictures.*rollback could not be confirmed"):
        run(fake, cover=cover, step_images=step_images)
    (stage,) = fake.recipes.values()
    assert len(stage["assets"]) == 2 and len(fake.asset_files) == 2

    fake.fail.clear()
    fake.requests.clear()
    run(fake, cover=cover, step_images=step_images)
    assert ("POST", "/api/recipes") not in fake.requests  # resumed
    (stored,) = fake.recipes.values()
    assert stored["id"] == stage["id"]
    assert [asset["fileName"] for asset in stored["assets"]] == ["step-1.webp", "step-3.webp"]
    assert sorted(key[1] for key in fake.asset_files) == ["step-1.webp", "step-3.webp"]  # no duplicates


@pytest.mark.parametrize(("method", "path", "step"), [
    ("POST", r"/api/recipes/recipe-importer-pending-.*/assets", "upload the step pictures"),
    ("GET", r"/api/media/recipes/[0-9a-f-]{36}/assets/step-1\.webp", "fetch the stored step pictures"),
])
def test_a_failed_step_picture_request_rolls_back_and_retry_publishes(cover, step_images, method, path, step):
    fake = FakeMealie(fail={(method, path): (503, {})})
    with pytest.raises(MealieError, match=rf"HTTP 503 when trying to {step}.*The half-created recipe was deleted"):
        run(fake, cover=cover, step_images=step_images)
    assert fake.recipes == {} and fake.asset_files == {}
    fake.fail.clear()
    run(fake, cover=cover, step_images=step_images)
    (stored,) = fake.recipes.values()
    assert len(stored["assets"]) == 2 and len(fake.asset_files) == 2


def test_a_failed_picture_patch_rolls_back(cover, step_images):
    fake = FakeMealie()

    def transport(request):
        if request.method == "PATCH" and json.loads(request.content).get("assets"):
            return httpx.Response(503, json={})
        return fake(request)

    with pytest.raises(MealieError, match="add the step pictures to the recipe.*The half-created recipe was deleted"):
        run(transport, cover=cover, step_images=step_images)
    assert fake.recipes == {} and fake.asset_files == {}


def test_a_picture_stored_differently_is_not_published(cover, step_images):
    def damage(recipe):
        for key in [key for key in fake.asset_files if key == (recipe["id"], "step-3.webp")]:
            fake.asset_files[key] = WEBP + b"recompressed"

    fake = FakeMealie(mutate=damage)
    with pytest.raises(MealieError, match=r"did not store the recipe as sent \(step 3 picture\)"):
        run(fake, cover=cover, step_images=step_images)
    assert fake.recipes == {} and fake.asset_files == {}


@pytest.mark.parametrize("file_name", ['x.webp" onerror="alert(1)', "../step-1.webp", "step-1.png", None])
def test_only_a_plain_file_name_from_mealie_reaches_the_step_html(cover, step_images, file_name):
    fake = FakeMealie()

    def transport(request):
        response = fake(request)
        if request.method == "POST" and request.url.path.endswith("/assets"):
            return httpx.Response(200, json=response.json() | {"fileName": file_name})
        return response

    with pytest.raises(MealieError, match="no usable file name for a step picture"):
        run(transport, cover=cover, step_images=step_images)
    assert fake.recipes == {}


@pytest.mark.parametrize(("pictures", "message"), [
    ({5: WEBP}, "a step the recipe does not have"),
    ({0: WEBP}, "a step the recipe does not have"),
    ({1: PNG}, "is not WebP"),
])
def test_unusable_step_pictures_are_refused_before_any_request(tmp_path, cover, pictures, message):
    paths = {}
    for number, data in pictures.items():
        paths[number] = tmp_path / f"picture-{number}"
        paths[number].write_bytes(data)
    fake = FakeMealie()
    with pytest.raises(MealieError, match=message):
        run(fake, cover=cover, step_images=paths)
    assert fake.requests == []
