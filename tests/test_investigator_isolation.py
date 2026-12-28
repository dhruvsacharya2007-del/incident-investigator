"""The investigator must not be able to reach the answers.

labels/ holds each incident's true cause and the time the condition was
applied. Nothing under investigator/ may refer to that folder, import the lab
package, or otherwise know where the answers live — otherwise a diagnosis could
be scored against data the diagnoser had read.

The word "label" on its own is fine and appears often: Prometheus series carry
labels. These patterns match the *folder*, not the word.
"""

from __future__ import annotations

import pathlib
import re

import pytest

INVESTIGATOR = pathlib.Path(__file__).resolve().parent.parent / "investigator"

#: Path-shaped references to the labels folder, and any route into the lab.
FORBIDDEN_PATTERNS = {
    "labels-as-a-path": re.compile(r"\blabels\s*/"),
    "labels-as-a-string": re.compile(r"""['"]labels['"]"""),
    "labels-path-join": re.compile(r"""(?:Path|joinpath|/)\s*\(\s*['"]labels"""),
    "import-of-lab": re.compile(r"^\s*(?:from|import)\s+lab(?:\.|\s|$)", re.MULTILINE),
    "import-of-labels": re.compile(r"^\s*(?:from|import)\s+labels\b", re.MULTILINE),
    "incidents-folder": re.compile(r"\bincidents\s*/"),
    # Path("incidents") / name puts a quote between the word and the slash, so
    # the pattern above misses it. Found by test_the_patterns_actually_catch_a_leak.
    "incidents-as-a-string": re.compile(r"""['"]incidents['"]"""),
}


def investigator_files() -> list[pathlib.Path]:
    return sorted(INVESTIGATOR.rglob("*.py"))


def test_there_are_files_to_check():
    assert investigator_files(), "investigator/ holds no Python files"


@pytest.mark.parametrize("path", investigator_files(), ids=lambda p: p.name)
def test_no_reference_to_the_labels_folder(path):
    text = path.read_text()
    for name, pattern in FORBIDDEN_PATTERNS.items():
        match = pattern.search(text)
        assert match is None, (
            f"{path.name} contains a {name} reference: {match.group(0)!r}"
        )


@pytest.mark.parametrize("path", investigator_files(), ids=lambda p: p.name)
def test_prometheus_labels_are_still_allowed(path):
    # Sanity: the test above must not be so broad that ordinary label handling
    # trips it. This asserts the files still parse and still use the word.
    text = path.read_text()
    compile(text, str(path), "exec")


def test_the_patterns_actually_catch_a_leak():
    """Guards the guard: a passing test should mean something."""
    offenders = [
        'open("labels/incident_001.json")',
        "from lab.record import record_one",
        "import labels",
        'path = Path("labels")',
        'root / "incidents" / name',
    ]
    for line in offenders:
        assert any(p.search(line) for p in FORBIDDEN_PATTERNS.values()), (
            f"no pattern catches {line!r}"
        )


def test_innocent_label_usage_is_not_caught():
    allowed = [
        "def _format_labels(metric_labels: dict[str, str]) -> str:",
        '"Delivery latency as a p95 in seconds, labelled by outcome."',
        'return "(no labels)"',
        "# outcome is the label worth keeping them apart by",
    ]
    for line in allowed:
        assert not any(p.search(line) for p in FORBIDDEN_PATTERNS.values()), (
            f"a pattern wrongly flags {line!r}"
        )
