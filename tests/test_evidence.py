"""Tests for find_evidence_problems()."""

from investigator.evidence import find_evidence_problems
from investigator.models import Diagnosis

ALERT = "ALERT: deliveries_claimable has risen to 240 over 10 minutes."
SOURCES = {"alert": ALERT}


def build(source_id, quote):
    """A valid Diagnosis carrying one piece of evidence."""
    return Diagnosis.model_validate(
        {
            "root_cause": "worker_down",
            "confidence": 0.8,
            "evidence": [
                {"source_id": source_id, "quote": quote, "claim": "The backlog is growing."}
            ],
            "explanation": "Nothing is draining the queue.",
        }
    )


def test_exact_quote_passes():
    diagnosis = build("alert", "deliveries_claimable has risen to 240")

    assert find_evidence_problems(diagnosis, SOURCES) == []


def test_invented_quote_fails():
    diagnosis = build("alert", "deliveries_claimable has risen to 500")

    problems = find_evidence_problems(diagnosis, SOURCES)

    assert len(problems) == 1
    assert "deliveries_claimable has risen to 500" in problems[0], "must quote the bad text"
    assert "alert" in problems[0], "must name the source_id"


def test_short_quote_fails():
    # "240" really is in ALERT, so only the length rule can reject it.
    diagnosis = build("alert", "240")

    problems = find_evidence_problems(diagnosis, SOURCES)

    assert len(problems) == 1
    assert "too short" in problems[0]
    assert "240" in problems[0], "must quote the offending text"


def test_whitespace_padded_short_quote_fails():
    diagnosis = build("alert", "   240   ")

    problems = find_evidence_problems(diagnosis, SOURCES)

    assert len(problems) == 1, "length is measured after stripping whitespace"
    assert "too short" in problems[0]


def test_unknown_source_id_fails():
    diagnosis = build("receiver_logs", "deliveries_claimable has risen to 240")

    problems = find_evidence_problems(diagnosis, SOURCES)

    assert len(problems) == 1
    assert "receiver_logs" in problems[0], "must name the source_id it could not find"
    assert "deliveries_claimable has risen to 240" in problems[0], "must quote the text"
