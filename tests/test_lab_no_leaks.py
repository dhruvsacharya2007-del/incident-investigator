"""The recordings must not contain the answer.

Walks every file under incidents/ and fails on anything that would tell the
investigator what was done to the stack, rather than what the stack did.
"""

from __future__ import annotations

import gzip
import pathlib
import re

import pytest

from lab.scrub import read_recorded_text

INCIDENTS = pathlib.Path(__file__).resolve().parent.parent / "incidents"

#: Substrings that give the fault away outright.
FORBIDDEN_SUBSTRINGS = ("mode=", "whsec_")

#: Whole words a recording process uses about itself. Matched as words so that
#: "faulty" or "injection-moulded" in real log text would not trip the test,
#: while "inject", "injected" and "fault" do.
FORBIDDEN_WORDS = ("inject", "injected", "fault")

_WORD_PATTERNS = {word: re.compile(rf"\b{word}\b", re.IGNORECASE) for word in FORBIDDEN_WORDS}


def incident_files() -> list[pathlib.Path]:
    if not INCIDENTS.is_dir():
        return []
    return sorted(p for p in INCIDENTS.rglob("*") if p.is_file())


def test_the_scanner_looks_inside_gzip(tmp_path):
    """Guards the guard: logs are gzipped, so a reader that saw only raw bytes
    would scan nothing and report every recording clean."""
    archive = tmp_path / "logs.jsonl.gz"
    with gzip.open(archive, "wt") as handle:
        handle.write('{"url": "http://r:4000/w?mode=timeout"}\n')

    assert "mode=" in read_recorded_text(archive), "compressed content must be read"


def test_logs_are_stored_compressed():
    """A recording must not carry plain logs: 24 incidents would add ~70 MB."""
    for incident in sorted(INCIDENTS.glob("incident_*")) if INCIDENTS.is_dir() else []:
        assert not (incident / "logs.jsonl").exists(), f"{incident} has uncompressed logs"
        assert (incident / "logs.jsonl.gz").exists(), f"{incident} has no logs.jsonl.gz"


def test_incidents_directory_is_scanned():
    # Guards the guard: if the folder vanishes, say so rather than pass vacuously.
    if not INCIDENTS.is_dir():
        pytest.skip("no incidents/ directory recorded yet")
    assert incident_files(), "incidents/ exists but holds no files"


@pytest.mark.parametrize("path", incident_files(), ids=lambda p: str(p.name))
def test_no_forbidden_substrings(path):
    text = read_recorded_text(path)
    for needle in FORBIDDEN_SUBSTRINGS:
        assert needle not in text, f"{path} contains {needle!r}"


@pytest.mark.parametrize("path", incident_files(), ids=lambda p: str(p.name))
def test_no_forbidden_words(path):
    text = read_recorded_text(path)
    for word, pattern in _WORD_PATTERNS.items():
        match = pattern.search(text)
        assert match is None, f"{path} contains the word {word!r} at offset {match.start()}"


@pytest.mark.parametrize("path", incident_files(), ids=lambda p: str(p.name))
def test_no_url_query_strings(path):
    text = read_recorded_text(path)
    match = re.search(r"(?:https?://|\"/)[^\s\"']*\?", text)
    assert match is None, f"{path} has a URL carrying a query string: {match.group(0)!r}"
