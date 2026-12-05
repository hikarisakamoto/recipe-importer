# Historical metric backfill (Mealie 3.31.0)

Run this from the reviewed checkout on a trusted operator machine. It uses the existing importer configuration
and dedicated non-admin Mealie account. The commands below do not require putting the token on the command line
or printing it. Keep shell tracing off, and keep the manifest, archive, and journals in the owner-only ignored
`temporary/` directory. They can contain private recipes; the backup can also contain credentials.

## 1. Read-only preview and review

```bash
umask 077
mkdir -p -m 700 temporary
work=$(mktemp -d "$PWD/temporary/metric-backfill.XXXXXXXX")
uv run --locked python -m importer.metric_backfill preview --output "$work/manifest.json"
```

Preview uses authenticated GETs exclusively. It prints counts and the manifest's SHA-256. `review` entries
include the UUID, full before snapshot, exact proposed changes, held rows with reasons, and media checksums.
A held row is omitted from the proposal even when another row of the same recipe qualifies. No entry is
approved by preview. Treat reported inventory drift as a reason to run a fresh preview.
Use a fresh format-3 manifest. For recovery from an earlier receipt, use the reviewed checkout that produced it.
Held rows identify the ingredient reference or step ID and include zero-based indexes. Ingredient holds also
list any steps that explicitly reference them. An empty list means no stored link; review the other steps in
the recipe for unresolved directions too. The printed `targetUnitHolds` totals distinguish missing,
ambiguous, and incompatible `g` and `mL` targets without exposing recipe content.
The `unresolved` counts report explicit Fahrenheit temperatures and unresolved measured liquid volumes
separately. Their exact measurement and step text, or structured ingredient and original quote, stay in the
private manifest, including on recipes without a proposal. A recipe-level hold can prevent row-level review.

Authorize only a recipe whose identity and lack of prior content edits you can corroborate independently,
for example with the original import record and retained evidence. Verify the proposed amounts and instruction
wording against it; withhold the UUID if the evidence is missing, conflicting, or an edit cannot be ruled out.
The preview requires the account/group/household to match, a unique canonical source URL, the completion marker
and matching source note, a private unlocked recipe, and a content-save timestamp no more than 30 seconds from
creation. The timestamp is an exclusion heuristic: Mealie does not expose a complete edit history, so a save
inside that window can go undetected, and a slow original publication can be held. The stored publication key
is a marker, not a verifiable digest of the current recipe.

The workflow shares the draft normalizer's unit definitions and does not recover missing source substitutions.
Ingredient lines must retain one matching quoted amount, an unambiguous catalog unit, and an existing metric
target unit. `one` through `four` and `half a` also qualify when the entire quote names the exact stored food
and unit, the structured quantity agrees, and there is no separate ingredient note to reconcile. The quote
itself stays intact. A target must be a single compatible catalog entry using only the canonical symbol or
exact English name(s), including Mealie's seeded `gram` and `milliliter`. The tool never creates units.

For recognized liquids, explicit source equivalents or measuring capacities take priority. A bare cup, spoon,
ounce, or pint is not a conversion standard. Named measuring conventions (US customary, metric, Australian)
can add an **approximate** mL amount alongside an instruction's cup or spoon measurement. A historical
ingredient row can change only if its original quote ties an exact volume to the same food and amount;
conventional estimates on these rows are held because this workflow cannot change notes to mark them
approximate. The tool does not infer a density or quantify splashes or to-taste amounts. Liquid detection is
conservative and incomplete; review ambiguous wording and liquids the matcher might miss.

Formatting-only changes like `200 ml` → `200 mL` are not proposed. An independently explicit oven or air-fryer
setting can convert even when a different amount in the step is held. Food doneness and internal temperatures
remain visible for review. Instruction text with unrecognized markup is held; exact publisher-generated
timestamp and image suffixes are preserved. Decline the whole UUID if partial conversion would make the
recipe inconsistent. Do not edit the manifest to select rows.

### Optional: preview an explicitly reviewed temperature replacement

Create `$work/step-replacement.json` with mode 600 using the UUID and **one-based** step number the operator
confirmed against the private general preview. For the agreed poultry correction the file has this shape
(replace `<reviewed-uuid>`):

```json
{"uuid":"<reviewed-uuid>","step":10,"before":"155°F-165°F","after":"at least 74 °C at the thickest point"}
```

```bash
uv run --locked python -m importer.metric_backfill preview \
  --step-replacement "$work/step-replacement.json" --output "$work/targeted-manifest.json"
```

This GET-only preview targets one eligible UUID. The original temperature must be one unique, exact unresolved
Fahrenheit measurement in that step. The new text must be a Celsius value with only the optional `at least`
and `at the thickest point` qualifiers. This is a human-approved change to guidance, not a numerical
conversion or automatic poultry rule. Check the full before/after text and all other proposals for the UUID.
If approved, use the targeted manifest and its own digest in the ordinary apply command. Its verified receipt
includes the exception for guarded rollback.

## 2. Establish the write window and backup

Pause importer workers and other automation, exclude edits/activity from all Mealie clients, and keep this
exclusive window until postchecks finish. Mealie has no atomic compare-and-swap here; a final GET and
`--confirm-exclusive-reviewed` cannot enforce exclusivity on the server. If other writers cannot be excluded,
stop after preview.

Run the deployed `backup.sh` and `backup-copy.sh` on the HomeLab using the normal [backup procedure](../deployment/README.md).
Check backup/restart health, verify the external copy with `sha256sum -c` using its sidecar, and transfer that same
archive through a trusted channel into `$work` with mode 600. Record the digest from the verified copy; verify
the operator copy against that digest. The tool checks the digest and timestamp again (maximum age one hour),
then compares the archive's media inventory and byte hashes for the UUID with authenticated live reads. An
unlisted asset blocks apply: Mealie's PATCH can otherwise delete it even with an unchanged slug. The archive
must come from this Mealie instance in the same exclusive window; the digest verifies bytes, not provenance.

## 3. Apply and verify one UUID at a time

Set `uuid` to the exact reviewed UUID, `manifest_sha` to the SHA-256 of the reviewed file, `backup` to the
private local archive path, and `backup_sha` to the independently verified archive digest. Then run:

```bash
uv run --locked python -m importer.metric_backfill apply \
  --manifest "$work/manifest.json" --sha256 "$manifest_sha" --uuid "$uuid" \
  --backup "$backup" --backup-sha256 "$backup_sha" \
  --journal "$work/apply-$uuid" --confirm-exclusive-reviewed
```

Apply checks the exact recipe snapshot, source uniqueness, slug lookup, unit catalog, and media again. It writes
only the changed ingredient quantity/unit and instruction text through the two Mealie list fields. Because those
fields are replaced as lists, untouched row fields and reference IDs travel in the payload as well. A separate
GET by UUID checks the entire recipe against the expected result; the slug view and managed media must also
match. Expected save effects are advancing update timestamps, regenerated internal child IDs, and a recalculated
display string for changed ingredient rows. Instruction ingredient/note `referenceId` links must stay intact.

Start with one recipe; inspect `verified.json` and confirm the recipe URL, visual display, frames and any known
downstream links in Mealie. Proceed only in small, independently reviewed batches, one UUID per invocation,
while the backup remains fresh and exclusivity holds. A drifted snapshot must be re-previewed and reviewed;
never apply a regenerated manifest automatically. Keep the receipt and its printed SHA-256 private.

## 4. Stop and recover

- On a stop before PATCH, leave the recipe alone and inspect the reason. On any failure after PATCH was attempted,
  stop the batch. Keep `prepared.json` and any `observed.json`. Re-read the UUID, slug, media and expected links
  under the same exclusive window. An HTTP error or a lost response does not show whether a save took place.
  Do not retry blindly, or use a new preview to write over an unexpected state.
- For a **verified** apply, use its private receipt and exact printed digest with a fresh, independently verified
  backup of the current state from the same exclusive window. With `receipt_sha`, `backup`, and `backup_sha` set
  accordingly, run:

  ```bash
  uv run --locked python -m importer.metric_backfill rollback \
    --receipt "$work/apply-$uuid/verified.json" --sha256 "$receipt_sha" --uuid "$uuid" \
    --backup "$backup" --backup-sha256 "$backup_sha" \
    --journal "$work/rollback-$uuid" --confirm-exclusive-reviewed
  ```

  This requires an exact match to the verified after snapshot and restores content while causing another round
  of internal row-ID regeneration. The API cannot restore the original IDs.
- If readback found unexpected changes, drift prevents rollback, or the original IDs are needed, hand the
  journal to the orchestrator for recovery. Use the verified **pre-apply** backup and the
  [deployment restore procedure](../deployment/README.md#restore) if a full restore is needed. A restore affects
  the entire instance and can discard newer work; reconcile intervening writes and get approval first.
