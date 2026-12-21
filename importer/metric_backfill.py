"""Operator-only metric backfill for completed private imports on Mealie 3.31.0."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import tarfile
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

import httpx

from importer import mealie, metric
from importer.config import ConfigError, load_config
from importer.recipe import Ingredient, timestamp_link, youtube_url

VERSION = "3.31.0"
FORMAT = 3
MEASURE_FIELDS = ("quantity", "unit")
LISTS = ("recipeIngredient", "recipeInstructions")
SHA = re.compile(r"[0-9a-f]{64}")
ASSET = re.compile(r"[A-Za-z0-9_-]+\.webp")
TARGETS = {"g": "gram", "mL": "milliliter"}
# Exact symbols and English names, including the pinned Mealie seed catalog.
TARGET_LABELS = {
    "g": {"g", "gram", "grams"},
    "mL": {"ml", "milliliter", "milliliters", "millilitre", "millilitres"},
}
WORD_AMOUNTS = {"half a": "0.5", "one": "1", "two": "2", "three": "3", "four": "4"}
REVIEWED_CELSIUS = re.compile(r"(?:at least )?[1-9]\d{0,2}(?:\.\d)? °C(?: at the thickest point)?")
SOURCE_STANDARDS = {
    "lb": ("pound", 1), "oz wt": ("ounce", 1), "kg": ("kilogram", 1), "mg": ("gram", .001),
    "g": ("gram", 1), "ml": ("milliliter", 1), "cl": ("milliliter", 10), "dl": ("milliliter", 100),
    "l": ("liter", 1), "us fl oz": ("fluid_ounce", 1),
    # Pinned Mealie's inferred catalog metadata is accepted for identity only.
    # It never supplies the capacity of a recipe's cup or spoon.
    "cup": ("cup", 1), "tbsp": ("fluid_ounce", .5), "tsp": ("fluid_ounce", 1 / 6),
}


class BackfillError(Exception):
    """An operator-visible stop; messages contain no recipe content or credentials."""


def _require(condition, reason):
    if not condition:
        raise BackfillError(reason)


def _uuid(value):
    if not isinstance(value, str):
        return False
    try:
        identifier = UUID(value)
    except ValueError:
        return False
    return identifier.version == 4 and str(identifier) == value


def _time(value):
    result = datetime.fromisoformat(value)
    _require(result.tzinfo is not None, "missing timestamp timezone")
    return result


def _document(response):
    result = response.json()
    _require(isinstance(result, dict), "unexpected Mealie response")
    return result


def _request(api, method, path, *, statuses=(200,), **kwargs):
    response = api.request(method, path, **kwargs)
    _require(response.status_code in statuses, f"Mealie {method} failed (HTTP {response.status_code})")
    return response


def _target(api):
    version = _document(_request(api, "GET", "/api/app/about")).get("version")
    _require(version in {VERSION, f"v{VERSION}"}, "requires Mealie 3.31.0")
    user = _document(_request(api, "GET", "/api/users/self"))
    _require(user.get("admin") is False and all(_uuid(user.get(key)) for key in ("id", "groupId", "householdId")),
             "requires the dedicated non-admin importer account")
    return {"server": str(api.base_url), "version": VERSION,
            "userId": user["id"], "groupId": user["groupId"], "householdId": user["householdId"]}


def _inventory(api, kind):
    data = _document(_request(api, "GET", f"/api/{kind}", params={"perPage": -1}))
    items = data.get("items")
    _require(isinstance(items, list) and all(isinstance(item, dict) for item in items)
             and isinstance(data.get("total"), int) and data["total"] == len(items),
             "incomplete Mealie inventory")
    ids = {item.get("id") for item in items}
    _require(len(ids) == len(items) and all(_uuid(identifier) for identifier in ids),
             "ambiguous Mealie inventory")
    return items


def _read_recipe(api, identifier, *, missing=False):
    _require(_uuid(identifier), "invalid recipe UUID")
    response = _request(api, "GET", f"/api/recipes/{identifier}", statuses=(200, 404) if missing else (200,))
    if response.status_code == 404:
        return None
    recipe = _document(response)
    _require(recipe.get("id") == identifier, "Mealie returned a different recipe")
    return recipe


def _references(rows, key):
    ids = [row[key] for row in rows]
    _require(all(_uuid(identifier) for identifier in ids) and len(ids) == len(set(ids)),
             "missing or duplicate child references")
    return set(ids)


def _eligible(recipe, target, *, historical=True):
    extras = recipe["extras"]
    video = extras["youtubeId"]
    _require(all(recipe[key] == target[key] for key in ("userId", "groupId", "householdId"))
             and extras["importer"] == mealie.IMPORTER and SHA.fullmatch(extras[mealie.PUBLICATION_KEY])
             and recipe["orgURL"] == youtube_url(video)
             and recipe["name"] and recipe["slug"] and not recipe["slug"].startswith(f"{mealie.IMPORTER}-pending-"),
             "not a confirmed completed import")
    settings = recipe["settings"]
    _require(settings["public"] is False and settings["locked"] is False, "public or locked")
    source_notes = [note["text"] for note in recipe["notes"] if note["title"] == mealie.SOURCE_NOTE]
    _require(len(source_notes) == 1 and f"- Video: {recipe['orgURL']}" in source_notes[0].splitlines(),
             "missing or inconsistent source note")
    created, saved, updated = (_time(recipe[key]) for key in ("createdAt", "dateUpdated", "updatedAt"))
    _require(created <= saved <= updated, "inconsistent edit timestamps")
    if historical:
        _require(saved - created <= timedelta(seconds=30), "possible edit since publication")
    ingredients = _references(recipe["recipeIngredient"], "referenceId")
    notes = _references(recipe["notes"], "referenceId")
    _references(recipe["recipeInstructions"], "id")
    for step in recipe["recipeInstructions"]:
        for field, targets in (("ingredientReferences", ingredients), ("noteReferences", notes)):
            _require(_references(step[field], "referenceId") <= targets, "dangling step association")


def _unit_names(unit):
    fields = [unit.get(key) for key in ("name", "pluralName", "abbreviation", "pluralAbbreviation")]
    fields += [alias["name"] for alias in unit["aliases"]]
    return {mealie.name_key(name) for name in fields if name}


def _target_unit(units, name):
    labels = TARGET_LABELS[name]
    standard = (TARGETS[name], 1)
    matches = [unit for unit in units if labels & _unit_names(unit)
               or (unit["standardUnit"], unit["standardQuantity"]) == standard]
    if not matches:
        return None, "missing"
    if len(matches) != 1:
        return None, "ambiguous"
    unit = matches[0]
    if (mealie.name_key(unit["name"]) not in labels or not _unit_names(unit) <= labels
            or (unit["standardUnit"], unit["standardQuantity"]) not in {(None, None), standard}):
        return None, "incompatible"
    # Catalog and nested DTOs share the same fields, except for catalog scope.
    return {key: value for key, value in unit.items() if key != "groupId"}, None


def _ingredient_evidence(original, source_unit, food):
    """Translate exact word evidence; never fall back to another number on a mixed line."""
    words = "|".join(WORD_AMOUNTS)
    names = "|".join(re.escape(name) for name in (food["name"], food.get("pluralName")) if name)
    aliases = metric._FIXED[source_unit][1]
    phrase = rf"(?P<amount>{words})\s+(?:{aliases})"
    if names and (match := re.fullmatch(rf"\s*{phrase}\s+(?:of\s+)?(?:{names})\s*\.?\s*", original, re.I)):
        # This is temporary evidence for the released normalizer; the stored quote stays exact.
        return WORD_AMOUNTS[match["amount"].lower()] + original[match.end("amount"):]
    if re.search(rf"\b(?:{words}|half|five|six|seven|eight|nine|ten|quarter|a|an)\s+(?:{aliases})(?!\w)",
                 original, re.I):
        return ""
    return original


def _hold(reason, **details):
    return None, {"reason": reason, **details}


def _quoted_liquid(original, measures, selected, name):
    if (len(measures) != 2 or measures[0] is not selected or measures[1].unit != "ml"
            or original[:selected.match.start()].strip()):
        return False
    for first, _, pair, end in metric._pairs(original, measures):
        if first is selected:
            return (pair["name"].strip().casefold().removeprefix("of ") == name.casefold()
                    and not original[end:].strip(" .")
                    or not pair["name"].strip() and re.fullmatch(
                        rf"\s+(?:of\s+)?{re.escape(name)}\.?\s*", original[end:], re.I) is not None)
    if capacity := metric._PER_MEASURE.match(original[selected.match.end():]):
        return re.fullmatch(rf"\s+(?:of\s+)?{re.escape(name)}\.?\s*",
                            original[selected.match.end() + capacity.end():], re.I) is not None
    return False


def _ingredient_change(row, units):
    food = row["food"]
    liquid = food is not None and metric._LIQUID.fullmatch(food["name"].strip())
    volume_hold = _hold("quantified liquid has no evidenced mL")
    if row["unit"] is None:
        return volume_hold if liquid and row["quantity"] else (None, None)
    name = row["unit"]["name"]
    source_unit = metric._unit(name)
    if liquid and source_unit in metric._MASS:
        return volume_hold
    if source_unit in {"g", "ml"}:
        return None, None
    if not (source_unit in metric._FIXED or liquid and source_unit in metric._CUP_SPOON):
        if liquid and row["quantity"]:
            return volume_hold
        return _hold("unit is not an unambiguous fixed measure")
    source = row["unit"]
    catalog_matches = [unit for unit in units if mealie.name_key(name) in _unit_names(unit)]
    declared = source["standardUnit"], source["standardQuantity"]
    if (len(catalog_matches) != 1
            or {key: value for key, value in catalog_matches[0].items() if key != "groupId"} != source
             or any((metric._unit(label) != source_unit or metric._region(label) is not None)
                    and (source_unit, label) != ("cup", "c")
                    for label in _unit_names(source))
            or declared != (None, None) and declared != SOURCE_STANDARDS.get(source_unit)):
        return _hold("source unit catalog needs review")
    quantity, original = row["quantity"], row["originalText"]
    if (not row["food"] or row["referencedRecipe"] is not None or not isinstance(original, str)
            or type(quantity) not in (int, float) or not math.isfinite(quantity) or quantity <= 0):
        return _hold("missing structured ingredient evidence")
    evidence = _ingredient_evidence(original, source_unit, food) if source_unit in metric._FIXED else original
    measures = metric._measurements(evidence)
    matches = [measure for measure in measures if measure.unit == source_unit and measure.amount == quantity]
    capacity_measure = source_unit in metric._CUP_SPOON
    if (len(matches) != 1 or matches[0].match["upper"] or matches[0].qualifier
            or re.search(r"[;|]|\b(?:or|ou)\b", original, re.I)
            or not capacity_measure and (len(measures) != 1 or "=" in original)):
        return _hold("missing or ambiguous original amount")
    # Notes are preserved verbatim. Keep rows with a separate measurement, range, or qualifier for review.
    note = row["note"] or ""
    if ((evidence != original and note.strip()) or re.search(r"\d|[~≈¼-¾⅐-⅞]", note)
            or metric._PREPARATION.search(note) or metric._LIMIT.search(note)):
        return _hold("ingredient note needs review")
    ingredient = Ingredient.model_validate(
        {"name": row["food"]["name"], "quantity": quantity, "unit": name, "notes": row["note"],
         "section": row["title"], "optional": False, "originalText": evidence}, by_name=True,
    )
    converted, _, warnings, _ = metric.normalize_measurements([ingredient], [], [evidence])
    result = converted[0]
    if capacity_measure:
        # The original quote already retains the cup/spoon. PATCH cannot add a
        # note for rounding, bounds, or a conventional estimate.
        if (warnings or result.unit != "mL" or not _quoted_liquid(original, measures, matches[0], food["name"])
                or result.notes not in {ingredient.notes, metric._add_note(ingredient.notes, matches[0].text)}
                or metric._LIMIT.search(original[:matches[0].match.start()])):
            return volume_hold
    elif warnings or result.notes != ingredient.notes or result.unit not in TARGETS:
        return _hold("no lossless fixed ingredient conversion")
    if (result.quantity, result.unit) == (quantity, name):
        return None, None
    new_quantity = mealie._quantity(result.quantity)
    if not new_quantity:
        return _hold("quantity below Mealie precision")
    unit, problem = _target_unit(units, result.unit)
    if unit is None:
        return _hold(f"{problem} existing metric unit", targetUnit=result.unit, targetProblem=problem)
    return {"quantity": new_quantity, "unit": unit}, None


def _step_body(text, recipe):
    # Slice off only the publisher's exact suffixes; protect every byte of links and images.
    body = text
    for asset in recipe["assets"]:
        suffix = (f'\n\n<img src="/api/media/recipes/{recipe["id"]}/assets/{asset["fileName"]}" '
                  f'width="100%" alt="{asset["name"]}">')
        if body.endswith(suffix):
            body = body.removesuffix(suffix)
            break
    if link := re.search(r" \[▶ [0-9:]+\]\(https://www\.youtube\.com/watch\?v=[\w-]+&t=([0-9]+)s\)$", body):
        suffix = " " + timestamp_link(recipe["extras"]["youtubeId"], int(link[1]))
        if body.endswith(suffix):
            body = body.removesuffix(suffix)
    return body


def _step_change(text, recipe, replacement):
    if text is None:
        _require(replacement is None, "reviewed step has no text")
        return None, []
    body = _step_body(text, recipe)
    if re.search(r"[\n\r<>`\\\[\]_*&]|://", body):
        _require(replacement is None, "reviewed step contains unrecognized markup")
        converted, holds = body, [{"reason": "step markup needs review"}]
    else:
        converted, warnings = metric._instruction(body, [], [], [], historical=True)
        holds = [{"reason": warning, **({"diagnostic": "liquidVolume"} if warning.startswith("liquid volume:") else {})}
                 for warning in warnings]
    unresolved = [measure for measure in metric._measurements(converted) if measure.unit == "°F"]
    if replacement is not None:
        before, after = replacement["before"], replacement["after"]
        matches = [measure for measure in unresolved if measure.text == before and measure.match["unit"] != "F"]
        _require(len(matches) == 1 and body.count(before) == 1,
                 "reviewed Fahrenheit text is missing, ambiguous or already converted")
        match = matches[0].match
        converted = converted[:match.start()] + after + converted[match.end():]
        unresolved.remove(matches[0])
    holds.extend({"reason": "explicit Fahrenheit temperature needs review", "diagnostic": "fahrenheit",
                  "measurement": measure.text} for measure in unresolved)
    return (converted + text[len(body):] if converted != body else None), holds


def _step_replacement(value):
    _require(isinstance(value, dict) and set(value) == {"uuid", "step", "before", "after"}
             and _uuid(value["uuid"]) and type(value["step"]) is int and value["step"] > 0
             and isinstance(value["before"], str) and value["before"]
             and isinstance(value["after"], str) and REVIEWED_CELSIUS.fullmatch(value["after"]),
             "invalid reviewed step replacement")
    return value


def _changes(recipe, units, replacement=None):
    if replacement is not None:
        _step_replacement(replacement)
        _require(replacement["uuid"] == recipe["id"] and replacement["step"] <= len(recipe["recipeInstructions"]),
                 "reviewed step UUID or index does not match recipe")
    changes, held = [], []
    for key in LISTS:
        for index, row in enumerate(recipe[key]):
            if key == "recipeIngredient":
                after, hold = _ingredient_change(row, units)
                holds = [hold] if hold else []
                before = {field: row[field] for field in MEASURE_FIELDS}
            else:
                exception = replacement if replacement and replacement["step"] == index + 1 else None
                text, holds = _step_change(row["text"], recipe, exception)
                after = {"text": text} if text is not None else None
                before = {"text": row["text"]}
            if after is not None:
                changes.append({"field": key, "index": index, "before": before, "after": after})
            for hold in holds:
                hold.update(field=key, index=index)
                if key == "recipeIngredient":
                    reference = row["referenceId"]
                    if row["quantity"] and row["food"] and metric._LIQUID.fullmatch(row["food"]["name"].strip()):
                        hold["diagnostic"] = "liquidVolume"
                    hold.update(referenceId=reference, quantity=row["quantity"], unit=row["unit"],
                                food=row["food"], originalText=row["originalText"], note=row["note"],
                                relatedStepIndexes=[
                        position for position, step in enumerate(recipe["recipeInstructions"])
                        if any(ref["referenceId"] == reference for ref in step["ingredientReferences"])
                    ])
                else:
                    hold.update(stepId=row["id"], text=row["text"])
                held.append(hold)
    return changes, held


def _media(api, recipe):
    files = [asset["fileName"] for asset in recipe["assets"]]
    _require(all(ASSET.fullmatch(name) for name in files) and len(files) == len(set(files)),
             "unrecognized or duplicate asset")
    found = {}
    for path in [*(f"images/{name}" for name in mealie.IMAGE_FILES), *(f"assets/{name}" for name in files)]:
        stem = f"/api/media/recipes/{recipe['id']}"
        response = _request(api, "GET", f"{stem}/{path}", statuses=(200, 404))
        required = path.startswith("assets/") or bool(recipe["image"])
        _require((response.status_code == 200 and bool(response.content)) if required else response.status_code == 404,
                 "inconsistent or missing managed media")
        if required:
            found[path] = hashlib.sha256(response.content).hexdigest()
    return found


def preview(api, replacement=None):
    """Return a private inventory; every request, including media probes, is GET."""
    target = _target(api)
    units = _inventory(api, "units")
    items = _inventory(api, "recipes")
    duplicates = Counter(item.get("orgURL") for item in items)
    rows = []
    counts = Counter(listed=len(items))
    if replacement is not None:
        _step_replacement(replacement)
        items = [item for item in items if item["id"] == replacement["uuid"]]
    for item in items:
        # Completion is never inferred from the list view. It just selects canonical source URLs to inspect.
        if not re.fullmatch(r"https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}", item.get("orgURL") or ""):
            continue
        recipe = _read_recipe(api, item["id"], missing=True)
        if recipe is None or recipe.get("orgURL") != item["orgURL"]:
            counts["inventoryDrift"] += 1
            continue
        extras = recipe.get("extras")
        if not isinstance(extras, dict) or extras.get("importer") != mealie.IMPORTER:
            continue
        try:
            _eligible(recipe, target)
            _require(duplicates[recipe["orgURL"]] == 1, "duplicate source URL")
            changes, held = _changes(recipe, units, replacement)
        except BackfillError as exc:
            if replacement is not None:
                raise
            rows.append({"id": recipe["id"], "status": "held", "reason": str(exc)})
            continue
        except (KeyError, TypeError, ValueError, AttributeError):
            rows.append({"id": recipe["id"], "status": "held", "reason": "missing or invalid recipe evidence"})
            continue
        row = {"id": recipe["id"], "status": "review" if changes else "unchanged", "held": held}
        if changes:
            row.update(before=recipe, changes=changes, media=_media(api, recipe))
        rows.append(row)
    counts.update(row["status"] for row in rows)
    holds = [hold for row in rows for hold in row.get("held", [])]
    target_holds = {name: dict(Counter(hold["targetProblem"] for hold in holds if hold.get("targetUnit") == name))
                    for name in TARGETS}
    _require(replacement is None or len(rows) == 1 and rows[0]["status"] == "review",
             "reviewed step UUID has no eligible proposal")
    diagnostics = {name: sum(hold.get("diagnostic") == name for hold in holds)
                   for name in ("fahrenheit", "liquidVolume")}
    return {"format": FORMAT, "target": target, "stepReplacement": replacement,
            "counts": dict(counts) | {"targetUnitHolds": target_holds, "unresolved": diagnostics},
            "recipes": rows}


def _backup_media(archive, digest, identifier):
    """Verify a fresh backup and read only this UUID's managed media; never extract the archive."""
    stamp = re.fullmatch(r"mealie-(\d{8}T\d{6}Z)\.tar\.gz", archive.name)
    _require(stamp is not None, "expected a timestamped backup.sh archive")
    when = datetime.strptime(stamp[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    _require(timedelta(0) <= datetime.now(timezone.utc) - when <= timedelta(hours=1),
             "backup must be less than one hour old")
    found = {}
    database = False
    prefix = f"data/recipes/{identifier}/"
    with archive.open("rb") as stream:
        _require(SHA.fullmatch(digest) and hashlib.file_digest(stream, "sha256").hexdigest() == digest,
                 "backup SHA-256 mismatch")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r|gz") as backup:
            for entry in backup:
                path = entry.name.removeprefix("./")
                _require(not path.startswith("/") and ".." not in path.split("/"), "invalid backup member path")
                if path == "data/mealie.db":
                    _require(not database and entry.isfile() and entry.size > 0, "invalid backup database member")
                    database = True
                if not path.startswith(prefix):
                    continue
                relative = path.removeprefix(prefix)
                if relative in {"", "assets", "images"}:
                    _require(entry.isdir(), "unexpected backup media directory")
                    continue
                if not (relative.startswith("assets/") or relative in {f"images/{p}" for p in mealie.IMAGE_FILES}):
                    continue
                _require(entry.isfile() and relative not in found, "unexpected or duplicate backup media entry")
                with backup.extractfile(entry) as media:
                    found[relative] = hashlib.file_digest(media, "sha256").hexdigest()
    _require(database, "backup does not contain Mealie's SQLite database")
    return found


def _planned(before, changes, *, undo=False):
    """Construct the narrow PATCH from trusted, re-derived changes. Lists replace wholesale."""
    expected = deepcopy(before)
    for change in changes:
        expected[change["field"]][change["index"]].update(change["before" if undo else "after"])
    patch = {key: deepcopy(expected[key]) for key in LISTS if any(change["field"] == key for change in changes)}
    for change in changes:
        if change["field"] == "recipeIngredient":
            patch["recipeIngredient"][change["index"]].pop("display")
    return patch, expected


def _verify(before, expected, after, changes, target):
    _eligible(after, target, historical=False)
    comparison = deepcopy(after)
    for timestamp in ("updatedAt", "dateUpdated"):
        _require(_time(after[timestamp]) > _time(before[timestamp]), "expected Mealie save timestamp did not advance")
        comparison[timestamp] = expected[timestamp]
    _require(not _references(after["recipeInstructions"], "id") & _references(before["recipeInstructions"], "id"),
             "unexpected instruction ID behavior")
    for step, original in zip(comparison["recipeInstructions"], expected["recipeInstructions"], strict=True):
        step["id"] = original["id"]
    # Display is generated by Mealie from quantity/unit/food/note; unchanged rows must stay exact.
    for change in changes:
        if change["field"] == "recipeIngredient":
            index = change["index"]
            display = comparison["recipeIngredient"][index]["display"]
            _require(isinstance(display, str) and display.strip(), "missing derived ingredient display")
            comparison["recipeIngredient"][index]["display"] = expected["recipeIngredient"][index]["display"]
    _require(_encode(comparison) == _encode(expected), "unexpected recipe or association changes after PATCH")


def _slug_view(api, recipe):
    slug = recipe["slug"]
    _require(isinstance(slug, str) and re.fullmatch(r"[\w-]+", slug), "invalid recipe slug")
    path = "/api/recipes/" + quote(slug, safe="")
    _require(_encode(_document(_request(api, "GET", path))) == _encode(recipe), "slug view differs from UUID view")


def _is_current_source(api, recipe):
    ids = [row["id"] for row in _inventory(api, "recipes") if row.get("orgURL") == recipe["orgURL"]]
    _require(ids == [recipe["id"]], "source inventory drift or duplication")


def _encode(data):
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode()


def _write(path, data):
    encoded = _encode(data)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    directory = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return hashlib.sha256(encoded).hexdigest()


def _mutate(api, target, before, changes, media, archive, backup_sha, journal, *, replacement, undo=False):
    identifier = before["id"]
    _require(_backup_media(archive, backup_sha, identifier) == media,
             "backup media differs or contains unlisted assets; PATCH could delete them")
    _is_current_source(api, before)
    _slug_view(api, before)
    _require(_media(api, before) == media, "managed media drift")
    patch, expected = _planned(before, changes, undo=undo)
    journal.mkdir(mode=0o700)
    entry = {"format": FORMAT, "target": target, "before": before, "changes": changes, "media": media,
             "expected": expected, "backupSha256": backup_sha, "operation": "rollback" if undo else "apply",
             "stepReplacement": replacement}
    _write(journal / "prepared.json", entry)
    # Mealie has no If-Match/compare-and-swap. Run only with other writers excluded by the operator.
    current = _read_recipe(api, identifier)
    _require(_encode(current) == _encode(before), "recipe drift; no PATCH attempted")
    try:
        _request(api, "PATCH", f"/api/recipes/{identifier}", json=patch)
        after = _read_recipe(api, identifier)
        _write(journal / "observed.json", after)
        _verify(before, expected, after, changes, target)
        _slug_view(api, after)
        _require(_media(api, after) == media, "managed media changed after PATCH")
        return _write(journal / "verified.json", entry | {"after": after})
    except Exception as exc:
        reason = str(exc) if isinstance(exc, BackfillError) else type(exc).__name__
        raise BackfillError(f"PATCH attempted; stop and inspect the private journal before any retry: {reason}") from None


def apply(api, manifest, identifier, archive, backup_sha, journal):
    target = _target(api)
    _require(manifest["format"] == FORMAT and manifest["target"] == target, "manifest target or format changed")
    selected = [row for row in manifest["recipes"] if row["id"] == identifier]
    _require(len(selected) == 1 and selected[0]["status"] == "review", "UUID is not an eligible manifest proposal")
    row = selected[0]
    before = _read_recipe(api, identifier)
    _require(_encode(before) == _encode(row["before"]), "recipe drift; re-preview for review")
    _eligible(before, target)
    replacement = manifest["stepReplacement"]
    _require(replacement is None or len(manifest["recipes"]) == 1, "reviewed replacement must target one UUID")
    changes, held = _changes(before, _inventory(api, "units"), replacement)
    _require(changes and _encode(changes) == _encode(row["changes"]) and held == row["held"],
             "proposal drift or modified manifest; re-preview for review")
    return _mutate(api, target, before, changes, row["media"], archive, backup_sha, journal, replacement=replacement)


def rollback(api, receipt, identifier, archive, backup_sha, journal):
    target = _target(api)
    _require(receipt["format"] == FORMAT and receipt["operation"] == "apply" and receipt["target"] == target,
             "rollback requires a verified apply receipt for this target")
    before, after = receipt["before"], receipt["after"]
    _require(before["id"] == after["id"] == identifier, "receipt UUID does not match the allowlist")
    current = _read_recipe(api, identifier)
    _require(_encode(current) == _encode(after), "recipe drift since apply; rollback refused")
    _eligible(before, target)
    replacement = receipt["stepReplacement"]
    changes, _ = _changes(before, _inventory(api, "units"), replacement)
    _require(changes and _encode(changes) == _encode(receipt["changes"]), "receipt conversion no longer matches")
    _, expected = _planned(before, changes)
    _verify(before, expected, after, changes, target)
    return _mutate(api, target, current, changes, receipt["media"], archive, backup_sha, journal,
                   replacement=replacement, undo=True)


def _private(path, *, input_file=False):
    path = path.resolve()
    root = Path(__file__).resolve().parents[1] / "temporary"
    _require(path.is_relative_to(root) and path != root, "use the checkout's ignored temporary/ directory")
    parent = path.parent.stat()
    _require(parent.st_uid == os.getuid() and parent.st_mode & 0o077 == 0, "use an owner-only private directory")
    if input_file:
        file = path.stat()
        _require(stat.S_ISREG(file.st_mode) and file.st_uid == os.getuid() and file.st_mode & 0o077 == 0,
                 "use an owner-only private file")
    else:
        _require(not path.exists(), "output already exists")
    return path


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    reader = commands.add_parser("preview")
    reader.add_argument("--output", type=Path, required=True)
    reader.add_argument("--step-replacement", type=Path, help="private reviewed Fahrenheit replacement for one UUID")
    for command in ("apply", "rollback"):
        writer = commands.add_parser(command)
        writer.add_argument("--manifest" if command == "apply" else "--receipt", dest="reviewed",
                            type=Path, required=True)
        writer.add_argument("--sha256", required=True, help="SHA-256 of the exact reviewed manifest or receipt")
        writer.add_argument("--uuid", required=True, help="one explicitly approved recipe UUID")
        writer.add_argument("--backup", type=Path, required=True)
        writer.add_argument("--backup-sha256", required=True)
        writer.add_argument("--journal", type=Path, required=True)
        writer.add_argument("--confirm-exclusive-reviewed", action="store_true", required=True,
                            help="confirm review, fresh quiesced backup, and exclusive writer window")
    args = parser.parse_args(argv)
    try:
        if args.command == "preview":
            output = _private(args.output)
            replacement = None
            if args.step_replacement is not None:
                details = _private(args.step_replacement, input_file=True).read_bytes()
                replacement = _step_replacement(json.loads(details, object_pairs_hook=_unique_json))
        else:
            reviewed = _private(args.reviewed, input_file=True).read_bytes()
            _require(hashlib.sha256(reviewed).hexdigest() == args.sha256 and _uuid(args.uuid),
                     "invalid reviewed SHA-256 or UUID")
            evidence = json.loads(reviewed, object_pairs_hook=_unique_json)
            archive = _private(args.backup, input_file=True)
            journal = _private(args.journal)
        config = load_config()
        config.require("mealie_url", "mealie_token")
        url = httpx.URL(config.mealie_url)
        _require(not (url.query or url.fragment or url.userinfo) and url.path == "/", "expected a Mealie origin URL")
        with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {config.mealie_token}"},
                          verify=config.tls_verify(), trust_env=False, timeout=30) as api:
            if args.command == "preview":
                manifest = preview(api, replacement)
                digest = _write(output, manifest)
                print(json.dumps(manifest["counts"], sort_keys=True))
            else:
                operation = apply if args.command == "apply" else rollback
                digest = operation(api, evidence, args.uuid, archive, args.backup_sha256, journal)
                print(f"{args.command} verified")
            print(f"SHA-256: {digest}")
    except (BackfillError, ConfigError) as exc:
        parser.exit(1, f"Backfill stopped: {exc}\n")
    except (KeyError, TypeError, ValueError, OSError, AttributeError, httpx.HTTPError, tarfile.TarError) as exc:
        parser.exit(1, f"Backfill stopped: invalid input or unavailable Mealie ({type(exc).__name__}).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
