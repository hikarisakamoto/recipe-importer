"""Publish one validated recipe and its cover to Mealie, then check what Mealie stored (docs/ARCHITECTURE.md §3 step 9).

Requests, in order (Mealie v3.31, docs/FINDINGS.md §4):

1. ``GET /api/users/self``: checks the token and gives the group slug for the recipe URL.
2. Units and foods: the group's full list of each kind is fetched once and matched here by name, plural name,
   abbreviation or alias (case-insensitive in any script); missing ones are created. Mealie's ``queryFilter`` is not
   used: its ``=`` folds ASCII case only and cannot quote ``"``, and names are unique only exactly, so creating
   "crème" next to "Crème" makes a duplicate instead of a 409. A 409 means a record of exactly that name appeared
   since the list was fetched: the list is fetched again. Creating records needs the Mealie user permission "can
   organize". For a clearly named dish, fetch the category catalog and reuse a matching category if possible.
3. Create or resume a recipe with a staging name derived from the exact recipe and cover. PATCH the contents
   and complete private ``settings`` without the source lookup fields.
4. Upload the cover by staging slug. With step pictures, upload each as a recipe asset by staging slug (the first
   staging PATCH empties the asset list, so a resumed stage keeps no earlier upload), then PATCH the steps with an
   ``<img>`` of each asset and the exact asset list. Verify the recipe, the stored cover and every stored picture.
5. PATCH the final title, source fields and completion key together, by UUID. Return Mealie's final slug.

On failure, roll the staging recipe back when possible. A retry can find it even if the create reply was lost
or rollback failed. An already completed publication of the same input returns its existing URL.

``find_existing()`` is the CLI's duplicate check before an import (docs/ARCHITECTURE.md §3 step 2): the recipes
whose ``orgURL`` is exactly the canonical video URL. Staging recipes have no ``orgURL``, so it never finds one.
``stored_images()`` reports the image storage of the importer's recipes (``recipe storage``). For ``recipe doctor``,
``server_version()`` reads Mealie's version (``GET /api/app/about``, without the token) and ``importer_user()`` the
token's user (``GET /api/users/self`` only). These only read.

The token lives only in the HTTP client's ``Authorization`` header (httpx masks it in ``repr``). It is never logged and
never part of an error message: error text taken from a response is redacted as well.
"""

from __future__ import annotations

import fcntl
import hashlib
import logging
import math
import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any

import httpx

from .categories import CATEGORY_PATH, classify, filing_category
from .config import Config
from .recipe import Ingredient, Recipe, section_titles, timestamp_link

IMPORTER = "recipe-importer"  # extras.importer on every recipe the importer publishes
PUBLICATION_KEY = "publicationKey"  # extras field set only after verification
# Sent complete on every PATCH (see the module docstring). The importer's recipes are private. Their only assets are
# the step pictures, shown in the steps, so the recipe page's asset list would only repeat them.
SETTINGS = {
    "public": False,
    "showNutrition": False,
    "showAssets": False,
    "landscapeView": False,
    "disableComments": False,
    "locked": False,
}
SOURCE_NOTE = "Source"
WARNINGS_NOTE = "Import warnings"
TRANSCRIPT_LABELS = {
    "manual-subtitles": "YouTube subtitles",
    "whisper": "whisper.cpp transcript",
    "asr-captions": "YouTube automatic captions",
    "none": "none",
}
# Lookup fields in order of preference: a name match beats a plural, abbreviation or alias match.
UNIT_FIELDS = ("name", "pluralName", "abbreviation", "pluralAbbreviation", "aliases.name")
FOOD_FIELDS = ("name", "pluralName", "aliases.name")
# Mealie rounds float ingredient quantities to this many decimals (INGREDIENT_QTY_PRECISION in v3.31): 1/3 is stored
# as 0.333, 1/16 as 0.062. Quantities are sent and compared rounded the same way.
QUANTITY_DECIMALS = 3
# What Mealie keeps of a recipe's image: the upload is re-encoded to these three WebP files (docs/FINDINGS.md §4).
IMAGE_FILES = ("original.webp", "min-original.webp", "tiny-original.webp")
# v3.31.0 fixed 21 security advisories (deployment/README.md); the publisher was verified on v3.31 only (FINDINGS §4).
MINIMUM_VERSION = (3, 31, 0)
VERIFIED_VERSION = (3, 31)
_YOUTUBE_SOURCE = re.compile(r"https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}")  # the canonical orgURL

_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
_LOG = logging.getLogger(__name__)


class MealieError(Exception):
    """Publishing failed. The message says what failed and what to do; it never contains the token."""


def publish(
    recipe: Recipe,
    *,
    cover: Path | None,
    config: Config,
    step_images: Mapping[int, Path] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Publish ``recipe`` with an optional cover image, verify it, and return its URL as Mealie's UI shows it.

    ``cover`` is the PNG from ``media.write_cover()``, or None for no cover. ``step_images`` maps step numbers
    (from 1) to the WebP pictures from ``media.write_step_images()``; Mealie stores them as uploaded.
    Raises MealieError; rollback is best effort, and the same input can be retried safely.
    """
    config.require("mealie_url", "mealie_token")
    image = _read_cover(cover) if cover is not None else None
    pictures = {number: _read_step_image(path) for number, path in sorted((step_images or {}).items())}
    if any(not 1 <= number <= len(recipe.steps) for number in pictures):
        raise MealieError("A step picture belongs to a step the recipe does not have.")
    with _client(config, transport) as client:
        # All local imports sharing a work root must finish or roll back before another can resume their stage.
        # Lock the directory itself so there is no lock file to retain or clean up.
        try:
            config.work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock_fd = os.open(config.work_root, os.O_RDONLY | os.O_DIRECTORY)
        except OSError as error:
            raise MealieError(f"Cannot open the work root for publishing: {error}.") from None
        started = monotonic()
        _LOG.info("Mealie publish started video_id=%s cover_bytes=%d step_images=%d step_image_bytes=%d",
                  recipe.source.video_id, len(image or b""), len(pictures), sum(map(len, pictures.values())))
        try:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            except OSError as error:
                raise MealieError(f"Cannot lock the work root for publishing: {error}.") from None
            url = _Publisher(client).publish(recipe, image, pictures, base_url=config.mealie_url)
            _LOG.info("Mealie publish succeeded elapsed_s=%.3f", monotonic() - started)
            return url
        except (Exception, KeyboardInterrupt) as error:
            _LOG.info("Mealie publish failed cause=%s elapsed_s=%.3f", type(error).__name__, monotonic() - started)
            raise
        finally:
            os.close(lock_fd)


def find_existing(url: str, *, config: Config, transport: httpx.BaseTransport | None = None) -> list[str]:
    """The links of the recipes in Mealie whose source URL (``orgURL``) is exactly ``url``, the canonical watch URL.

    Any such recipe counts, also one the importer did not make. Raises MealieError, so a failed lookup is never
    mistaken for "not there".
    """
    config.require("mealie_url", "mealie_token")
    with _client(config, transport) as client:
        publisher = _Publisher(client)
        group = publisher.group()
        found = publisher.with_source(url, what="look up existing recipes")
    return [f"{config.mealie_url}/g/{group}/r/{_text(stored, 'slug')}" for stored in found]


@dataclass(frozen=True)
class StoredRecipe:
    name: str
    url: str  # as Mealie's UI shows it
    image_bytes: int  # the cover's stored WebP files and the recipe's assets (step pictures); 0 without either


def stored_images(config: Config, *, transport: httpx.BaseTransport | None = None) -> list[StoredRecipe]:
    """The importer's recipes in Mealie with the bytes of their stored images, in Mealie's list order.

    The importer's recipes are those with a canonical YouTube ``orgURL`` and ``extras.importer``; staging recipes
    have neither. The cover's image files and the recipe's assets (the step pictures) are read (GET) to count their
    bytes; a missing one counts 0. Recipe rows in Mealie's database are not included: the API does not tell their
    size. Raises MealieError.
    """
    config.require("mealie_url", "mealie_token")
    what = "read the stored recipes"
    with _client(config, transport) as client:
        publisher = _Publisher(client)
        group = publisher.group()
        found = []
        for item in publisher.list_recipes({"perPage": -1}, what=what):
            url = item.get("orgURL")
            if not isinstance(url, str) or not _YOUTUBE_SOURCE.fullmatch(url):
                continue
            stored = publisher.full(item, what=what)
            extras = stored.get("extras") if stored is not None else None
            if stored is None or stored.get("orgURL") != url or not isinstance(extras, dict) or (
                    extras.get("importer") != IMPORTER):
                continue
            recipe_id = _text(stored, "id")
            files = [f"images/{name}" for name in IMAGE_FILES] + [
                f"assets/{asset['fileName']}" for asset in stored.get("assets") or []
                if isinstance(asset, dict) and isinstance(asset.get("fileName"), str)
                and re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9]+", asset["fileName"])
            ]
            size = sum(publisher.media_size(recipe_id, path) for path in files)
            name = stored.get("name") if isinstance(stored.get("name"), str) else ""
            found.append(StoredRecipe(name, f"{config.mealie_url}/g/{group}/r/{_text(stored, 'slug')}", size))
    return found


@dataclass(frozen=True)
class ImporterUser:
    group: str  # the group slug in recipe links
    admin: bool
    can_organize: bool  # "Can organize group data": needed to create units and foods


def server_version(config: Config, *, transport: httpx.BaseTransport | None = None) -> str:
    """Mealie's version as ``GET /api/app/about`` reports it; the token is not sent. Raises MealieError."""
    config.require("mealie_url")
    what = "read Mealie's version"
    with httpx.Client(
        base_url=config.mealie_url, headers={"Accept": "application/json"}, timeout=_TIMEOUT, transport=transport,
        verify=config.tls_verify(),
    ) as client:
        version = _object(_Publisher(client).request("GET", "/api/app/about", what=what), what).get("version")
    if not isinstance(version, str) or not version.strip():
        raise MealieError("Mealie returned no version in /api/app/about; check RECIPE_MEALIE_URL.")
    return version.strip()


def importer_user(
    config: Config, *, transport: httpx.BaseTransport | None = None, timeout: float | httpx.Timeout = _TIMEOUT,
) -> ImporterUser:
    """The Mealie user of the token, read with ``GET /api/users/self`` and nothing else. Raises MealieError."""
    config.require("mealie_url", "mealie_token")
    with _client(config, transport, timeout=timeout) as client:
        user = _Publisher(client).user(log_level=logging.DEBUG)
    return ImporterUser(_group(user), user.get("admin") is True, user.get("canOrganize") is True)


def _client(
    config: Config, transport: httpx.BaseTransport | None, *, timeout: float | httpx.Timeout = _TIMEOUT,
) -> httpx.Client:
    return httpx.Client(
        base_url=config.mealie_url,
        headers={"Authorization": f"Bearer {config.mealie_token}", "Accept": "application/json"},
        timeout=timeout,
        transport=transport,
        verify=config.tls_verify(),
    )


def recipe_payload(
    recipe: Recipe, *, units: Mapping[str, Mapping[str, str]], foods: Mapping[str, Mapping[str, str]]
) -> dict[str, Any]:
    """The PATCH body for ``recipe`` (mapping: docs/ARCHITECTURE.md §4).

    ``units`` and ``foods`` map ``name_key()`` of every unit and ingredient name to the Mealie record's
    ``{"id", "name"}``. Mealie links the record by id; it requires the name but does not apply it.
    """
    video_id = recipe.source.video_id
    ingredients = [
        {
            "title": title,
            "quantity": _quantity(ingredient.quantity),
            "unit": dict(units[name_key(unit)]) if (unit := _unit(ingredient)) else None,
            "food": dict(foods[name_key(ingredient.name)]),
            "note": _note(ingredient),
            "originalText": ingredient.original_text,
        }
        for ingredient, title in zip(recipe.ingredients, section_titles(recipe.ingredients), strict=True)
    ]
    instructions = [
        {"text": step.instruction.strip() if step.timestamp_seconds is None
         else f"{step.instruction.strip()} {timestamp_link(video_id, step.timestamp_seconds)}"}
        for step in recipe.steps
    ]
    payload: dict[str, Any] = {
        "orgURL": recipe.source.url,
        "extras": {"importer": IMPORTER, "youtubeId": video_id},
        "recipeIngredient": ingredients,
        "recipeInstructions": instructions,
        "tags": [{"name": tag} for tag in _unique_tags(recipe.tags)],
        "notes": _notes(recipe),
        "settings": dict(SETTINGS),
    }
    if recipe.description is not None:
        payload["description"] = recipe.description
    if recipe.servings is not None:
        payload["recipeServings"] = recipe.servings
    prep, cook = recipe.prep_time_minutes, recipe.cook_time_minutes
    if prep is not None:
        payload["prepTimeSeconds"] = prep * 60
    if cook is not None:
        payload["performTimeSeconds"] = cook * 60  # Mealie's UI calls it "Cook Time"
    if prep is not None and cook is not None:
        payload["totalTimeSeconds"] = (prep + cook) * 60
    return payload


def name_key(name: str) -> str:
    """How unit and food names are compared: case-insensitive, surrounding spaces ignored."""
    return name.strip().casefold()


class _Publisher:
    def __init__(self, client: httpx.Client) -> None:
        self.client = client
        self.records: dict[str, dict[str, dict[str, str]]] = {"units": {}, "foods": {}}  # name_key -> reference
        self.listed: dict[str, list[dict[str, Any]]] = {}  # the group's units and foods, fetched once

    def group(self) -> str:
        """The group slug of the importer's user, for recipe links; also checks the token."""
        return _group(self.user())

    def user(self, *, log_level: int = logging.INFO) -> dict[str, Any]:
        what = "read the importer's Mealie user"
        return _object(self.request("GET", "/api/users/self", what=what, log_level=log_level), what)

    def publish(self, recipe: Recipe, image: bytes | None, pictures: Mapping[int, bytes], *, base_url: str) -> str:
        group = self.group()
        key = hashlib.sha256(recipe.model_dump_json().encode())
        key.update(b"\0")
        key.update(image or b"")
        for number, data in sorted(pictures.items()):  # none: the key of a publication without step pictures
            key.update(f"\0step {number}\0".encode())
            key.update(data)
        publication_key = key.hexdigest()
        stage = f"{IMPORTER}-pending-{publication_key}"
        if completed := self.completed(recipe.source.url, publication_key):
            _LOG.info("Mealie reused completed publication")
            return f"{base_url}/g/{group}/r/{completed}"

        # Resolve shared records before making a new recipe.
        for ingredient in recipe.ingredients:
            if unit := _unit(ingredient):
                self.resolve("units", unit, UNIT_FIELDS)
            self.resolve("foods", ingredient.name, FOOD_FIELDS)
        payload = recipe_payload(recipe, units=self.records["units"], foods=self.records["foods"])
        if category := classify(recipe.title):
            if filing := filing_category(category, self.fetch(CATEGORY_PATH)):
                payload["recipeCategory"] = [filing]
        completion = {
            "orgURL": payload["orgURL"],
            "extras": payload["extras"] | {PUBLICATION_KEY: publication_key},
        }
        # Keep the source lookup fields off the staging record so the CLI's duplicate check never finds it.
        staged_payload = payload | {"orgURL": None, "extras": {"importer": IMPORTER}}

        pending = self.pending(stage)
        if pending is not None:
            _LOG.info("Mealie resuming staging recipe")
        ref = _text(pending, "id") if pending is not None else None
        try:
            if ref is None:
                slug = _json(self.request("POST", "/api/recipes", json={"name": stage}, expect=(201,),
                                          what="create the recipe"), "create the recipe")
                if slug != stage:
                    if isinstance(slug, str) and re.fullmatch(rf"{stage}-[1-9][0-9]*", slug):
                        ref = slug
                    raise MealieError("Mealie did not return the expected staging slug for the new recipe.")
                ref = stage
            # With step pictures, empty the asset list first: a resumed stage may hold an earlier attempt's uploads.
            stored = _object(self.request("PATCH", f"/api/recipes/{ref}",
                                          json=staged_payload | ({"assets": []} if pictures else {}),
                                          what="fill in the recipe"), "fill in the recipe")
            stored_id = _text(stored, "id")
            if stored.get("slug") != stage or (ref != stage and ref != stored_id):
                raise MealieError("Mealie returned a different recipe after updating the staging recipe.")
            ref = stored_id
            if pictures:
                payload = self.add_step_pictures(stage, ref, payload, pictures)
                staged_payload = payload | {"orgURL": None, "extras": {"importer": IMPORTER}}
                self.request("PATCH", f"/api/recipes/{ref}", json=staged_payload,
                             what="add the step pictures to the recipe")
            image_key = None
            if image is not None:
                uploaded = _object(self.request(
                    "PUT", f"/api/recipes/{stage}/image", files={"image": ("cover.png", image, "image/png")},
                    data={"extension": "png"}, what="upload the cover image",
                ), "upload the cover image")
                image_key = uploaded.get("image")
            stored = _object(self.request("GET", f"/api/recipes/{ref}", what="read the recipe back"),
                             "read the recipe back")
            problems = differences(staged_payload, stored, title=stage)
            if stored.get("id") != ref or stored.get("slug") != stage:
                problems.append("staging recipe identity")
            elif image is not None:
                problems += self.cover_problems(stored, image_key)
            if pictures and not problems:
                problems += self.picture_problems(ref, staged_payload["assets"], pictures)
            if problems:
                raise MealieError(
                    f"Mealie did not store the recipe as sent ({', '.join(problems)}); check the Mealie version "
                    "(v3.31 expected) and its log."
                )
            slug = self.finish(ref, recipe.title.strip(), payload | completion, stored.get("image"))
        except (Exception, KeyboardInterrupt) as error:
            cleanup = self.rollback(ref, stage)
            if isinstance(error, MealieError):
                raise MealieError(f"{error} {cleanup}") from None
            error.add_note(cleanup)
            raise
        return f"{base_url}/g/{group}/r/{slug}"

    def completed(self, url: str, key: str) -> str | None:
        for stored in self.with_source(url, what="look up completed publications"):
            extras = stored.get("extras")
            if isinstance(extras, dict) and extras.get("importer") == IMPORTER and extras.get(PUBLICATION_KEY) == key:
                return _text(stored, "slug")
        return None

    def with_source(self, url: str, *, what: str) -> list[dict[str, Any]]:
        """The full records of the recipes whose ``orgURL`` is exactly ``url``, in Mealie's list order."""
        found = []
        for item in self.list_recipes({"perPage": -1, "queryFilter": f'orgURL = "{url}"'}, what=what):
            if item.get("orgURL") != url:
                continue  # Mealie's query filter compares case-insensitively; YouTube IDs are case-sensitive.
            stored = self.full(item, what=what)
            if stored is not None and stored.get("orgURL") == url:
                found.append(stored)
        return found

    def list_recipes(self, params: Mapping[str, Any], *, what: str) -> list[dict[str, Any]]:
        items = _object(self.request("GET", "/api/recipes", params=params, what=what), what).get("items")
        if not isinstance(items, list):
            raise MealieError(f"Mealie returned an invalid list when trying to {what}.")
        return [item for item in items if isinstance(item, dict)]

    def full(self, item: Mapping[str, Any], *, what: str) -> dict[str, Any] | None:
        """The full record of a listed recipe (list items may omit fields such as extras); None if deleted since."""
        response = self.request("GET", f"/api/recipes/{_text(item, 'id')}", what=what, expect=(200, 404))
        return None if response.status_code == 404 else _object(response, what)

    def media_size(self, recipe_id: str, path: str) -> int:
        """Bytes of one stored media file of the recipe, e.g. ``images/original.webp``; 0 if Mealie has none."""
        response = self.request("GET", f"/api/media/recipes/{recipe_id}/{path}", expect=(200, 404),
                                what="read the stored image sizes")
        return 0 if response.status_code == 404 else len(response.content)

    def pending(self, stage: str) -> dict[str, Any] | None:
        what = "find the staging recipe"
        response = self.request("GET", f"/api/recipes/{stage}", what=what, expect=(200, 404))
        if response.status_code == 404:
            return None
        stored = _object(response, what)
        if (stored.get("name") != stage or stored.get("slug") != stage or stored.get("orgURL")
                or stored.get("extras") not in ({}, {"importer": IMPORTER})):
            raise MealieError(f"Mealie's staging slug {stage!r} is occupied by a different recipe.")
        return stored

    def finish(self, ref: str, title: str, payload: dict[str, Any], image_key: Any) -> str:
        what = "finalize the recipe"
        completion = {"orgURL": payload["orgURL"], "extras": payload["extras"]}
        # PATCH truncates the entire slug to 250 characters, which can remove a trailing disambiguator.
        # Prefer Mealie's usual suffix, then put the number first so it survives without shortening the title.
        for attempt in range(100):
            if attempt == 0:
                name = title
            elif attempt <= 10:
                name = f"{title} ({attempt})"
            else:
                name = f"({attempt - 10}) {title}"
            response = self.request("PATCH", f"/api/recipes/{ref}",
                                    json={"name": name} | completion,
                                    what=what, expect=(200, 400))
            if response.status_code == 400:
                detail = _detail(response)
                if detail == "Recipe already exists":
                    continue
                raise MealieError(self.redact(f"Mealie returned HTTP 400 when trying to {what}: {detail}."))
            stored = _object(response, what)
            problems = differences(payload, stored, title=name)
            if stored.get("id") != ref:
                problems.append("id")
            if stored.get("image") != image_key:
                problems.append("cover image")
            if problems:
                raise MealieError(f"Mealie did not store the finalized recipe as sent ({', '.join(problems)}).")
            return _text(stored, "slug")
        raise MealieError("Mealie could not assign a free slug to the recipe after 100 title variants.")

    def resolve(self, kind: str, name: str, fields: Sequence[str]) -> dict[str, str]:
        """``{"id", "name"}`` of the unit or food called ``name``; created when missing."""
        key = name_key(name)
        if key in self.records[kind]:
            return self.records[kind][key]
        if kind not in self.listed:
            self.listed[kind] = self.fetch(kind)
        found = _best_match(self.listed[kind], key, fields)
        if found is None:
            singular = kind.removesuffix("s")
            response = self.request("POST", f"/api/{kind}", json={"name": name.strip()}, expect=(201, 403, 409),
                                     what=f"create the {singular}", subject=name.strip())
            if response.status_code == 403:
                raise MealieError(
                    f"The Mealie user may not create the missing {singular} {name.strip()!r} (HTTP 403): give the "
                    "importer's user the permission to organize group data (\"can organize\") in Mealie's user "
                    "settings, or create the record there."
                )
            if response.status_code == 201:
                created = _object(response, f"create the {singular}")
                found = _reference(created)
                self.listed[kind].append(created)
            else:
                # 409: a record of exactly this name was created since the list was fetched.
                self.listed[kind] = self.fetch(kind)
                found = _best_match(self.listed[kind], key, fields)
                if found is None:
                    raise MealieError(
                        f"Mealie reports the {singular} {name.strip()!r} as existing (HTTP 409) but no {singular} of "
                        f"that name is listed; check the {kind} in Mealie's data management."
                    )
        self.records[kind][key] = found
        return found

    def fetch(self, kind: str) -> list[dict[str, Any]]:
        """Every record of a group catalog."""
        what = f"list the {kind}"
        items = _object(self.request("GET", f"/api/{kind}", params={"perPage": -1}, what=what), what).get("items")
        if not isinstance(items, list):
            raise MealieError(f"Mealie returned an invalid list when trying to {what}.")
        return [item for item in items if isinstance(item, dict)]

    def add_step_pictures(
        self, stage: str, recipe_id: str, payload: dict[str, Any], pictures: Mapping[int, bytes],
    ) -> dict[str, Any]:
        """Upload the step pictures to the staging recipe; return ``payload`` with them in its steps and assets."""
        if not re.fullmatch(r"[0-9A-Za-z-]+", recipe_id):
            raise MealieError("Mealie returned an unexpected recipe id.")
        what = "upload the step pictures"
        assets, instructions = [], [dict(step) for step in payload["recipeInstructions"]]
        for number, data in sorted(pictures.items()):
            name = f"Step {number}"
            uploaded = _object(self.request(
                "POST", f"/api/recipes/{stage}/assets", data={"name": name, "icon": "mdi-image", "extension": "webp"},
                files={"file": (f"step-{number}.webp", data, "image/webp")}, what=what,
            ), what)
            file_name = uploaded.get("fileName")
            # Mealie chooses the name; it goes into HTML, so accept only a plain file name.
            if not isinstance(file_name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.webp", file_name):
                raise MealieError("Mealie returned no usable file name for a step picture.")
            assets.append({"name": name, "icon": "mdi-image", "fileName": file_name})
            step = instructions[number - 1]
            step["text"] = (f'{step["text"]}\n\n<img src="/api/media/recipes/{recipe_id}/assets/{file_name}" '
                            f'width="100%" alt="{name}">')
        return payload | {"recipeInstructions": instructions, "assets": assets}

    def picture_problems(
        self, recipe_id: str, assets: Sequence[Mapping[str, str]], pictures: Mapping[int, bytes],
    ) -> list[str]:
        problems = []
        for asset, (number, data) in zip(assets, sorted(pictures.items()), strict=True):
            response = self.request("GET", f"/api/media/recipes/{recipe_id}/assets/{asset['fileName']}",
                                    what="fetch the stored step pictures", expect=(200, 404))
            if response.status_code != 200 or response.content != data:
                problems.append(f"step {number} picture")
        return problems

    def cover_problems(self, stored: Mapping[str, Any], image_key: Any) -> list[str]:
        if not stored.get("image") or stored.get("image") != image_key:
            return ["cover image not set"]
        path = f"/api/media/recipes/{stored['id']}/images/original.webp"
        response = self.request("GET", path, what="fetch the stored cover image")
        if response.content[:4] != b"RIFF" or response.content[8:12] != b"WEBP":
            return ["stored cover image is not WebP"]
        return []

    def rollback(self, ref: str | None, stage: str) -> str:
        """Best-effort rollback, including a create whose response was lost."""
        try:
            if ref is None:
                pending = self.pending(stage)
                if pending is None:
                    _LOG.info("Mealie rollback found no staging recipe")
                    return "No staging recipe found; retry with the same recipe and cover."
                ref = _text(pending, "id")
            self.request("DELETE", f"/api/recipes/{ref}", what="delete the half-created recipe", expect=(200, 404))
        except MealieError as error:
            _LOG.info("Mealie rollback could not be confirmed")
            return f"Mealie rollback could not be confirmed ({error}); retry with the same recipe and cover."
        _LOG.info("Mealie rollback removed the staging recipe")
        return "The half-created recipe was deleted."

    def request(self, method: str, path: str, *, what: str, expect: Sequence[int] = (200,),
                subject: str | None = None, log_level: int = logging.INFO, **kwargs: Any) -> httpx.Response:
        # A unit or food name can help the user resolve a CLI error, but is recipe content and stays out of logs.
        action = what if subject is None else f"{what} {subject!r}"
        started = monotonic()
        try:
            response = self.client.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            _LOG.log(log_level, "Mealie %s failed cause=%s elapsed_s=%.3f", what, type(error).__name__,
                     monotonic() - started)
            raise MealieError(
                f"Cannot reach Mealie to {action} ({type(error).__name__}); check RECIPE_MEALIE_URL and that Mealie runs."
            ) from None
        _LOG.log(log_level, "Mealie %s HTTP %d elapsed_s=%.3f", what, response.status_code, monotonic() - started)
        if response.status_code in expect:
            return response
        status = response.status_code
        if status == 401:
            message = (f"Mealie rejected the API token (HTTP 401) when trying to {action}; create a new token for the "
                       "importer's user and set RECIPE_MEALIE_TOKEN.")
        elif status == 403:
            message = f"The Mealie user may not {action} (HTTP 403); check the importer user's permissions in Mealie."
        else:
            message = f"Mealie returned HTTP {status} when trying to {action}: {_detail(response)}."
        raise MealieError(self.redact(message))

    def redact(self, text: str) -> str:
        token = self.client.headers.get("authorization", "").removeprefix("Bearer ").strip()
        return text.replace(token, "<token>") if token else text


def differences(sent: Mapping[str, Any], stored: Mapping[str, Any], *, title: str) -> list[str]:
    """Names of the fields where ``stored`` (Mealie's read-back) differs from the PATCH body ``sent``."""
    problems = []

    def check(label: str, expected: Any, actual: Any) -> None:
        if expected != actual:
            problems.append(label)

    check("name", title, stored.get("name"))
    for key in ("description", "orgURL", "recipeServings", "prepTimeSeconds", "performTimeSeconds",
                "totalTimeSeconds"):
        if key in sent:
            check(key, sent[key], stored.get(key))
    extras = stored.get("extras") if isinstance(stored.get("extras"), dict) else {}
    for key, value in sent["extras"].items():
        check(f"extras.{key}", value, extras.get(key))
    check("ingredients", _ingredient_rows(sent["recipeIngredient"]), _ingredient_rows(stored.get("recipeIngredient")))
    check("instructions", _texts(sent["recipeInstructions"], "text"), _texts(stored.get("recipeInstructions"), "text"))
    check("notes", _pairs(sent["notes"]), _pairs(stored.get("notes")))
    if "assets" in sent:
        check("step pictures", [(asset["name"], asset["fileName"]) for asset in sent["assets"]],
              [(asset.get("name"), asset.get("fileName")) for asset in stored.get("assets") or []
               if isinstance(asset, dict)])
    settings = stored.get("settings") if isinstance(stored.get("settings"), dict) else {}
    check("settings", sent["settings"], {key: settings.get(key) for key in sent["settings"]})
    tags = [tag for tag in stored.get("tags") or [] if isinstance(tag, dict)]
    names = [tag["name"] for tag in sent["tags"]]
    if len(tags) != len(names) or not all(any(_same_tag(name, tag) for tag in tags) for name in names):
        problems.append("tags")
    if "recipeCategory" in sent:
        (expected,) = sent["recipeCategory"]
        categories = stored.get("recipeCategory")
        if not (isinstance(categories, list) and len(categories) == 1 and isinstance(categories[0], dict)
                and name_key(str(categories[0].get("name"))) == name_key(expected["name"])
                and ("id" not in expected or categories[0].get("id") == expected["id"])):
            problems.append("category")
    return problems


def _read_step_image(path: Path) -> bytes:
    try:
        data = path.read_bytes()
    except OSError as error:
        raise MealieError(f"Cannot read the step picture {path.name}: {error.strerror}.") from None
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise MealieError(f"The step picture {path.name} is not WebP; write it with media.write_step_images().")
    return data


def _read_cover(cover: Path) -> bytes:
    if cover.suffix.lower() != ".png":
        raise MealieError(f"The cover {cover.name} is not a PNG file; write it with media.write_cover().")
    try:
        data = cover.read_bytes()
    except OSError as error:
        raise MealieError(f"Cannot read the cover {cover}: {type(error).__name__}.") from None
    if not data:
        raise MealieError(f"The cover {cover} is empty; write it again before publishing.")
    return data


def _unit(ingredient: Ingredient) -> str | None:
    return (ingredient.unit or "").strip() or None


def _note(ingredient: Ingredient) -> str:
    # Mealie has no optional flag (docs/ARCHITECTURE.md §4).
    note = (ingredient.notes or "").strip()
    if ingredient.optional:
        return f"optional, {note}" if note else "optional"
    return note


def _notes(recipe: Recipe) -> list[dict[str, str]]:
    source, provenance = recipe.source, recipe.provenance
    transcript = TRANSCRIPT_LABELS[provenance.transcript]
    if provenance.transcript != "none" and provenance.transcript_language:
        transcript += f" ({provenance.transcript_language})"
    lines = [f"Channel: {source.channel}"] if source.channel else []
    lines += [f"Video: {source.url}", f"Transcript: {transcript}"]
    if comments := provenance.creator_comments:
        excerpt = "; excerpted" if comments.excerpted else ""
        lines.append(f"Creator comments supplied: {comments.count} ({comments.pinned} pinned{excerpt})")
    notes = [{"title": SOURCE_NOTE, "text": "\n".join(f"- {line}" for line in lines)}]
    if recipe.warnings:
        notes.append({"title": WARNINGS_NOTE, "text": "\n".join(f"- {warning}" for warning in recipe.warnings)})
    return notes


def _quantity(value: Any) -> Any:
    return round(value, QUANTITY_DECIMALS) if isinstance(value, (int, float)) and math.isfinite(value) else value


# Latin letters without a Unicode decomposition, spelled as text-unidecode spells them (Mealie's python-slugify).
_LATIN_LETTERS = str.maketrans({"ß": "ss", "æ": "ae", "ø": "o", "œ": "oe", "đ": "d", "ð": "d", "ł": "l", "þ": "th",
                                "ı": "i", "ŋ": "ng"})


def _slug(name: str) -> str:
    """Mealie's tag slug (python-slugify) for Latin script: "Jalapeño" -> "jalapeno", "Straße" -> "strasse".

    Mealie matches a tag by name, then by this slug, before creating one. Other scripts are transliterated by Mealie
    (text-unidecode) but dropped here, so their tags are matched by name only.
    """
    text = "".join(char for char in unicodedata.normalize("NFKD", name) if not unicodedata.combining(char))
    text = re.sub(r"(?<=\d),(?=\d)", "", text.lower().translate(_LATIN_LETTERS))  # "1,000" -> "1000"
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def _unique_tags(tags: Sequence[str]) -> list[str]:
    # Two tags with one slug in a single PATCH would make Mealie create the same tag twice.
    seen: set[str] = set()
    unique = []
    for tag in (tag.strip() for tag in tags):
        key = _slug(tag) or tag.casefold()
        if tag and key not in seen:
            seen.add(key)
            unique.append(tag)
    return unique


def _same_tag(name: str, tag: Mapping[str, Any]) -> bool:
    # A tag sent by name may match an existing tag with the same slug but a different spelling.
    stored = tag.get("name")
    return (isinstance(stored, str) and stored.casefold() == name.casefold()) or tag.get("slug") == _slug(name)


def _best_match(items: Sequence[Mapping[str, Any]], key: str, fields: Sequence[str]) -> dict[str, str] | None:
    """``{"id", "name"}`` of the record matching ``key`` in the earliest of ``fields`` (a name beats an alias)."""
    for field in fields:
        for item in items:
            if key in _field_names(item, field):
                return _reference(item)
    return None


def _field_names(item: Mapping[str, Any], field: str) -> set[str]:
    if field == "aliases.name":
        values = [alias.get("name") for alias in item.get("aliases") or [] if isinstance(alias, dict)]
    else:
        values = [item.get(field)]
    return {name_key(value) for value in values if isinstance(value, str)}


def _reference(record: Mapping[str, Any]) -> dict[str, str]:
    return {"id": _text(record, "id"), "name": _text(record, "name")}


def _id(value: Any) -> Any:
    return value.get("id") if isinstance(value, dict) else None


def _ingredient_rows(ingredients: Any) -> list[tuple[Any, ...]]:
    return [
        (item.get("title") or None, _quantity(item.get("quantity")), _id(item.get("unit")), _id(item.get("food")),
         item.get("note") or "", item.get("originalText") or None)
        for item in ingredients or []
        if isinstance(item, dict)
    ]


def _texts(items: Any, key: str) -> list[Any]:
    return [item.get(key) for item in items or [] if isinstance(item, dict)]


def _pairs(notes: Any) -> list[tuple[Any, Any]]:
    return [(note.get("title"), note.get("text")) for note in notes or [] if isinstance(note, dict)]


def _group(user: Mapping[str, Any]) -> str:
    group = user.get("groupSlug")
    if not isinstance(group, str) or not group:
        raise MealieError("Mealie returned no group for the importer's user; check the user in Mealie.")
    return group


def _json(response: httpx.Response, what: str) -> Any:
    try:
        return response.json()
    except ValueError:
        raise MealieError(
            f"Mealie returned a response that is not JSON when trying to {what}; check that RECIPE_MEALIE_URL points "
            "at Mealie."
        ) from None


def _object(response: httpx.Response, what: str) -> dict[str, Any]:
    data = _json(response, what)
    if not isinstance(data, dict):
        raise MealieError(f"Mealie returned an unexpected response when trying to {what}.")
    return data


def _text(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise MealieError(f"Mealie returned no {key}; check the Mealie version (v3.31 expected).")
    return value


def _detail(response: httpx.Response) -> str:
    """A short description of Mealie's error body: ``{"detail": {"message"}}``, a 422 list, or a string."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, dict):
        text = " ".join(str(detail[key]) for key in ("message", "exception") if detail.get(key))
    elif isinstance(detail, list):
        text = "; ".join(
            f"{'.'.join(map(str, item.get('loc', [])))}: {item.get('msg')}" for item in detail[:3]
            if isinstance(item, dict)
        )
    elif isinstance(detail, str):
        text = detail
    else:
        text = ""
    text = " ".join(text.split())
    return text[:300] if text else "no details"
