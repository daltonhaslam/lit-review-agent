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
