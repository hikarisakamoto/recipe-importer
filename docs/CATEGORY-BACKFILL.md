# Mealie categories and historical preview

The CLI, Inbox, and saved-draft publisher use the same filing policy. The publisher derives at most one
category from the validated recipe title: **Main Dishes**, **Soups & Stews**, **Salads**, **Pasta & Noodles**,
**Bread**, **Desserts**, or **Drinks**. Tags still describe ingredients, cuisine, and other attributes.
The recipe JSON contract is unchanged. Publishing a saved draft gets the same policy as a fresh import;
an already-completed publication is returned without recategorizing it.

The title must clearly name a supported dish. “Chicken and Rice Soup” and “Tomato Soup with Herbs” are
Soups & Stews; “Soup and Salad” and a title offering alternatives are left unfiled. Unfamiliar, ambiguous,
and compound titles may need manual filing. The publisher prefers a unique existing category by
case-insensitive name or explicit equivalent label (for example, “Main Course”), preserving its stored spelling.
If there is no equivalent, it uses the canonical name. If several equivalents exist or the canonical slug is
already used by a differently named category, it leaves the recipe unfiled.

## Review historical imports

From the repository root, against a Mealie 3.31.0 instance you are authorized to inspect, use the same
configuration and dedicated non-admin importer account used to publish the recipes:

```bash
uv run --locked python -m importer.category_backfill preview --output temporary/category-preview.json
```

The command only sends GET requests. It writes a new owner-only manifest under the checkout's ignored
`temporary/` directory, prints counts and a SHA-256 digest, and refuses to overwrite an existing manifest.
The manifest can contain private recipe contents and must stay private.

`review` includes the current full recipe and proposed existing category ID/name or a canonical name that would
need to be created. It is a proposal, not permission to update. The scan requires the importer account,
household/group, completion marker, canonical source URL and matching source note, a unique source in the
visible inventory, and a private unlocked recipe. It reuses the metric backfill's conservative content-save and
reference checks: a content save more than 30 seconds after creation is held as a possible edit.
Slow initial publications can be held, and quick edits can pass that heuristic.
It preserves any existing category assignment, and withholds proposals for ambiguous or changed recipes or if
the scanned inventory changes. `unmarked` counts records without the importer marker; these are excluded.
The final recheck detects changes during the scan; it does not make the manifest a current or atomic snapshot.

The shipped command is preview-only. Both supported category-only routes on 3.31.0 rebuild unrelated
instruction and ingredient rows, even when a repeated bulk call does not add another category association.
The historical rollout used reviewed assignments, a verified pre-change backup, and one category-only PATCH
per recipe. Each save was checked against the reviewed snapshot, including recipe contents, logical references,
and media, before the next write. A final inventory check confirmed no completed imports remained uncategorized.
See the [staging findings](FINDINGS.md#category-only-updates-on-mealie-v3310-recipe-ek1) for the observed
row rewrites.
