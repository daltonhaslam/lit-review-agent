"""Abstract screening — subscription-mode (no Anthropic API).

--prepare: loads articles + PICO, formats one batch for Claude to screen in conversation.
--save:    applies Claude's decisions, accumulates progress, finalizes on last batch.
--pass:    1 (default) or 2. review.screening_passes says how many the review requires. Pass 2
           re-screens every article pass 1 screened, without showing pass 1's decisions; the two
           are then reconciled here in code (any disagreement becomes borderline).

Input:  review_dir (reads articles_deduped.json; prior status must be deduplicated)
Output: articles_screened.json (written/updated on each --save);
        prisma_counts.screened + status=abstract_screening set on the final batch of the last
        required pass, plus screening_agreement when two passes ran.
CLI:
  # Serial mode (single batch; auto-resume across calls):
  python -m src.skills.abstract_screener --review-dir reviews/{slug} --prepare \\
      --batch-size 50 --batch-offset 0
  # Parallel mode (one slice per parallel sub-agent):
  python -m src.skills.abstract_screener --review-dir reviews/{slug} --prepare \\
      --slice-of N --slice-index I
  python -m src.skills.abstract_screener --review-dir reviews/{slug} --save \\
      --offset 0 --decisions-json '{"decisions": [...]}'
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.agent import state as state_manager
from src.models.article import Article, ScreeningDecision
from src.models.review import ReviewStatus, ScreeningAgreement
from src.skills._base import die, parse_save_input, prepare_output, slice_bounds, validate_slice_spec

BATCH_SIZE_DEFAULT = 50
ABSTRACT_MAX_CHARS = 1500
DATE_OUT_OF_RANGE = "date_out_of_range"

SCREENING_TASK = (
    "Screen each article against the PICO(S) criteria and inclusion/exclusion criteria above. "
    "For each article decide: include, exclude, or borderline (use borderline only if the abstract "
    "is genuinely ambiguous and full-text is needed for a definitive call).\n\n"
    "For exclude decisions, set reason_category to one of: wrong_population, wrong_intervention, "
    "wrong_comparator, wrong_outcome, wrong_study_design, not_original_research, other.\n"
    "For include/borderline decisions, set reason_category to null.\n\n"
    "Respond with JSON only:\n"
    '{"decisions": [{"article_index": N, "decision": "include|exclude|borderline", '
    '"reason": "1-2 sentences", "reason_category": "..."|null}]}'
)


def _build_pico_context(review) -> str:
    pico = review.pico
    lines = [
        f"P (Population): {pico.P}",
        f"I (Intervention): {pico.I}",
        f"C (Comparator): {pico.C}",
        f"O (Outcomes): {', '.join(pico.O)}",
    ]
    if pico.S:
        lines.append(f"S (Study design): {pico.S}")
    lines.append("\nInclusion criteria:")
    lines.extend(f"  {i}. {c}" for i, c in enumerate(pico.inclusion_criteria, 1))
    lines.append("\nExclusion criteria:")
    lines.extend(f"  {i}. {c}" for i, c in enumerate(pico.exclusion_criteria, 1))
    return "\n".join(lines)


def _decision_from_str(s: str | None) -> ScreeningDecision:
    try:
        return ScreeningDecision((s or "").lower())
    except ValueError:
        return ScreeningDecision.borderline


def _load_articles(review_dir: Path, review) -> list[Article]:
    """Load the screened file when it exists (keeps prior decisions), else the deduped file."""
    path = review_dir / review.articles_screened_file
    if not path.exists():
        path = review_dir / review.articles_deduped_file
    return [Article(**a) for a in json.loads(path.read_text())]


def _write_screened(review_dir: Path, review, articles: list[Article]) -> None:
    (review_dir / review.articles_screened_file).write_text(
        json.dumps([a.model_dump(mode="json") for a in articles], indent=2)
    )


def _require_pass2_ready(review, articles: list[Article]) -> None:
    if review.screening_passes < 2:
        die("This review is configured as single-pass (screening_passes=1 in state.json).")
    pending = sum(1 for a in articles if a.screening_decision == ScreeningDecision.pending)
    if pending:
        die(f"Pass 1 is not complete ({pending} articles pending). Finish --pass 1 first.")


def _pass2_order(articles: list[Article]) -> list[int]:
    """Indices of every article pass 1 screened by LLM, in a fixed order unrelated to pass 1's.

    Date-prefiltered articles have no screening_pass1 and are left out. Hashing the index gives the
    same order on every call, so parallel slices and auto-resume line up across invocations.
    """
    eligible = [i for i, a in enumerate(articles) if a.screening_pass1 is not None]
    return sorted(eligible, key=lambda i: hashlib.sha256(f"pass2:{i}".encode()).hexdigest())


def prepare(
    review_dir: Path,
    batch_size: int,
    batch_offset: int,
    slice_of: int | None = None,
    slice_index: int | None = None,
    pass_number: int = 1,
) -> None:
    review = state_manager.load(review_dir)
    if review.status != ReviewStatus.deduplicated:
        die(f"Expected status 'deduplicated', got '{review.status}'.")
    if review.pico is None:
        die("PICO not set. Run pico_refiner first.")
    validate_slice_spec(slice_of, slice_index)
    if slice_of is not None:
        batch_offset = 0  # slice mode partitions all currently pending articles

    articles = _load_articles(review_dir, review)
    date_counts: dict = {}

    if pass_number == 2:
        _require_pass2_ready(review, articles)
        order = _pass2_order(articles)
        is_pending = [a.screening_pass2 is None for a in articles]
    else:
        date_counts = _apply_date_prefilter(review_dir, review, articles, persist=slice_of is None)
        order = list(range(len(articles)))
        is_pending = [a.screening_decision == ScreeningDecision.pending for a in articles]

    # Offsets are positions in this pass's presentation order (for pass 1, the article index).
    total = len(order)
    decided_count = sum(1 for i in order if not is_pending[i])
    pending = [(pos, i) for pos, i in enumerate(order) if is_pending[i] and pos >= batch_offset]

    if not pending:
        hint = (
            " Pass 1 is complete; continue with --pass 2."
            if pass_number == 1 and review.screening_passes == 2 and decided_count == total else ""
        )
        die(
            f"No pending articles remaining (decided: {decided_count}/{total}, "
            f"batch_offset: {batch_offset}).{hint}"
        )

    if slice_of is not None:
        start, end = slice_bounds(len(pending), slice_of, slice_index)
        batch_items = pending[start:end]
        effective_offset = batch_items[0][0] if batch_items else pending[0][0]
        total_batches = slice_of
        batch_number = slice_index + 1
    else:
        batch_items = pending[:batch_size]
        effective_offset = batch_items[0][0]
        total_batches = math.ceil(total / batch_size)
        batch_number = effective_offset // batch_size + 1

    # Only bibliographic fields go out: pass 2 must see nothing of pass 1's decisions.
    articles_out = []
    for _, i in batch_items:
        a = articles[i]
        articles_out.append({
            "article_index": i,
            "title": a.title,
            "abstract": (a.abstract or "No abstract available")[:ABSTRACT_MAX_CHARS],
            "year": a.year,
            "pmid": a.pmid,
            "doi": a.doi,
        })

    pico = review.pico
    output = {
        "screening_pass": pass_number,
        "screening_passes": review.screening_passes,
        "batch_number": batch_number,
        "total_batches": total_batches,
        "batch_offset": batch_offset,
        "total_articles": total,
        "pending_articles": len(pending),
        "auto_resume_offset": decided_count,
        "effective_offset": effective_offset,
        **date_counts,
        "articles": articles_out,
        "pico": {"P": pico.P, "I": pico.I, "C": pico.C, "O": pico.O, "S": pico.S},
        "inclusion_criteria": pico.inclusion_criteria,
        "exclusion_criteria": pico.exclusion_criteria,
        "screening_task": SCREENING_TASK,
    }
    if slice_of is not None:
        output["slice_of"] = slice_of
        output["slice_index"] = slice_index
        output["slice_pending"] = len(batch_items)
        output["slice_indices"] = [i for _, i in batch_items]
    print(prepare_output(output))


def _apply_date_prefilter(review_dir: Path, review, articles: list[Article], persist: bool) -> dict:
    """Auto-exclude pending articles outside the protocol date range (#25); return the counts."""
    date_range = review.date_range
    this_call = 0
    if date_range and date_range.start and date_range.end:
        for a in articles:
            if (a.screening_decision == ScreeningDecision.pending and a.year is not None
                    and (a.year < date_range.start or a.year > date_range.end)):
                a.screening_decision = ScreeningDecision.exclude
                a.screening_reason_category = DATE_OUT_OF_RANGE
                a.screening_rationale = (
                    f"Published outside protocol date range ({date_range.start}–{date_range.end})"
                )
                this_call += 1

    # Persist only from the non-sliced probe. In slice mode, N parallel prepares would each do a
    # full read-modify-write of the shared articles_screened.json and race/tear it — the
    # non-sliced Step-1 probe (which always runs first) persists them instead.
    if persist and this_call:
        _write_screened(review_dir, review, articles)
    return {
        "pre_filtered_this_call": this_call,
        "pre_filtered_total": sum(
            1 for a in articles if a.screening_reason_category == DATE_OUT_OF_RANGE
        ),
    }


def _reconcile(articles: list[Article]) -> None:
    """Set the final decision for every double-screened article from its two pass decisions.

    Same decision -> keep it (with pass 1's rationale and reason category). Any disagreement ->
    borderline, so the article goes to full-text review; exclusion needs both passes.
    """
    for a in articles:
        if a.screening_pass1 is None or a.screening_pass2 is None:
            continue
        if a.screening_pass1_rationale is None:  # pass 1 saved before per-pass fields existed
            a.screening_pass1_rationale = a.screening_rationale
            a.screening_pass1_reason_category = a.screening_reason_category
        first, second = _decision_from_str(a.screening_pass1), _decision_from_str(a.screening_pass2)
        a.screening_disagreement = first != second
        if a.screening_disagreement:
            a.screening_decision = ScreeningDecision.borderline
            a.screening_reason_category = None
            a.screening_rationale = (
                f"Screening passes disagreed. Pass 1 ({first.value}): {a.screening_pass1_rationale} "
                f"Pass 2 ({second.value}): {a.screening_pass2_rationale}"
            )
        else:
            a.screening_decision = first
            a.screening_reason_category = a.screening_pass1_reason_category
            a.screening_rationale = a.screening_pass1_rationale


def _agreement(articles: list[Article]) -> ScreeningAgreement:
    """Percent agreement and Cohen's kappa over include/exclude/borderline."""
    cats = ("include", "exclude", "borderline")
    table = {r: {c: 0 for c in cats} for r in cats}
    for a in articles:
        if a.screening_pass1 is not None and a.screening_pass2 is not None:
            table[_decision_from_str(a.screening_pass1).value][
                _decision_from_str(a.screening_pass2).value] += 1

    n = sum(sum(row.values()) for row in table.values())
    if n == 0:
        return ScreeningAgreement(table=table)
    agreed = sum(table[c][c] for c in cats)
    # Expected agreement is chance / n**2; kept in integers so the pe == 1 test is exact.
    chance = sum(sum(table[c].values()) * sum(table[r][c] for r in cats) for c in cats)
    kappa = None if chance == n * n else round((agreed * n - chance) / (n * n - chance), 3)
    return ScreeningAgreement(
        double_screened=n,
        disagreements=n - agreed,
        percent_agreement=round(100 * agreed / n, 1),
        kappa=kappa,
        table=table,
    )


def save(review_dir: Path, offset: int, decisions_json: str, pass_number: int = 1) -> None:
    data = parse_save_input(decisions_json)
    decisions = data.get("decisions", [])

    review = state_manager.load(review_dir)
    # abstract_screening is allowed so the final batch can be re-saved. Anything later has records
    # from other stages in articles_screened.json, and finalizing would rewind the review.
    if review.status not in (ReviewStatus.deduplicated, ReviewStatus.abstract_screening):
        die(f"Expected status 'deduplicated' or 'abstract_screening', got '{review.status}'.")
    articles = _load_articles(review_dir, review)
    if pass_number == 2:
        _require_pass2_ready(review, articles)

    ignored: list = []
    for d in decisions:
        idx = d.get("article_index")
        decision = _decision_from_str(d.get("decision", "borderline"))
        if (
            not isinstance(idx, int) or not (0 <= idx < len(articles))
            or decision == ScreeningDecision.pending
            or (pass_number == 2 and articles[idx].screening_pass1 is None)
        ):
            ignored.append(idx)
            continue
        a = articles[idx]
        reason, category = d.get("reason") or "", d.get("reason_category")
        if pass_number == 2:
            a.screening_pass2 = decision.value
            a.screening_pass2_rationale = reason
            a.screening_pass2_reason_category = category
        else:
            a.screening_pass1 = decision.value
            a.screening_pass1_rationale = a.screening_rationale = reason
            a.screening_pass1_reason_category = a.screening_reason_category = category
            a.screening_decision = decision

    pass1_pending = sum(1 for a in articles if a.screening_decision == ScreeningDecision.pending)
    pass2_pending = sum(
        1 for a in articles if a.screening_pass1 is not None and a.screening_pass2 is None
    )
    dual = review.screening_passes == 2
    pending_count = pass2_pending if pass_number == 2 else pass1_pending
    # Pass 2 is required even when it has nothing to screen, so pass 1 alone never finalizes.
    second_pass_started = pass_number == 2 or review.screening_agreement is not None
    complete = pass1_pending == 0 and (
        not dual or (pass2_pending == 0 and second_pass_started)
    )
    if complete and dual:
        _reconcile(articles)

    _write_screened(review_dir, review, articles)

    summary: dict = {
        "screening_pass": pass_number,
        "screening_passes": review.screening_passes,
        "batch_saved": len(decisions),
        "ignored_indices": ignored,
        "total_articles": len(articles),
        "pending_remaining": pending_count,
        "pass_complete": pending_count == 0,
        "complete": complete,
    }

    if complete:
        counts: dict = {"include": 0, "exclude": 0, "borderline": 0, "by_reason": {}}
        for a in articles:
            dec = a.screening_decision.value
            counts[dec] += 1
            if dec == "exclude":
                rc = a.screening_reason_category or "other"
                counts["by_reason"][rc] = counts["by_reason"].get(rc, 0) + 1

        review.status = ReviewStatus.abstract_screening
        review.prisma_counts.screened = len(articles)
        review.prisma_counts.excluded_screening = counts["by_reason"]
        review.prisma_counts.eligibility = counts["include"] + counts["borderline"]
        review.screening_agreement = _agreement(articles) if dual else None
        state_manager.save(review, review_dir)

        summary.update(counts)
        if dual:
            summary["agreement"] = review.screening_agreement.model_dump()
            summary["disagreement_list"] = [
                {
                    "article_index": i,
                    "title": a.title,
                    "pass1": a.screening_pass1,
                    "pass1_rationale": a.screening_pass1_rationale,
                    "pass2": a.screening_pass2,
                    "pass2_rationale": a.screening_pass2_rationale,
                }
                for i, a in enumerate(articles) if a.screening_disagreement
            ]

    print(prepare_output(summary))


async def screen_article_list(review, articles, mode=None):
    """Removed in Phase C2. Will be replaced in Phase C4 (iteration_manager conversion)."""
    raise NotImplementedError(
        "screen_article_list removed in Phase C2. "
        "Abstract screening now uses --prepare/--save CLI pattern."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Abstract screener — subscription mode")
    parser.add_argument("--review-dir", required=True, metavar="DIR")
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--prepare", action="store_true")
    mode_group.add_argument("--save", action="store_true")
    parser.add_argument("--pass", dest="pass_number", type=int, choices=(1, 2), default=1,
                        help="Screening pass (pass 2 is the blind re-screen)")
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE_DEFAULT, metavar="N")
    parser.add_argument("--batch-offset", type=int, default=0, metavar="N")
    parser.add_argument("--slice-of", type=int, default=None, metavar="N")
    parser.add_argument("--slice-index", type=int, default=None, metavar="I")
    parser.add_argument("--offset", type=int, default=0, metavar="N")
    parser.add_argument("--decisions-json", default=None, metavar="JSON")
    args = parser.parse_args()

    review_dir = Path(args.review_dir)

    if args.prepare:
        prepare(review_dir, args.batch_size, args.batch_offset, args.slice_of, args.slice_index,
                args.pass_number)
    else:
        if args.decisions_json is None:
            die("--decisions-json is required with --save.")
        save(review_dir, args.offset, args.decisions_json, args.pass_number)
