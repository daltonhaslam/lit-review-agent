"""add_text_option: every JSON/text option has a --*-file twin that keeps text out of the shell."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.agent import state
from src.models.article import Article
from src.models.review import Review, ReviewStatus
from src.skills._base import add_text_option

ROOT = Path(__file__).parent.parent
HOSTILE = "Patients' \"data\"; $(touch PWNED) `touch PWNED` && touch PWNED | ≥65 \\ {x}"

OPTIONS = [
    ("abstract_screener", "--decisions-file"), ("citation_chaser", "--input-file"),
    ("data_extractor", "--input-file"), ("fulltext_assessor", "--input-file"),
    ("gap_analyzer", "--input-file"), ("iteration_manager", "--decisions-file"),
    ("output_formatter", "--input-file"), ("output_formatter", "--runlog-issues-file"),
    ("output_formatter", "--runlog-notes-file"), ("pico_refiner", "--answers-file"),
    ("pico_refiner", "--input-file"), ("protocol_generator", "--input-file"),
    ("quality_appraiser", "--input-file"), ("query_builder", "--input-file"),
    ("review_type_classifier", "--input-file"), ("synthesizer", "--input-file"),
]


def _parser(**kw) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    add_text_option(parser, "--input-json", **kw)
    return parser


def test_file_value_lands_where_the_inline_value_would(tmp_path):
    f = tmp_path / "in.json"
    f.write_text(HOSTILE + "\n", encoding="utf-8")
    assert _parser().parse_args(["--input-file", str(f)]).input_json == HOSTILE
    assert _parser().parse_args(["--input-json", "x"]).input_json == "x"


def test_default_is_kept_when_neither_is_given():
    assert _parser().parse_args([]).input_json is None
    args = _parser(default="none").parse_args([])
    assert vars(args) == {"input_json": "none"}


def test_twins_are_mutually_exclusive(tmp_path, capsys):
    f = tmp_path / "in.json"
    f.write_text("{}")
    with pytest.raises(SystemExit):
        _parser().parse_args(["--input-json", "{}", "--input-file", str(f)])
    assert "not allowed with" in capsys.readouterr().err


@pytest.mark.parametrize("content", [None, b"\xff\xfe"])
def test_unreadable_file_is_a_json_error(tmp_path, capsys, content):
    f = tmp_path / "in.json"
    if content is not None:
        f.write_bytes(content)
    with pytest.raises(SystemExit) as exc:
        _parser().parse_args(["--input-file", str(f)])
    assert exc.value.code == 1
    assert "--input-file" in json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize("module,option", OPTIONS)
def test_every_script_offers_the_twin(module, option):
    out = subprocess.run([sys.executable, "-m", f"src.skills.{module}", "--help"],
                         capture_output=True, text=True, cwd=ROOT, env={**os.environ, "COLUMNS": "200"})
    assert f"{option} PATH" in out.stdout


def test_no_script_adds_a_text_option_without_the_twin():
    for path in (ROOT / "src").rglob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            assert not ("add_argument(" in line and ("-json" in line or "--runlog-issues" in line
                        or "--runlog-notes" in line)), f"{path.name}: {line.strip()}"


# --- _input_* scratch files are used up by the command that reads them -----------------------

def test_scratch_file_is_consumed(tmp_path):
    f = tmp_path / "_input_x.json"
    used = tmp_path / "_input_x.json.used"
    for text in ("one", "two"):  # the second round overwrites the older .used
        f.write_text(text)
        assert _parser().parse_args(["--input-file", str(f)]).input_json == text
        assert not f.exists() and used.read_text() == text


def test_other_file_names_are_left_alone(tmp_path):
    f = tmp_path / "mine.json"
    f.write_text("{}")
    _parser().parse_args(["--input-file", str(f)])
    assert [p.name for p in tmp_path.iterdir()] == ["mine.json"]


def test_rerun_without_a_fresh_write_says_what_to_do(tmp_path, capsys):
    f = tmp_path / "_input_x.json"
    f.write_text("{}")
    _parser().parse_args(["--input-file", str(f)])
    with pytest.raises(SystemExit) as exc:
        _parser().parse_args(["--input-file", str(f)])
    assert exc.value.code == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert "Cannot read --input-file" in error and "Write it first" in error and "even if" in error


def test_unreadable_scratch_file_is_not_consumed(tmp_path):
    f = tmp_path / "_input_x.json"
    f.write_bytes(b"\xff\xfe")
    with pytest.raises(SystemExit):
        _parser().parse_args(["--input-file", str(f)])
    assert f.exists()


def test_update_run_cannot_resave_the_original_extractions(tmp_path):
    """The update adds article 7; the extractions file of the original 6 must not be saved again."""
    def articles(n):
        return [Article(title=f"T{i}", abstract="A", pmid=str(i)).model_dump(mode="json") for i in range(n)]

    def save():
        r = subprocess.run([sys.executable, "-m", "src.skills.data_extractor", "--review-dir", str(tmp_path),
                            "--save", "--batch-size", "50", "--offset", "0", "--input-file", str(scratch)],
                           capture_output=True, text=True, cwd=ROOT)
        return r.returncode, json.loads(r.stdout)

    def write(n):
        scratch.write_text(json.dumps({"extractions": [
            {"orig_idx": i, "study_design": "RCT", "author_conclusions": f"C{i}"} for i in range(n)]}))

    included = tmp_path / "articles_included.json"
    scratch = tmp_path / "_input_extractions.json"
    review = Review(review_id="r", raw_question="q", status=ReviewStatus.fulltext_assessed)
    included.write_text(json.dumps(articles(6)))
    state.save(review, tmp_path)
    write(6)
    assert save()[0] == 0

    review.status = ReviewStatus.fulltext_assessed
    state.save(review, tmp_path)
    included.write_text(json.dumps(json.loads(included.read_text()) + articles(7)[6:]))
    before = included.read_text(), (tmp_path / "state.json").read_text()
    code, out = save()
    assert code == 1 and "Write it first" in out["error"]
    assert (included.read_text(), (tmp_path / "state.json").read_text()) == before

    write(7)
    assert save()[0] == 0
    assert json.loads(included.read_text())[6]["author_conclusions"] == "C6"
