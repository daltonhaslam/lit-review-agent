---
name: lit-review-quick
description: Use when the user invokes /lit-review-quick for a rapid scoping evidence scan. Skips full-text eligibility, quality appraisal, and citation chasing. Produces narrative summary + evidence map from title/abstract screening only.
---

# Lit Review Quick — Scoping Review Fast Path

Rapid evidence scan for scoping reviews and landscape assessments. Skips full-text eligibility, quality appraisal, and citation chasing. Produces a narrative summary + evidence map from title/abstract screening only.

**Use when:** You need a rapid landscape of the evidence, not a definitive systematic answer. Suitable for exploratory questions, background preparation, and C-suite briefings where precision < speed.

**Not appropriate for:** Clinical guideline development, GRADE evidence grading, policy decisions requiring systematic rigor.

---

## Passing Text to Scripts

Text from a person, a model or a paper (questions, answers, decisions, reasons, summaries, notes) reaches a script **only through a file**, never through the shell:

1. Use the **Write tool** to put it in the file the step names, `reviews/{SLUG}/_input_*`. It is JSON unless the name ends in `.txt`. Every step has its own file name; use exactly that one.
2. Run the step's command, which passes only the path.

Never paste such text into a command, an `echo`, or a heredoc. An apostrophe would break it, and hostile text in a paper could run as code.

Each file works for **one** command: the script renames it to `<name>.used` as it reads it, even if the command then fails. So Write the file again before every run, including a retry or the next batch. If a command says "Write it first", do that; never rename a `.used` file back. If Write refuses because a file is left over from an interrupted run, Read it and Write again.

`{SLUG}` goes on the command line, so it must match `^[A-Za-z0-9][A-Za-z0-9._-]*$`: letters, digits, `.`, `_` and `-`, starting with a letter or digit (so never `.` or `..`). Check every slug, typed or scanned.

---

## On Activation

**Always start here:**

```bash
python3 src/agent/state.py --scan reviews/
```

Present in-progress reviews (if any); offer to resume or start new. If starting new, proceed to Quick Initialization.

---

## Quick Initialization

Generate a slug (`{2-3 topic keywords}-{YYYY-MM}`), write `{"raw_question": "<the question, exactly as asked>"}` to `reviews/{SLUG}/_input_new_review.json` (Write creates the directory), then run:

```bash
python3 - <<'EOF'
import sys, json
from pathlib import Path
sys.path.insert(0, ".")
from src.agent import state as sm
from src.models.review import Review, ReviewType, ScreeningMode
from src.skills._base import read_input_file

review_dir = Path("reviews/{SLUG}")
question = json.loads(read_input_file(review_dir / "_input_new_review.json"))["raw_question"]
review = Review(
    review_id="{SLUG}",
    raw_question=question,
    review_type=ReviewType.scoping,
    screening_mode=ScreeningMode.fast,
    screening_passes=1,  # deliberately single-pass
)
sm.save(review, review_dir)
print(json.dumps({"review_id": review.review_id}))
EOF
```

Confirm:
> "Quick scoping review initialized. This fast path skips full-text eligibility and quality appraisal — ideal for rapid landscape mapping. Starting Stage Q1: PICO formulation."

---

## Stage Q1: PICO (Abbreviated)

Ask three questions (not four — skip Fundamental Four):

1. "What is your question — what population, intervention/exposure, and outcome(s)?"
2. "Any date range or study design preference? (default: last 10 years, all designs)"
3. "How many articles would be useful? (default: up to 150 per source)"

Then format context for Claude (`--prepare`), build the PICO, and save it (`--save`) — the
two-call pattern; a bare invocation exits with "one of the arguments --prepare --save is required":
Write `{"what_we_know": "", "what_we_dont_know": "<question>", "what_we_should_know": "<question>", "why_we_should_know": "rapid landscape"}` to `reviews/{SLUG}/_input_answers.json`, then run:
```bash
python3 -m src.skills.pico_refiner \
  --review-dir reviews/{SLUG} \
  --answers-file reviews/{SLUG}/_input_answers.json \
  --prepare
```
Read the JSON output and build the full PICO(S) framework, then save:
Write the PICO JSON to `reviews/{SLUG}/_input_pico.json`, then run:
```bash
python3 -m src.skills.pico_refiner --review-dir reviews/{SLUG} --save --input-file reviews/{SLUG}/_input_pico.json
```

Present PICO; ask for confirmation. No protocol generation step.

After PICO confirmed, proceed to Stage Q2.

---

## Stage Q2: Query + Retrieval

Build queries (two-call `--prepare`/`--save`; a bare invocation exits with
"one of the arguments --prepare --save is required"):

```bash
python3 -m src.skills.query_builder --review-dir reviews/{SLUG} --prepare
```
Read the JSON output, build the per-source queries, then save:
Write `{"pubmed_steps": [...], "openalex_query": "...", "semantic_scholar_query": "...", "europepmc_query": "..."}` to `reviews/{SLUG}/_input_queries.json`, then run:
```bash
python3 -m src.skills.query_builder --review-dir reviews/{SLUG} --save \
  --input-file reviews/{SLUG}/_input_queries.json
```

Then retrieve:

```bash
python3 -m src.skills.multi_source_retriever \
  --review-dir reviews/{SLUG} \
  --sources pubmed,openalex,semantic_scholar \
  --max-per-source 150 \
  --year-from {Y}
```

`{Y}` is the start year from the date-range answer (default: current year minus 10); omit `--year-from` only if the user wants no date limit.

Show the per-source counts with their `source_status` (`ok` / `empty` / `degraded`). If `degraded_sources` is non-empty, surface each `retrieval_errors` message and ask whether to fix and re-run that source (Semantic Scholar 429 → set `semantic_scholar_api_key` in `config/api_keys.yaml`) or proceed and note the limitation in the summary. Never proceed silently past a degraded source.

Followed by aggregation and deduplication:

```bash
python3 -m src.skills.aggregator --review-dir reviews/{SLUG}
python3 -m src.skills.deduplicator --review-dir reviews/{SLUG}
```

Display the deduplication result from the deduplicator output: "{before} records retrieved, {removed} duplicates removed, **{after} identified (after deduplication)**." Note that `prisma_counts.identified` is the post-dedup count, so `prisma_flow.md`'s duplicates-removed and full-text-assessed lines are not meaningful on the quick path.

---

## Stage Q3: Fast Screening

Screen abstracts once, in batches of 20. The quick path deliberately has no second screening pass (`screening_passes=1`), and `ai_disclosure.md` and `prisma_flow.md` say so. Get the first batch:

```bash
python3 -m src.skills.abstract_screener --review-dir reviews/{SLUG} --prepare \
  --batch-size 20 --batch-offset 0
```

**REPEAT while `pending_remaining > 0`** (always from offset 0: each call returns the next articles still pending, including any whose decision was ignored):

**Step 1** (skip on first iteration): Get next batch:
```bash
python3 -m src.skills.abstract_screener --review-dir reviews/{SLUG} --prepare \
  --batch-size 20 --batch-offset 0
```

**Step 2** — Screen the batch. For a scoping review, apply the PICO criteria but use a liberal threshold — include borderline articles. Construct:
```json
{"decisions": [{"article_index": N, "decision": "include|exclude|borderline", "reason": "...", "reason_category": "..."|null}]}
```

**Step 3** — Save. Write the decisions to `reviews/{SLUG}/_input_screening_pass1.json`, then run:
```bash
python3 -m src.skills.abstract_screener --review-dir reviews/{SLUG} --save \
  --decisions-file reviews/{SLUG}/_input_screening_pass1.json
```

If `"complete": true`, stop. Otherwise repeat. If an article comes back a second time because its decision was missing or ignored, screen it once more; if it is still pending after that, save it as `borderline` with the reason "No valid decision was returned after one retry" and `reason_category` null, so it is kept and the loop always ends. If a `--prepare` exits with "Finalize with: ...", run that exact command and stop.

**END REPEAT**

Display screening summary. **No retrieval list step** — scoping reviews do not require full-text for all included articles.

Ask user:
> "Screening complete. {include} articles included, {borderline} borderline. For a scoping review, I'll use abstract-level data only. Proceed to synthesis?"

### Bridge to extraction (scoping path skips full text)

The quick path has no full-text stage, so `articles_included.json` was never created and the status
is still `abstract_screening`. Stage Q4's `data_extractor --prepare` requires status `fulltext_assessed`
and reads `articles_included.json`. Materialize it from the include/borderline screening decisions and
advance the status (abstract-level extraction; no PDFs):

```bash
python3 - <<'EOF'
import sys, json; sys.path.insert(0, ".")
from pathlib import Path
from src.agent import state as sm
from src.models.review import ReviewStatus
rd = Path("reviews/{SLUG}")
r = sm.load(rd)
screened = json.loads((rd / r.articles_screened_file).read_text())
included = [a for a in screened if a.get("screening_decision") in ("include", "borderline")]
(rd / r.articles_included_file).write_text(json.dumps(included, indent=2))
r.prisma_counts.eligibility = len(included)
r.prisma_counts.included = len(included)
r.status = ReviewStatus.fulltext_assessed
sm.save(r, rd)
print(f"Bridged {len(included)} include/borderline articles to articles_included.json.")
EOF
```

---

## Stage Q4: Lightweight Extraction + Synthesis

Quick path runs serial (article counts are typically small in scoping reviews).

### Step 1 — Data Extraction

Probe the prepare to load the batch:
```bash
python3 -m src.skills.data_extractor --review-dir reviews/{SLUG} --prepare \
  --batch-size 50 --batch-offset 0
```

Read the `articles` array (each has `orig_idx` and `article_text`) and the `extraction_task` text. Apply the extraction_task instructions to produce:
```json
{"extractions": [{"orig_idx": N, "study_design": "...", "sample_size": N|null, "follow_up_duration": "...|null", "intervention_details": "...|null", "comparison_details": "...|null", "primary_outcomes": [...], "effect_sizes": "...|null", "secondary_outcomes": [...], "author_conclusions": "...|null", "funding_source": "...|null", "coi_declared": true|false|null}]}
```

Save the extractions:
Write that JSON to `reviews/{SLUG}/_input_extractions.json`, then run:
```bash
python3 -m src.skills.data_extractor --review-dir reviews/{SLUG} --save \
  --batch-size 50 --offset 0 --input-file reviews/{SLUG}/_input_extractions.json
```

If `"complete": false`, advance `--batch-offset` by 50 on `--prepare` and pass the same value as `--offset` on `--save`, then repeat. Stop when `"complete": true`.

Note: gap_analyzer is skipped in the quick path. Set status to `gap_analyzed` manually before running synthesizer:

```bash
python3 - <<'EOF'
import sys; sys.path.insert(0, ".")
from pathlib import Path
from src.agent import state as sm
from src.models.review import ReviewStatus
r = sm.load(Path("reviews/{SLUG}"))
r.status = ReviewStatus.gap_analyzed
sm.save(r, Path("reviews/{SLUG}"))
print("Status updated.")
EOF
```

### Step 2 — Synthesis

Probe prepare:
```bash
python3 -m src.skills.synthesizer --review-dir reviews/{SLUG} --prepare
```

Read the `synthesis_context`, `pico_text`, and `synthesis_task` fields. Apply the synthesis_task instructions to construct:
```json
{"by_outcome": [{"outcome": "<PICO outcome>", "narrative": "<paragraph>", "highest_level": "<NHMRC level>", "article_count": <int>}], "overall_narrative": "<2-3 paragraph summary across all outcomes>", "key_findings": ["<bullet>"], "evidence_quality_summary": "<paragraph>", "limitations": ["<limitation>"]}
```

The `synthesis_task` text returned by `--prepare` is the source of truth for this schema; if it differs from the above, follow `synthesis_task`.

Save:
Write that JSON to `reviews/{SLUG}/_input_synthesis.json`, then run:
```bash
python3 -m src.skills.synthesizer --review-dir reviews/{SLUG} --save \
  --input-file reviews/{SLUG}/_input_synthesis.json
```

---

## Stage Q5: Output

Probe prepare:
```bash
python3 -m src.skills.output_formatter --review-dir reviews/{SLUG} --prepare
```

Read the prepare output. Using `review_question`, `pico_text`, `search_summary`, `key_findings`, `by_outcome`, `evidence_quality`, and `limitations`, write the executive summary in markdown following the `executive_summary_task` instructions (keep inline author-year citations). Then save — `--save` writes whatever `executive_summary` you pass to `executive_summary.md`, so an empty `{}` produces a 0-byte summary:
Write `{"executive_summary": "<markdown>"}` to `reviews/{SLUG}/_input_summary.json`, then run:
```bash
python3 -m src.skills.output_formatter --review-dir reviews/{SLUG} --save \
  --input-file reviews/{SLUG}/_input_summary.json
```

Display the artifact list from the full review (Stage 16 Step 2), reporting `artifacts_written` honestly: on the quick path 8 of the 10 expected artifacts are written (`retrieval_list.csv` is a header-only stub; `ai_disclosure.md` is written). `artifacts_missing` containing `gap_analysis.md` and `protocol.md` is expected here — do not treat it as an error. `quality_report.md` is not part of the expected list. `ai_disclosure.md`'s stage list describes the full pipeline (protocol, full-text eligibility, quality appraisal, citation chasing, gap analysis), so hand-edit it to reflect the quick path. Note in the executive summary that this is a **scoping review / rapid landscape** — not a systematic review — so GRADE quality assessment was not performed.

---

## Differences from Full /lit-review

| Feature | /lit-review | /lit-review-quick |
|---|---|---|
| PICO depth | Fundamental Four + full PICO | Abbreviated PICO |
| Protocol | PROSPERO-style, locked | None |
| Screening | Two LLM passes, the second blind to the first; disagreements go to full text | Single-pass, liberal threshold (borderlines kept) |
| Full-text eligibility | Yes | No |
| Quality appraisal | AMSTAR-2 / RoB 2.0 / STROBE / COREQ / SANRA / Expert Opinion | None |
| Evidence classification | NHMRC I–IV | None |
| Citation chasing | Yes | No |
| Gap analysis | Yes | No |
| Output artifacts | 10 | 8 (no gap_analysis.md, protocol.md; retrieval_list.csv is a header-only stub) |
| Typical session count | 4–6 | 1–2 |

---

## Environment Requirements

Same as `/lit-review`:
```
NCBI_API_KEY       — recommended (PubMed works without it at a lower rate limit)
OPENALEX_EMAIL     — recommended
```

All LLM work runs in the Claude Code conversation (Claude.ai Max subscription). No ANTHROPIC_API_KEY needed.
