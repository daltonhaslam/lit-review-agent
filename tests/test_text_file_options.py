"""add_text_option: every JSON/text option has a --*-file twin that keeps text out of the shell."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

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
