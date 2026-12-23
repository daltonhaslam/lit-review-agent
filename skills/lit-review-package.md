---
name: lit-review-package
description: Use when the user invokes /lit-review-package to generate a polished, shareable PDF + DOCX of a completed lit-review. Bundles executive summary, methods, findings-by-outcome, evidence quality, gaps, conclusion, and full reference list into one document. No LLM analysis — mechanical assembly + Pandoc rendering.
---

# Lit Review Packager — Skill v1

Turns any completed `/lit-review` (or `/lit-review-update`) output into a single polished PDF + DOCX deliverable suitable for C-suite, quality-committee, or clinician audiences. Pure assembly: no new prose, no LLM calls during packaging.

---

## On Activation

1. Parse the slash-command argument. If the user typed `/lit-review-package <slug>`, use that slug. If no argument, scan and prompt:
   ```bash
   python3 -m src.skills.packager --scan reviews/
   ```
   Read the JSON. Each row's `slug` is the folder name under `reviews/` — use it as `{SLUG}` (`review_id` can differ). If exactly one `complete` review exists, ask: "Package `{slug}`?" If multiple, list them and ask which to package. If none, tell the user there are no completed reviews to package.

2. Check the slug, typed or scanned. It goes on the command line, so it must match `^[A-Za-z0-9][A-Za-z0-9._-]*$`: letters, digits, `.`, `_` and `-`, starting with a letter or digit (so never `.` or `..`). If it does not match, stop and ask the user to rename the folder.

3. Confirm with the user before continuing.

---

## Step 1: Validate

```bash
python3 -m src.skills.packager --validate reviews/{SLUG}
```

Read the JSON. If `ok: true`, continue. If `ok: false`, present each `issues[]` line to the user verbatim and stop. Do **not** continue past validation failures.

Common validation failures and how to relay them:

| Issue | Tell the user |
|---|---|
| `pandoc not found` | "Pandoc isn't installed. Run: `brew install pandoc`" |
| `xelatex not found` | "xelatex isn't installed. Run: `brew install --cask basictex` then open a new shell" |
| `Missing source file: <name>` | Name the file; explain that it's required and that the review pipeline may not have completed cleanly. |
| Missing `protocol.md`, `quality_report.md`, and `gap_analysis.md` together | This is a `/lit-review-quick` (or incomplete) review; those stages never ran, so packaging isn't supported. Only full-pipeline reviews can be packaged. |

---

## Step 2: Assemble

```bash
python3 -m src.skills.packager --assemble reviews/{SLUG}
```

Read the JSON. Tell the user:

> "Assembled `package.md` with {cards_emitted} article cards. Audit log written to `_package_audit.json`."

If `audit.synthesis_citations_unmatched` (read the audit JSON) is non-empty, surface it:

> "Note: {N} author-year citations in the synthesis text match no included article. See `_package_audit.json`."

---

## Step 3: Render

```bash
python3 -m src.skills.packager --render reviews/{SLUG} --format both
```

Read the JSON; its `artifacts` array lists the rendered file paths (output filenames come from the `review_id` in `state.json`, which may differ from the folder name — use these, not `{SLUG}`, for filenames below). If render fails, surface the stderr output to the user; explain that `package.md` is preserved and they can hand-edit and re-run `--render`.

On success, tell the user:

> "Rendered `{PDF_FILENAME}` and `{DOCX_FILENAME}` (Pandoc {version})."

---

## Step 4: Finalize

```bash
python3 -m src.skills.packager --finalize reviews/{SLUG} \
  --pandoc-version "{VERSION}" \
  --artifact "package.md" \
  --artifact "{PDF_FILENAME}" \
  --artifact "{DOCX_FILENAME}" \
  --artifact "_package_audit.json"
```

Take `{PDF_FILENAME}` / `{DOCX_FILENAME}` (basenames) from the `--render` JSON `artifacts` array. They go on the command line too: if one breaks the slug rule above, stop and tell the user to correct `review_id` in `state.json`. Read the JSON.

---

## Final Message

> "**Packaging complete.**
>
> | Artifact | File |
> |---|---|
> | PDF report | `reviews/{SLUG}/{PDF_FILENAME}` |
> | DOCX report | `reviews/{SLUG}/{DOCX_FILENAME}` |
> | Master Markdown | `reviews/{SLUG}/package.md` |
> | Audit log | `reviews/{SLUG}/_package_audit.json` |
>
> Re-run `/lit-review-package {SLUG}` any time to regenerate. The PDF/DOCX overwrite the previous outputs; the audit log is rewritten too."

---

## Re-running

`/lit-review-package <slug>` is idempotent. `--assemble` overwrites `package.md` and `_package_audit.json`; `--render` overwrites the PDF and DOCX; `--finalize` updates only the `packaged_*` keys in `state.json`. Source files are never modified.

---

## Troubleshooting

- **PDF render fails with LaTeX error:** `package.md` is preserved. The user can edit it (e.g., escape special characters) and re-run only `--render`.
- **DOCX styling looks wrong:** The DOCX style reference is `src/skills/templates/package_reference.docx`. Edit it in Word and re-render.
- **Citation not matched:** The cross-citation regex requires `Surname YYYY` form within ~40 characters. If synthesis prose deviates, the article lands in `§3.Z — Additional Included Studies`. Listed in `cards_in_uncited_section` of the audit log.
