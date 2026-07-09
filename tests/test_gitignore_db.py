"""Table-driven tests for the gitignore -> Unison ignore converter."""

import pytest

from unisonmaster.gitignore_db import convert


# (gitignore line, expected patterns, negations, unsupported)
CASES = [
    # blank / comment: dropped silently
    ("", [], 0, 0),
    ("   ", [], 0, 0),
    ("# a comment", [], 0, 0),
    # negation: skipped, counted
    ("!keep.me", [], 1, 0),
    # dir-only trailing slash: stripped
    ("build/", ["Name build"], 0, 0),
    ("docs/build/", ["Path docs/build"], 0, 0),
    # **/x single segment -> Name
    ("**/node_modules", ["Name node_modules"], 0, 0),
    # x/** -> Path (contents of a dir: ignore the dir)
    ("dist/**", ["Path dist"], 0, 0),
    # no slash -> Name, unison globs pass through
    ("*.py[cod]", ["Name *.py[cod]"], 0, 0),
    ("?emp", ["Name ?emp"], 0, 0),
    # anchored (leading slash stripped) -> Path
    ("/coverage.xml", ["Path coverage.xml"], 0, 0),
    ("a/b.txt", ["Path a/b.txt"], 0, 0),
    # leftover ** not expressible -> unsupported
    ("a/**/b", [], 0, 1),
    ("**/logs/debug.log", [], 0, 1),
    # escapes unescaped to the literal
    ("\\#literal", ["Name #literal"], 0, 0),
    ("\\!literal", ["Name !literal"], 0, 0),
    # a bare slash reduces to nothing: dropped
    ("/", [], 0, 0),
]


@pytest.mark.parametrize("line,patterns,negations,unsupported", CASES)
def test_single_line(line, patterns, negations, unsupported):
    assert convert(line) == (patterns, negations, unsupported)


def test_duplicates_dropped_order_preserved():
    text = "b.log\na.log\nb.log\n**/a.log\n"
    patterns, negations, unsupported = convert(text)
    assert patterns == ["Name b.log", "Name a.log"]
    assert (negations, unsupported) == (0, 0)


def test_realistic_template_mix():
    text = (
        "# Byte-compiled files\n"
        "__pycache__/\n"
        "*.py[cod]\n"
        "\n"
        "!important.pyc\n"
        "build/**/tmp\n"
        "/dist/\n"
    )
    patterns, negations, unsupported = convert(text)
    assert patterns == ["Name __pycache__", "Name *.py[cod]", "Path dist"]
    assert negations == 1
    assert unsupported == 1
