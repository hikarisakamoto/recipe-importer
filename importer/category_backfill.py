"""Preview historical Mealie categories. This command only sends GET requests."""

import argparse
import json
from collections import Counter
from pathlib import Path

import httpx

from .categories import CATEGORY_PATH, classify, filing_category
from .config import ConfigError, load_config
from .mealie import IMPORTER
from .metric_backfill import (
    BackfillError,
    _eligible,
    _inventory,
    _private,
    _read_recipe,
    _require,
    _target,
    _time,
    _write,
)


def _proposal(recipe, item, target, duplicates, catalog):
    row = {"id": recipe["id"]}
    try:
        _require(all(recipe[key] == item[key] for key in ("orgURL", "slug"))
                 and _time(recipe["updatedAt"]) == _time(item["updatedAt"]), "recipe changed during inventory")
        _eligible(recipe, target)
        _require(duplicates[recipe["orgURL"]] == 1, "duplicate source URL")
        categories = recipe["recipeCategory"]
        _require(isinstance(categories, list), "missing or invalid category list")
        if categories:
            return row | {"status": "preserve", "categories": categories}
        _require(recipe["recipeIngredient"] and any(step["text"].strip() for step in recipe["recipeInstructions"]),
                 "missing recipe contents")
        category = classify(recipe["name"])
        _require(category is not None, "no unambiguous supported dish category")
        filing = filing_category(category, catalog)
        _require(filing is not None, "ambiguous existing category catalog")
    except BackfillError as exc:
        return row | {"status": "held", "reason": str(exc)}
    except (KeyError, TypeError, ValueError, AttributeError):
        return row | {"status": "held", "reason": "missing or invalid recipe evidence"}
    return row | {"status": "review", "before": recipe, "proposedCategory": filing}


def preview(api):
    """Return a private inventory of proposed, preserved and held recipes."""
    target = _target(api)
    catalog = _inventory(api, CATEGORY_PATH)
    _require(all(isinstance(record.get(key), str) and record[key] for record in catalog
                 for key in ("name", "slug")), "invalid category catalog")
    items = _inventory(api, "recipes")
    duplicates = Counter(item.get("orgURL") for item in items)
    rows = []
    counts = Counter(listed=len(items), inventoryDrift=0, unmarked=0)
    for item in sorted(items, key=lambda item: item["id"]):
        # Summary rows omit the completion marker. Inspect the full record even
        # without orgURL so a drifted import's missing source can be reported.
        recipe = _read_recipe(api, item["id"], missing=True)
        if recipe is None:
            counts["inventoryDrift"] += 1
            continue
        extras = recipe.get("extras")
        if not isinstance(extras, dict) or extras.get("importer") != IMPORTER:
            counts["unmarked"] += 1
            continue
        rows.append(_proposal(recipe, item, target, duplicates, catalog))

    drift = (sorted(items, key=lambda item: item["id"])
             != sorted(_inventory(api, "recipes"), key=lambda item: item["id"])
             or sorted(catalog, key=lambda item: item["id"])
             != sorted(_inventory(api, CATEGORY_PATH), key=lambda item: item["id"])
             or counts["inventoryDrift"] > 0)
    for index, row in enumerate(rows):
        if row["status"] == "review" and (drift or _read_recipe(api, row["id"], missing=True) != row["before"]):
            rows[index] = {"id": row["id"], "status": "held", "reason": "inventory or recipe changed during preview"}
    counts.update(row["status"] for row in rows)
    return {"format": 1, "target": target, "counts": dict(counts), "recipes": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    reader = commands.add_parser("preview")
    reader.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = _private(args.output)
        config = load_config()
        config.require("mealie_url", "mealie_token")
        url = httpx.URL(config.mealie_url)
        _require(not (url.query or url.fragment or url.userinfo) and url.path == "/", "expected a Mealie origin URL")
        with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {config.mealie_token}"},
                          verify=config.tls_verify(), trust_env=False, timeout=30) as api:
            manifest = preview(api)
        digest = _write(output, manifest)
        print(json.dumps(manifest["counts"], sort_keys=True))
        print(f"SHA-256: {digest}")
    except (BackfillError, ConfigError) as exc:
        parser.exit(1, f"Category preview stopped: {exc}\n")
    except (KeyError, TypeError, ValueError, OSError, AttributeError, httpx.HTTPError) as exc:
        parser.exit(1, f"Category preview stopped: invalid input or unavailable Mealie ({type(exc).__name__}).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
