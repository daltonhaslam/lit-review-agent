"""Checks on skills/*.md: valid YAML frontmatter, and no free text in shell commands."""
from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path

import pytest
import yaml

SKILLS_DIR = Path(__file__).parent.parent / "skills"
SKILL_FILES = list(SKILLS_DIR.glob("*.md"))


def _parse_frontmatter(skill_file: Path) -> dict:
    content = skill_file.read_text()
    match = re.match(r"^---\n(.*?)\n---", content, re.DOTALL)
    if not match:
        pytest.fail(f"{skill_file.name}: could not parse YAML frontmatter block")
    meta = yaml.safe_load(match.group(1))
    if not isinstance(meta, dict):
        pytest.fail(f"{skill_file.name}: frontmatter is not a YAML mapping")
    return meta


@pytest.mark.parametrize("skill_file", SKILL_FILES, ids=[f.name for f in SKILL_FILES])
def test_skill_file_frontmatter_parses(skill_file: Path) -> None:
    _parse_frontmatter(skill_file)


@pytest.mark.parametrize("skill_file", SKILL_FILES, ids=[f.name for f in SKILL_FILES])
def test_skill_file_has_name_and_description(skill_file: Path) -> None:
    meta = _parse_frontmatter(skill_file)
    assert "name" in meta, f"{skill_file.name}: frontmatter missing 'name' key"
    assert "description" in meta, f"{skill_file.name}: frontmatter missing 'description' key"


@pytest.mark.parametrize("skill_file", SKILL_FILES, ids=[f.name for f in SKILL_FILES])
def test_skill_file_name_is_valid_slug(skill_file: Path) -> None:
    meta = _parse_frontmatter(skill_file)
    name = meta.get("name", "")
    assert re.match(r"^[a-z0-9-]+$", name), (
        f"{skill_file.name}: 'name' must be a lowercase slug (letters, digits, hyphens); got {name!r}"
    )


# ---------------------------------------------------------------------------
# No free text in shell commands or heredoc source
#
# LLM, user and paper-derived text must reach scripts through a file written with the Write tool.
# Pasted into a command it breaks on an apostrophe or runs as shell/Python code. The check is an
# allowlist: a new placeholder or quoted argument fails until someone decides it is safe.
# ---------------------------------------------------------------------------

# Integers, and names built from the slug (letters, digits, hyphens) or read from pandoc.
SAFE_PLACEHOLDERS = {"SLUG", "CURRENT_OFFSET", "Y", "VERSION", "PDF_FILENAME", "DOCX_FILENAME"}
SAFE_QUOTED = {
    "EOF", "Google Chrome", r"\n", r"\0", '{"decisions": []}', "package.md", "_package_audit.json",
    "{VERSION}", "{PDF_FILENAME}", "{DOCX_FILENAME}",
}
_FENCE = re.compile(r"^( *)```(\w*)\n(.*?)^\1```", re.MULTILINE | re.DOTALL)
_HEREDOC = re.compile(r"<<-?\s*(\S+)[^\n]*\n(.*?)^\s*EOF\s*$", re.MULTILINE | re.DOTALL)


def _free_text_problems(markdown: str) -> list[str]:
    problems = []
    for line in markdown.splitlines():  # prose too: inline examples get copied
        for option in re.findall(r"--[a-z-]+-(?:json|issues|notes)\b(?!-)(.*)", line):
            if not option.startswith(""" '{"decisions": []}'"""):
                problems.append(f"inline text option: {line.strip()}")
    for _, lang, block in _FENCE.findall(markdown):
        if lang not in ("bash", "sh", "zsh", "shell") and "python3 " not in block:
            continue
        for delimiter, body in _HEREDOC.findall(block):
            if delimiter != "'EOF'":
                problems.append(f"heredoc delimiter must be 'EOF' in quotes: {delimiter}")
            problems += _heredoc_problems(textwrap.dedent(body))
        shell = _HEREDOC.sub("<<'EOF'\n", block)
        shell = re.sub(r"^\s*#.*$", "", shell, flags=re.MULTILINE)
        for quoted in re.findall(r"'([^'\n]*)'|\"([^\"\n]*)\"", shell):
            if "".join(quoted) not in SAFE_QUOTED:
                problems.append(f"quoted shell argument: {''.join(quoted)}")
        unquoted = shell.replace("""'{"decisions": []}'""", "")
        for name in re.findall(r"\{([^{}\n]*)\}", unquoted):
            if name not in SAFE_PLACEHOLDERS:
                problems.append(f"shell placeholder: {{{name}}}")
        problems += [f"shell placeholder: {p}" for p in re.findall(r"<[A-Za-z][^<>\n]*>", unquoted)]
    return problems


def _heredoc_problems(source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"heredoc is not valid Python: {exc}"]
    in_fstring = {id(c) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for c in ast.walk(n)}
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in in_fstring:
            for name in re.findall(r"\{([^{}\n]*)\}|<[A-Za-z][^<>\n]*>", node.value):
                if name != "SLUG":
                    problems.append(f"heredoc placeholder: {node.value!r}")
        elif isinstance(node, ast.Set):  # a bare {QUESTION} parses as a set
            problems.append("heredoc placeholder outside a string")
        elif isinstance(node, ast.JoinedStr):
            names = [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]
            problems += [f"heredoc placeholder: {{{n}}}" for n in names if n.isupper()]
    return problems


@pytest.mark.parametrize("skill_file", SKILL_FILES, ids=[f.name for f in SKILL_FILES])
def test_no_free_text_in_shell_or_heredoc(skill_file: Path) -> None:
    assert _free_text_problems(skill_file.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("bad", [
    "```bash\nx --save --input-json '{FULL_PICO_JSON}'\n```",
    "```bash\nx --save \\\n  --decisions-json '{\"decisions\": [...]}'\n```",
    "Pass `--input-json '{...}'` to the script.",
    "```bash\nx --runlog-notes '{any notes}'\n```",
    "```bash\nx --title {TITLE}\n```",
    "```bash\nx --title <title>\n```",
    "```\npython3 -m x --title \"some words\"\n```",
    "```bash\nopen -a \"Google Chrome\" \"URL1\"\n```",
    "  ```bash\n  python3 - <<'EOF'\n  q = \"{QUESTION}\"\n  EOF\n  ```",
    "```bash\npython3 - <<'EOF'\nq = '''{question}'''\nEOF\n```",
    "```bash\npython3 - <<'EOF'\nq = \"<question>\"\nEOF\n```",
    "```bash\npython3 - <<'EOF'\nq = f\"{QUESTION}\"\nEOF\n```",
    "```bash\npython3 - <<'EOF'\nq = {QUESTION}\nEOF\n```",
    "```bash\npython3 - <<EOF\nq = 1\nEOF\n```",
])
def test_free_text_check_catches(bad: str) -> None:
    assert _free_text_problems(bad)


def _input_file_uses(text: str) -> list[tuple[str, str]]:
    """(scratch file, step that reads it) for every command that takes a --*-file."""
    uses = []
    for _, _, block in _FENCE.findall(text):
        for command in block.replace("\\\n", " ").splitlines():
            module = re.search(r"src\.skills\.(\w+)", command)
            scope = " ".join(re.findall(r"--iteration-only|--pass 2", command))
            for option, path in re.findall(r"(--[a-z0-9-]+-file) (\S+)", command):
                uses.append((path, f"{module.group(1)} {option} {scope}"))
    return uses


def test_scratch_files_are_distinct_per_step_and_gitignored() -> None:
    steps: dict[str, set[str]] = {}
    for skill_file in SKILL_FILES:
        text = skill_file.read_text(encoding="utf-8")
        for path, step in _input_file_uses(text):
            steps.setdefault(path, set()).add(step)
            assert re.fullmatch(r"reviews/\{SLUG\}/_input_[a-z0-9_]+\.(json|txt)", path), path
        # every scratch name mentioned anywhere carries the ignored prefix
        assert not re.findall(r"_decisions_pass\d", text)
    assert len(steps) > 15
    assert {p: s for p, s in steps.items() if len(s) > 1} == {}
    ignored = (SKILLS_DIR.parent / ".gitignore").read_text().splitlines()
    assert ignored.index("reviews/*/_input_*") > ignored.index("!reviews/demo-*/")


def _stale_input_problems(markdown: str) -> list[str]:
    """Commands that could read a scratch file left over from an earlier run.

    A fence that reads one holds that single command, and the prose since the previous shell
    fence says to Write the file. Heredocs read it with read_input_file, which uses it up.
    """
    problems = []
    prose_start = 0
    for fence in _FENCE.finditer(markdown):
        lang, block = fence.group(2), fence.group(3)
        if lang not in ("bash", "sh", "zsh", "shell") and "python3 " not in block:
            continue
        prose = markdown[prose_start:fence.start()]
        prose_start = fence.end()
        names = set(re.findall(r"--[a-z0-9-]+-file \S*?(_input_\w+\.\w+)", block))
        for _, body in _HEREDOC.findall(block):
            for line in body.splitlines():
                name = re.search(r"_input_\w+\.\w+", line)
                if name and "write_text(" not in line:
                    names.add(name.group())
                    if "read_input_file(" not in line:
                        problems.append(f"heredoc does not use up {name.group()}")
        if names and len(re.findall(r"\bpython3 ", block)) > 1:
            problems.append(f"{sorted(names)} read in a fence with another command")
        problems += [f"no step before the fence writes {n}" for n in sorted(names) if n not in prose]
    return problems


@pytest.mark.parametrize("skill_file", SKILL_FILES, ids=[f.name for f in SKILL_FILES])
def test_scratch_files_are_written_between_prepare_and_save(skill_file: Path) -> None:
    assert _stale_input_problems(skill_file.read_text(encoding="utf-8")) == []


_SAVE = "python3 -m x --save --input-file reviews/{SLUG}/_input_x.json\n"


@pytest.mark.parametrize("bad", [
    f"Write `_input_x.json`:\n```bash\npython3 -m x --prepare\n# Write _input_x.json\n{_SAVE}```",
    f"```bash\npython3 -m x --prepare\n```\nThen save:\n```bash\n{_SAVE}```",
    f"Write `_input_x.json`.\n```bash\npython3 -m x --prepare\n```\n```bash\n{_SAVE}```",
    "Write `_input_x.json`.\n```bash\npython3 - <<'EOF'\nq = (rd / \"_input_x.json\").read_text()\nEOF\n```",
])
def test_stale_input_check_catches(bad: str) -> None:
    assert _stale_input_problems(bad)


def test_stale_input_check_accepts_split_fences() -> None:
    assert _stale_input_problems(
        f"```bash\npython3 -m x --prepare\n```\nWrite `_input_x.json`, then run:\n```bash\n{_SAVE}```") == []


@pytest.mark.parametrize("skill_file", SKILL_FILES, ids=[f.name for f in SKILL_FILES])
def test_every_skill_states_the_slug_rule(skill_file: Path) -> None:
    text = skill_file.read_text(encoding="utf-8")
    rule = re.search(r"it must match `(\^\S+\$)`", text)
    assert rule, "no slug rule"
    for slug in ("icu-mobility-2026-04", "a.b_c", "7x"):
        assert re.match(rule.group(1), slug)
    for slug in (".", "..", "../x", "-rf", "_x", "", "a b", "a;b", "a/b", "$(x)"):
        assert not re.match(rule.group(1), slug)
