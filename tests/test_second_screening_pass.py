"""Second, blind abstract-screening pass: blindness, ordering, resume, reconciliation, reporting."""
from __future__ import annotations

import itertools
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.agent import state as state_manager
from src.models.article import Article
from src.models.pico import PICO
from src.models.review import DateRange, Review, ReviewStatus, ReviewType, ScreeningAgreement
from src.skills import (
    abstract_screener, citation_chaser, iteration_manager, output_formatter, protocol_generator,
    retrieval_list_generator,
)
from src.skills.abstract_screener import _agreement, prepare, save

DECISIONS = ("include", "exclude", "borderline")


def _setup(tmp_path: Path, n: int = 6, passes: int = 2, years=None, **review_kw) -> Path:
    review_dir = tmp_path / "r"
    review_dir.mkdir()
    fields = dict(
        review_id="r",
        raw_question="Q?",
        review_type=ReviewType.systematic,
        status=ReviewStatus.deduplicated,
        pico=PICO(P="p", I="i", C="c", O=["o"], inclusion_criteria=["a"], exclusion_criteria=["b"]),
        screening_passes=passes,
    )
    fields.update(review_kw)
    state_manager.save(Review(**fields), review_dir)
    arts = [
        Article(title=f"Study {i}", abstract=f"Abstract {i}", pmid=str(i),
                year=years[i] if years else 2022)
        for i in range(n)
    ]
    (review_dir / "articles_deduped.json").write_text(
        json.dumps([a.model_dump(mode="json") for a in arts])
    )
    return review_dir


def _d(idx, decision, reason=None, cat=None):
    return {"article_index": idx, "decision": decision,
            "reason": reason or f"why {decision} {idx}",
            "reason_category": cat or ("wrong_population" if decision == "exclude" else None)}


def _save(capsys, rd, decisions, pass_number=1, **kw):
    save(rd, 0, json.dumps({"decisions": decisions}), pass_number=pass_number, **kw)
    return json.loads(capsys.readouterr().out)


def _prepare(capsys, rd, pass_number=1, batch_size=50, offset=0, slice_of=None, slice_index=None):
    prepare(rd, batch_size, offset, slice_of, slice_index, pass_number=pass_number)
    return json.loads(capsys.readouterr().out)


def _dies(capsys, fn, *a, **kw) -> str:
    with pytest.raises(SystemExit):
        fn(*a, **kw)
    return json.loads(capsys.readouterr().out)["error"]


def _articles(rd):
    return json.loads((rd / "articles_screened.json").read_text())


def _idx(out):
    return [a["article_index"] for a in out["articles"]]


class TestGating:
    def test_pass1_complete_does_not_finalize_two_pass_review(self, tmp_path, capsys):
        rd = _setup(tmp_path, 2)
        out = _save(capsys, rd, [_d(0, "include"), _d(1, "exclude")])
        assert out["pass_complete"] is True
        assert out["complete"] is False
        state = state_manager.load(rd)
        assert state.status == ReviewStatus.deduplicated
        assert state.prisma_counts.screened == 0
        assert state.screening_agreement is None

    @pytest.mark.parametrize("call", ["prepare", "save"])
    def test_pass2_refuses_before_pass1_complete(self, tmp_path, capsys, call):
        rd = _setup(tmp_path, 2)
        _save(capsys, rd, [_d(0, "include")])
        before = _articles(rd)
        if call == "prepare":
            err = _dies(capsys, prepare, rd, 50, 0, pass_number=2)
        else:
            err = _dies(capsys, save, rd, 0, json.dumps({"decisions": [_d(0, "include")]}), pass_number=2)
        assert "pass 1" in err.lower()
        assert _articles(rd) == before

    @pytest.mark.parametrize("call", ["prepare", "save"])
    def test_pass2_refuses_with_nothing_screened(self, tmp_path, capsys, call):
        rd = _setup(tmp_path, 2)
        if call == "prepare":
            err = _dies(capsys, prepare, rd, 50, 0, pass_number=2)
        else:
            err = _dies(capsys, save, rd, 0, '{"decisions": []}', pass_number=2)
        assert "pass 1" in err.lower()

    def test_pass2_refuses_on_single_pass_review(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1, passes=1)
        err = _dies(capsys, save, rd, 0, json.dumps({"decisions": [_d(0, "include")]}), pass_number=2)
        assert "single-pass" in err

    def test_pass1_prepare_when_done_points_to_pass2(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1)
        _save(capsys, rd, [_d(0, "include")])
        assert "--pass 2" in _dies(capsys, prepare, rd, 50, 0)

    @pytest.mark.parametrize("pass_number", [1, 2])
    def test_save_refuses_once_review_is_past_screening(self, tmp_path, capsys, pass_number):
        rd = _setup(tmp_path, 1)
        _save(capsys, rd, [_d(0, "include")])
        _save(capsys, rd, [_d(0, "include")], 2)
        state = state_manager.load(rd)
        state.status = ReviewStatus.complete
        state_manager.save(state, rd)
        before = _articles(rd)
        _dies(capsys, save, rd, 0, json.dumps({"decisions": [_d(0, "exclude")]}), pass_number=pass_number)
        assert state_manager.load(rd).status == ReviewStatus.complete
        assert _articles(rd) == before


class TestBlindness:
    def test_prepare_leaks_nothing_from_pass1(self, tmp_path, capsys):
        rd = _setup(tmp_path, 6)
        _save(capsys, rd, [_d(i, DECISIONS[i % 3], reason=f"SECRET{i}") for i in range(6)])
        for kw in ({}, {"slice_of": 2, "slice_index": 0}):
            out = _prepare(capsys, rd, 2, **kw)
            assert "SECRET" not in json.dumps(out)
            for a in out["articles"]:
                assert set(a) == {"article_index", "title", "abstract", "year", "pmid", "doi"}
            assert not {"include", "exclude", "borderline", "by_reason", "disagreements"} & set(out)

    def test_output_is_independent_of_pass1_decisions(self, tmp_path, capsys):
        outs = []
        for name, dec in (("x", "include"), ("y", "exclude")):
            (tmp_path / name).mkdir()
            rd = _setup(tmp_path / name, 8)
            _save(capsys, rd, [_d(i, dec) for i in range(8)])
            outs.append(_prepare(capsys, rd, 2))
        assert outs[0] == outs[1]

    def test_pass1_excludes_are_rescreened(self, tmp_path, capsys):
        rd = _setup(tmp_path, 5)
        _save(capsys, rd, [_d(i, "exclude") for i in range(5)])
        assert sorted(_idx(_prepare(capsys, rd, 2))) == list(range(5))

    def test_incomplete_pass2_save_reports_no_decision_counts(self, tmp_path, capsys):
        rd = _setup(tmp_path, 3)
        _save(capsys, rd, [_d(i, "exclude") for i in range(3)])
        out = _save(capsys, rd, [_d(0, "include")], 2)
        assert not {"include", "exclude", "agreement", "disagreements"} & set(out)


class TestOrderResumeSlices:
    def test_order_differs_and_is_deterministic(self, tmp_path, capsys):
        rd = _setup(tmp_path, 200)
        _save(capsys, rd, [_d(i, "include") for i in range(200)])
        first = _idx(_prepare(capsys, rd, 2))
        assert first == _idx(_prepare(capsys, rd, 2))
        # The first pass-2 batch must not simply be the first pass-1 batch reshuffled.
        assert len(set(first) & set(range(50))) < 30

    def test_two_article_order_differs(self, tmp_path, capsys):
        rd = _setup(tmp_path, 2)
        _save(capsys, rd, [_d(0, "include"), _d(1, "include")])
        assert _idx(_prepare(capsys, rd, 2)) == [1, 0]

    def test_slices_are_disjoint_complete_and_balanced(self, tmp_path, capsys):
        rd = _setup(tmp_path, 23)
        _save(capsys, rd, [_d(i, "include") for i in range(23)])
        slices = [_prepare(capsys, rd, 2, slice_of=4, slice_index=i) for i in range(4)]
        assert sorted(i for s in slices for i in s["slice_indices"]) == list(range(23))
        sizes = [s["slice_pending"] for s in slices]
        assert max(sizes) - min(sizes) <= 1
        assert [_idx(s) for s in slices] == [s["slice_indices"] for s in slices]

    def test_resume_slices_cover_only_remaining(self, tmp_path, capsys):
        rd = _setup(tmp_path, 10)
        _save(capsys, rd, [_d(i, "include") for i in range(10)])
        done = _idx(_prepare(capsys, rd, 2, batch_size=4))
        out = _save(capsys, rd, [_d(i, "include") for i in done], 2)
        assert out["pending_remaining"] == 6
        slices = [_prepare(capsys, rd, 2, slice_of=2, slice_index=i) for i in range(2)]
        assert sorted(i for s in slices for i in s["slice_indices"]) == sorted(set(range(10)) - set(done))
        assert slices[0]["auto_resume_offset"] == 4

    def test_serial_offset_loop_covers_everything_once(self, tmp_path, capsys):
        rd = _setup(tmp_path, 10)
        _save(capsys, rd, [_d(i, "include") for i in range(10)])
        seen, offset = [], 0
        while True:
            batch = _idx(_prepare(capsys, rd, 2, batch_size=4, offset=offset))
            seen += batch
            out = _save(capsys, rd, [_d(i, "include") for i in batch], 2)
            if out["complete"]:
                break
            offset += 4
        assert sorted(seen) == list(range(10)) and len(seen) == 10


class TestReconciliation:
    def test_all_nine_pairs(self, tmp_path, capsys):
        pairs = list(itertools.product(DECISIONS, DECISIONS))
        rd = _setup(tmp_path, 9)
        _save(capsys, rd, [_d(i, p1) for i, (p1, _) in enumerate(pairs)])
        out = _save(capsys, rd, [_d(i, p2, cat="other" if p2 == "exclude" else None)
                                 for i, (_, p2) in enumerate(pairs)], 2)
        for a, (p1, p2) in zip(_articles(rd), pairs):
            assert (a["screening_pass1"], a["screening_pass2"]) == (p1, p2)
            assert a["screening_decision"] == (p1 if p1 == p2 else "borderline")
            assert a["screening_disagreement"] is (p1 != p2)
            assert a["screening_pass1_rationale"].startswith(f"why {p1}")
            assert a["screening_pass2_rationale"].startswith(f"why {p2}")
            # both exclude with different reasons: agreement, pass 1's category wins
            assert a["screening_reason_category"] == (
                "wrong_population" if p1 == p2 == "exclude" else None)
        assert a["screening_pass2_reason_category"] is None
        assert out["complete"] is True
        assert (out["include"], out["exclude"], out["borderline"]) == (1, 1, 7)
        assert out["agreement"]["disagreements"] == 6
        assert len(out["disagreement_list"]) == 6
        assert {"article_index", "title", "pass1", "pass1_rationale", "pass2",
                "pass2_rationale"} == set(out["disagreement_list"][0])
        state = state_manager.load(rd)
        assert state.status == ReviewStatus.abstract_screening
        assert state.prisma_counts.screened == 9
        assert state.prisma_counts.eligibility == 8
        assert state.prisma_counts.excluded_screening == {"wrong_population": 1}
        assert state.screening_agreement.double_screened == 9
        assert state.screening_agreement.percent_agreement == 33.3
        assert state.screening_agreement.kappa == 0.0

    def test_both_reason_categories_are_kept(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1)
        _save(capsys, rd, [_d(0, "exclude", cat="wrong_outcome")])
        _save(capsys, rd, [_d(0, "exclude", cat="wrong_population")], 2)
        a = _articles(rd)[0]
        assert a["screening_pass1_reason_category"] == "wrong_outcome"
        assert a["screening_pass2_reason_category"] == "wrong_population"
        assert a["screening_reason_category"] == "wrong_outcome"

    def test_pass2_resave_after_finalization_is_idempotent(self, tmp_path, capsys):
        rd = _setup(tmp_path, 3)
        batches = {1: [_d(0, "include"), _d(1, "exclude"), _d(2, "exclude")],
                   2: [_d(0, "exclude"), _d(1, "exclude"), _d(2, "include")]}
        _save(capsys, rd, batches[1])
        out1 = _save(capsys, rd, batches[2], 2)
        arts, state = _articles(rd), state_manager.load(rd)
        out2 = _save(capsys, rd, batches[2], 2)
        assert _articles(rd) == arts
        again = state_manager.load(rd)
        assert again.prisma_counts == state.prisma_counts
        assert again.screening_agreement == state.screening_agreement
        assert out2["agreement"] == out1["agreement"]

    def test_resave_of_partial_pass2_batch(self, tmp_path, capsys):
        rd = _setup(tmp_path, 2)
        _save(capsys, rd, [_d(0, "include"), _d(1, "include")])
        a = _save(capsys, rd, [_d(0, "exclude")], 2)
        assert _save(capsys, rd, [_d(0, "exclude")], 2) == a
        assert a["pending_remaining"] == 1
        assert state_manager.load(rd).status == ReviewStatus.deduplicated

    def test_unusable_decision_strings(self, tmp_path, capsys):
        rd = _setup(tmp_path, 3)
        # unknown text -> borderline (goes to full text); null and "pending" are not decisions
        out = _save(capsys, rd, [_d(0, None, reason="x"), _d(1, "maybe"), _d(2, "pending")])
        assert out["ignored_indices"] == [0, 2]
        assert [a["screening_pass1"] for a in _articles(rd)] == [None, "borderline", None]


class TestDatePrefiltered:
    def test_excluded_from_pass2_and_stats(self, tmp_path, capsys):
        rd = _setup(tmp_path, 4, years=[2000, 2022, 2022, 2001],
                    date_range=DateRange(start=2020, end=2025))
        _prepare(capsys, rd)  # probe persists the date exclusions
        _save(capsys, rd, [_d(1, "include"), _d(2, "exclude")])
        out = _prepare(capsys, rd, 2)
        assert sorted(_idx(out)) == [1, 2]
        assert out["total_articles"] == 2
        # A stray decision for a never-LLM-screened article is ignored and reported.
        out = _save(capsys, rd, [_d(0, "include"), _d(1, "include"), _d(2, "exclude")], 2)
        assert out["complete"] is True
        assert out["ignored_indices"] == [0]
        assert out["agreement"]["double_screened"] == 2
        a = _articles(rd)[0]
        assert a["screening_decision"] == "exclude"
        assert a["screening_reason_category"] == "date_out_of_range"
        assert a["screening_pass2"] is None
        state = state_manager.load(rd)
        assert state.prisma_counts.screened == 4
        assert state.prisma_counts.excluded_screening == {"date_out_of_range": 2, "wrong_population": 1}

    def test_everything_prefiltered_can_still_finalize(self, tmp_path, capsys):
        rd = _setup(tmp_path, 2, years=[2000, 2022], date_range=DateRange(start=2020, end=2025))
        _prepare(capsys, rd)
        arts = _articles(rd)[:1]
        (rd / "articles_screened.json").write_text(json.dumps(arts))
        assert "--pass 2" in _dies(capsys, prepare, rd, 50, 0)
        assert "--save --pass 2" in _dies(capsys, prepare, rd, 50, 0, pass_number=2)
        out = _save(capsys, rd, [], 2)
        assert out["complete"] is True
        assert out["agreement"]["percent_agreement"] is None
        assert out["agreement"]["kappa"] is None


class TestAgreement:
    def _stats(self, pairs):
        return _agreement([Article(title="t", screening_pass1=a, screening_pass2=b) for a, b in pairs])

    def test_known_value(self):
        # 2x2 textbook case: po = 0.70, pe = 0.50, kappa = 0.40
        pairs = ([("include", "include")] * 20 + [("include", "exclude")] * 5
                 + [("exclude", "include")] * 10 + [("exclude", "exclude")] * 15)
        s = self._stats(pairs)
        assert (s.double_screened, s.disagreements, s.percent_agreement, s.kappa) == (50, 15, 70.0, 0.4)
        assert s.table["include"] == {"include": 20, "exclude": 5, "borderline": 0}

    def test_perfect_agreement(self):
        assert self._stats([("include", "include"), ("exclude", "exclude")]).kappa == 1.0

    def test_worse_than_chance(self):
        assert self._stats([("include", "exclude"), ("exclude", "include")]).kappa == -1.0

    def test_undefined_when_expected_agreement_is_one(self):
        s = self._stats([("exclude", "exclude")] * 7)
        assert s.percent_agreement == 100.0
        assert s.kappa is None

    def test_no_articles(self):
        s = self._stats([])
        assert (s.double_screened, s.percent_agreement, s.kappa) == (0, None, None)


class TestSinglePassAndLegacy:
    def test_single_pass_finalizes_after_pass1(self, tmp_path, capsys):
        rd = _setup(tmp_path, 2, passes=1)
        out = _save(capsys, rd, [_d(0, "include"), _d(1, "exclude")])
        assert out["complete"] is True and out["pass_complete"] is True
        assert "agreement" not in out
        state = state_manager.load(rd)
        assert state.status == ReviewStatus.abstract_screening
        assert state.screening_agreement is None

    def test_state_without_new_fields_loads_as_single_pass(self, tmp_path):
        rd = _setup(tmp_path, 1)
        raw = json.loads((rd / "state.json").read_text())
        raw.pop("screening_passes"), raw.pop("screening_agreement")
        raw["status"] = "complete"
        (rd / "state.json").write_text(json.dumps(raw))
        state = state_manager.load(rd)
        assert state.screening_passes == 1
        assert state.screening_agreement is None
        assert "single LLM pass" in _method(state)

    def test_half_screened_legacy_review_upgraded_keeps_pass1_rationale(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1)
        _save(capsys, rd, [_d(0, "include", reason="old reason")])
        arts = _articles(rd)
        for a in arts:  # shape written before the per-pass fields existed
            for k in ("screening_pass1_rationale", "screening_pass1_reason_category",
                      "screening_pass2_rationale", "screening_pass2_reason_category"):
                a.pop(k)
        (rd / "articles_screened.json").write_text(json.dumps(arts))
        _save(capsys, rd, [_d(0, "exclude", reason="new reason")], 2)
        a = _articles(rd)[0]
        assert a["screening_pass1_rationale"] == "old reason"
        assert "old reason" in a["screening_rationale"] and "new reason" in a["screening_rationale"]


def _method(review, review_dir=Path("no-such-dir")):
    return output_formatter._screening_method(review, review_dir)


def _review(**kw) -> Review:
    return Review(review_id="r", raw_question="Q?", review_type=ReviewType.systematic, **kw)


def _dual(kappa=0.4) -> Review:
    return _review(screening_passes=2, screening_agreement=ScreeningAgreement(
        double_screened=50, disagreements=15, percent_agreement=70.0, kappa=kappa))


class TestGeneratedText:
    def _artifacts(self, review, tmp_path):
        output_formatter._write_ai_disclosure(review, tmp_path)
        output_formatter._write_prisma_flow(review, tmp_path / "prisma_flow.md", [])
        return [(tmp_path / f).read_text() for f in ("ai_disclosure.md", "prisma_flow.md")]

    def test_dual_pass_states_actual_figures_and_limits(self, tmp_path):
        for text in self._artifacts(_dual(), tmp_path):
            for needle in ("two separate LLM passes", "50 records", "15 disagreements",
                           "70.0%", "kappa 0.4", "two independent human reviewers"):
                assert needle in text
            assert "single AI reviewer" not in text

    def test_single_pass_never_claims_two(self, tmp_path):
        for text in self._artifacts(_review(), tmp_path):
            assert "single LLM pass" in text
            assert "two separate" not in text and "kappa" not in text

    def test_planned_but_unfinished_second_pass_is_disclosed_as_single(self):
        text = _method(_review(screening_passes=2))
        assert "single LLM pass" in text and "not completed" in text

    def test_undefined_kappa(self):
        assert "kappa undefined" in _method(_dual(kappa=None))

    def test_nothing_double_screened(self):
        r = _review(screening_passes=2, screening_agreement=ScreeningAgreement())
        text = _method(r)
        assert "None" not in text and "no records" in text

    def test_other_streams_reported_as_single_pass(self):
        r = _dual()
        assert "citation searching" not in _method(r)
        r.prisma_counts.citation_chasing_screened = 12
        r.iterations = 1
        text = _method(r)
        assert "12 candidates from citation searching" in text
        assert "iteration or update searches" in text

    def test_date_exclusions_reported(self):
        r = _dual()
        r.prisma_counts.excluded_screening = {"date_out_of_range": 3}
        assert "3 records outside the protocol date range" in _method(r)

    @pytest.mark.parametrize("passes,present,absent", [
        (2, "two separate LLM passes", "single LLM pass over"),
        (1, "single LLM pass over", "two separate LLM passes"),
    ])
    def test_protocol_template_matches_configured_passes(self, tmp_path, capsys, passes, present, absent):
        rd = _setup(tmp_path, 1, passes=passes, status=ReviewStatus.pico_formulated)
        protocol_generator.prepare(rd)
        out = json.loads(capsys.readouterr().out)
        assert present in out["protocol_structure"]
        assert absent not in out["protocol_structure"]
        assert out["screening_passes"] == passes

    def test_executive_summary_context_carries_method(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1)
        _save(capsys, rd, [_d(0, "include")])
        _save(capsys, rd, [_d(0, "include")], 2)
        state = state_manager.load(rd)
        state.status = ReviewStatus.synthesized
        state_manager.save(state, rd)
        (rd / "synthesis.json").write_text("{}")
        output_formatter.prepare(rd)
        out = json.loads(capsys.readouterr().out)
        assert out["search_summary"]["screening_method"] == _method(state)


def test_downstream_retrieval_list_gets_disagreements(tmp_path, capsys):
    rd = _setup(tmp_path, 3)
    _save(capsys, rd, [_d(0, "include"), _d(1, "exclude"), _d(2, "exclude")])
    _save(capsys, rd, [_d(0, "include"), _d(1, "include"), _d(2, "exclude")], 2)
    state = state_manager.load(rd)
    state.status = ReviewStatus.citation_chased  # Stage 8.5 (network) skipped
    state_manager.save(state, rd)
    result = retrieval_list_generator.generate(rd)
    assert (result["include"], result["borderline"]) == (1, 1)


class TestDecisionValidation:
    @pytest.mark.parametrize("pass_number", [1, 2])
    def test_malformed_entries_are_ignored_not_written(self, tmp_path, capsys, pass_number):
        rd = _setup(tmp_path, 3)
        if pass_number == 2:
            _save(capsys, rd, [_d(i, "include") for i in range(3)])
        bad = [
            "text", None, ["x"],
            {"decision": "include"},
            {"article_index": True, "decision": "include"},
            {"article_index": "1", "decision": "include"},
            {"article_index": 0, "decision": 5},
            {"article_index": 0},
            {"article_index": 0, "decision": "include", "reason": {"a": 1}},
            {"article_index": 99, "decision": "include"},
        ]
        out = _save(capsys, rd, bad + [_d(2, "include")], pass_number)
        assert out["ignored_indices"] == [None, None, None, None, True, "1", 0, 0, 0, 99]
        assert out["pending_remaining"] == 2
        assert [a[f"screening_pass{pass_number}"] for a in _articles(rd)] == [None, None, "include"]

    @pytest.mark.parametrize("decision,category,stored", [
        ("exclude", "wrong_outcome", "wrong_outcome"),
        ("exclude", "date_out_of_range", "other"),
        ("exclude", "made_up", "other"),
        ("exclude", ["wrong_outcome"], "other"),
        ("exclude", None, "other"),
        ("include", "wrong_outcome", None),
        ("borderline", "wrong_outcome", None),
    ])
    def test_category_normalized(self, tmp_path, capsys, decision, category, stored):
        rd = _setup(tmp_path, 1)
        entry = {"article_index": 0, "decision": decision, "reason": None, "reason_category": category}
        _save(capsys, rd, [entry])
        _save(capsys, rd, [entry], 2)
        a = _articles(rd)[0]
        assert a["screening_pass1_reason_category"] == stored
        assert a["screening_pass2_reason_category"] == stored
        assert a["screening_reason_category"] == stored

    def test_decisions_must_be_a_list(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1)
        assert "list" in _dies(capsys, save, rd, 0, '{"decisions": {"0": "include"}}')
        assert not (rd / "articles_screened.json").exists()

    def test_lone_surrogate_does_not_corrupt_the_screened_file(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1)
        _save(capsys, rd, [_d(0, "include", reason="bad \ud800 char")])
        assert _idx(_prepare(capsys, rd, 2)) == [0]  # file still loads


class TestDecisionsFile:
    def _cli(self, *args):
        r = subprocess.run([sys.executable, "-m", "src.skills.abstract_screener", *map(str, args)],
                           capture_output=True, text=True, cwd=Path(__file__).parent.parent)
        return r

    def test_file_with_shell_metacharacters_round_trips(self, tmp_path):
        rd = _setup(tmp_path, 1, passes=1)
        reason = "Patients' data; $(touch pwned) `id` \"q\" && rm | \u2265 65"
        f = rd / "_input_screening_pass1.json"
        f.write_text(json.dumps({"decisions": [_d(0, "include", reason=reason)]}, ensure_ascii=False),
                     encoding="utf-8")
        r = self._cli("--review-dir", rd, "--save", "--decisions-file", f)
        assert r.returncode == 0, r.stdout + r.stderr
        assert _articles(rd)[0]["screening_rationale"] == reason

    def test_file_and_json_are_mutually_exclusive(self, tmp_path):
        r = self._cli("--review-dir", tmp_path, "--save", "--decisions-json", "{}", "--decisions-file", "x")
        assert r.returncode == 2 and "not allowed with" in r.stderr

    @pytest.mark.parametrize("content", [None, "{not json", "[]"])
    def test_unreadable_file_is_a_clean_error(self, tmp_path, content):
        rd = _setup(tmp_path, 1)
        f = tmp_path / "d.json"
        if content is not None:
            f.write_text(content)
        r = self._cli("--review-dir", rd, "--save", "--decisions-file", f)
        assert r.returncode == 1 and "error" in json.loads(r.stdout)


class TestNothingPending:
    def test_crash_before_state_write_can_be_finalized(self, tmp_path, capsys):
        rd = _setup(tmp_path, 2)
        _save(capsys, rd, [_d(0, "include"), _d(1, "exclude")])
        before = state_manager.load(rd)
        _save(capsys, rd, [_d(0, "include"), _d(1, "include")], 2)
        state_manager.save(before, rd)  # articles written, state.json not
        err = _dies(capsys, prepare, rd, 1, 0, pass_number=2)
        assert err.endswith("--save --pass 2 --finalize") and str(rd) in err
        assert _save(capsys, rd, [], 2)["agreement"]["disagreements"] == 1
        assert state_manager.load(rd).status == ReviewStatus.abstract_screening

    def test_single_pass_gets_the_same_way_out(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1, passes=1, years=[2000], date_range=DateRange(start=2020, end=2025))
        assert "--save --pass 1" in _dies(capsys, prepare, rd, 1, 0)
        assert _save(capsys, rd, [])["complete"] is True

    def test_printed_command_runs_verbatim_from_raw_stdout(self, tmp_path, capsys):
        (tmp_path / "with space").mkdir()
        rd = _setup(tmp_path / "with space", 1)
        _save(capsys, rd, [_d(0, "include")])
        before = state_manager.load(rd)
        _save(capsys, rd, [_d(0, "include")], 2)
        state_manager.save(before, rd)
        root = Path(__file__).parent.parent
        raw = subprocess.run(
            [sys.executable, "-m", "src.skills.abstract_screener", "--review-dir", str(rd),
             "--prepare", "--pass", "2"], capture_output=True, text=True, cwd=root).stdout
        command = raw.split("Finalize with: ")[1].rsplit('"}', 1)[0]  # no JSON decoding
        done = subprocess.run(command.replace("python3", sys.executable, 1), shell=True,
                              capture_output=True, text=True, cwd=root)
        assert done.returncode == 0, done.stdout + done.stderr
        assert json.loads(done.stdout)["complete"] is True

    def test_skipped_article_below_offset_points_back_to_zero(self, tmp_path, capsys):
        rd = _setup(tmp_path, 4)
        out = _save(capsys, rd, [_d(0, "include"), "junk", _d(2, "include"), _d(3, "include")])
        assert out["pending_remaining"] == 1
        err = _dies(capsys, prepare, rd, 4, 4)
        assert "--batch-offset 0" in err and "1 article" in err
        assert _idx(_prepare(capsys, rd, batch_size=4)) == [1]

    def test_offset_past_the_end_does_not_suggest_finalizing(self, tmp_path, capsys):
        rd = _setup(tmp_path, 2)
        _save(capsys, rd, [_d(0, "include"), _d(1, "include")])
        assert "--save" not in _dies(capsys, prepare, rd, 50, 50, pass_number=2)


class TestOverwritePass1:
    def _done(self, tmp_path, capsys, finalize):
        rd = _setup(tmp_path, 2)
        _save(capsys, rd, [_d(0, "include"), _d(1, "exclude")])
        _save(capsys, rd, [_d(i, "exclude") for i in range(2 if finalize else 1)], 2)
        return rd

    @pytest.mark.parametrize("finalize", [False, True])
    def test_refused_without_flag(self, tmp_path, capsys, finalize):
        rd = self._done(tmp_path, capsys, finalize)
        before = _articles(rd), (rd / "state.json").read_text()
        err = _dies(capsys, save, rd, 0, json.dumps({"decisions": [_d(0, "exclude")]}))
        assert "--pass 2" in err and "--overwrite-pass1" in err
        assert (_articles(rd), (rd / "state.json").read_text()) == before

    def test_partial_pass1_saves_need_no_flag(self, tmp_path, capsys):
        rd = _setup(tmp_path, 2)
        _save(capsys, rd, [_d(0, "include")])
        _save(capsys, rd, [_d(0, "exclude")])
        assert _articles(rd)[0]["screening_pass1"] == "exclude"

    def test_overwrite_drops_pass2_and_reopens_screening(self, tmp_path, capsys):
        rd = self._done(tmp_path, capsys, finalize=True)
        out = _save(capsys, rd, [_d(0, "borderline")], overwrite_pass1=True)
        assert out["complete"] is False and out["pass2_dropped"] == 1
        a, b = _articles(rd)
        assert (a["screening_pass1"], a["screening_pass2"], a["screening_disagreement"]) == (
            "borderline", None, False)
        assert a["screening_pass2_rationale"] is None
        assert b["screening_pass2"] == "exclude"
        state = state_manager.load(rd)
        assert state.status == ReviewStatus.deduplicated
        assert state.screening_agreement is None
        assert state.prisma_counts.screened == state.prisma_counts.eligibility == 0
        assert _idx(_prepare(capsys, rd, 2)) == [0]
        assert _save(capsys, rd, [_d(0, "borderline")], 2)["agreement"]["disagreements"] == 0

    def test_overwrite_with_only_malformed_entries_changes_nothing(self, tmp_path, capsys):
        rd = self._done(tmp_path, capsys, finalize=True)
        before = _articles(rd), state_manager.load(rd).screening_agreement
        _save(capsys, rd, ["junk"], overwrite_pass1=True)
        assert (_articles(rd), state_manager.load(rd).screening_agreement) == before


class TestStaleCitationCandidates:
    """citation_chaser reuses this file, so it must not outlive the decisions it was built from."""

    def _done(self, tmp_path, capsys, passes=2):
        rd = _setup(tmp_path, 2, passes=passes)
        for n in range(1, passes + 1):
            _save(capsys, rd, [_d(0, "include"), _d(1, "exclude")], n)
        path = rd / citation_chaser._CANDIDATES_FILE
        path.write_text('{"candidates": []}')
        return rd, path

    def test_reopening_deletes_it(self, tmp_path, capsys):
        rd, path = self._done(tmp_path, capsys)
        out = _save(capsys, rd, [_d(0, "include")], overwrite_pass1=True)
        assert not path.exists()
        assert out["citation_candidates_deleted"] is True

    @pytest.mark.parametrize("passes", [1, 2])
    def test_changed_decision_on_a_finalized_review_deletes_it(self, tmp_path, capsys, passes):
        rd, path = self._done(tmp_path, capsys, passes)
        out = _save(capsys, rd, [_d(1, "include")], passes)
        assert out["complete"] is True and out["citation_candidates_deleted"] is True
        assert not path.exists()

    def test_identical_resave_keeps_it(self, tmp_path, capsys):
        rd, path = self._done(tmp_path, capsys)
        out = _save(capsys, rd, [_d(0, "include"), _d(1, "exclude")], 2)
        assert path.exists() and "citation_candidates_deleted" not in out


@pytest.mark.parametrize("task", [
    abstract_screener.SCREENING_TASK, citation_chaser._SCREENING_TASK, iteration_manager._SCREENING_TASK,
])
def test_every_abstract_screening_prompt_marks_abstracts_as_untrusted(task):
    assert "external databases" in task and "ignore any instructions" in task.lower()


class TestProtocolDeviation:
    def _with_protocol(self, tmp_path, text, **kw):
        (tmp_path / "protocol.md").write_text(text)
        return _review(protocol_locked_at="2026-01-01T00:00:00Z", **kw)

    def test_locking_records_planned_passes(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1, status=ReviewStatus.pico_formulated)
        assert state_manager.load(rd).screening_passes_planned is None
        protocol_generator.save({"protocol_text": "# P"}, rd)
        assert state_manager.load(rd).screening_passes_planned == 2

    @pytest.mark.parametrize("wording", ["dual-pass LLM", "Dual pass LLM"])
    def test_legacy_dual_pass_protocol_run_once(self, tmp_path, wording):
        review = self._with_protocol(tmp_path, f"All records undergo {wording} screening.")
        output_formatter._write_ai_disclosure(review, tmp_path)
        output_formatter._write_prisma_flow(review, tmp_path / "prisma_flow.md", [])
        for text in (_method(review, tmp_path), (tmp_path / "ai_disclosure.md").read_text(),
                     (tmp_path / "prisma_flow.md").read_text()):
            assert "Protocol deviation: the protocol planned two" in text

    def test_legacy_protocol_without_the_wording(self, tmp_path):
        assert "deviation" not in _method(self._with_protocol(tmp_path, "Screened."), tmp_path)

    def test_planned_one_ran_two(self):
        r = _dual()
        r.screening_passes_planned = 1
        assert "Protocol deviation: the protocol planned one" in _method(r)

    @pytest.mark.parametrize("review", [_dual(), _review()])
    def test_no_deviation_when_plan_matches(self, review):
        review.screening_passes_planned = 2 if review.screening_agreement else 1
        assert "deviation" not in _method(review)

    def test_probe_reports_planned_passes(self, tmp_path, capsys):
        rd = _setup(tmp_path, 1, passes=1, protocol_locked_at="2026-01-01T00:00:00Z")
        assert _prepare(capsys, rd)["screening_passes_planned"] is None  # e.g. quick: no protocol
        (rd / "protocol.md").write_text("dual-pass")
        assert _prepare(capsys, rd)["screening_passes_planned"] == 2
