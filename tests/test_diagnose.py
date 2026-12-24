"""Tests for diagnose(). No network: the client is a fake with canned replies."""

import pytest

from investigator.diagnose import ALERT_SOURCE_ID, DiagnosisError, diagnose
from investigator.models import RootCause

VALID_REPLY = """\
{
  "root_cause": "worker_down",
  "confidence": 0.82,
  "evidence": [
    {
      "source_id": "alert",
      "quote": "deliveries_claimable has risen to 240 over 10 minutes",
      "claim": "The claimable backlog is growing without being drained."
    }
  ],
  "explanation": "Nothing is draining the queue, so a worker has stopped."
}"""

# Well-formed JSON, but confidence is out of range and root_cause is not in the
# enum — so it parses and then fails validation, which is the path we want.
INVALID_REPLY = """\
{
  "root_cause": "worker crashed",
  "confidence": 4,
  "evidence": [],
  "explanation": ""
}"""

# Schema-valid, but the quote is nowhere in ALERT: validation passes and the
# evidence check is what has to catch it.
BAD_QUOTE_REPLY = """\
{
  "root_cause": "worker_down",
  "confidence": 0.91,
  "evidence": [
    {
      "source_id": "alert",
      "quote": "both workers have stopped polling entirely",
      "claim": "Neither worker is alive."
    }
  ],
  "explanation": "Both workers are down."
}"""

ALERT = "ALERT: deliveries_claimable has risen to 240 over 10 minutes."


class _Message:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Message(content)


class _Completion:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class _FakeCompletions:
    """Hands back canned replies in order and records every call."""

    def __init__(self, replies):
        self._replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        # Snapshot: diagnose() extends one messages list in place, and a real
        # client serialises the payload per call. Storing the live list would
        # make every recorded call show the final state.
        self.calls.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        if not self._replies:
            raise AssertionError("diagnose() called the client more times than expected")
        return _Completion(self._replies.pop(0))


class FakeClient:
    def __init__(self, replies):
        self.completions = _FakeCompletions(replies)
        self.chat = type("_Chat", (), {"completions": self.completions})()

    @property
    def calls(self):
        return self.completions.calls


def test_valid_first_time():
    client = FakeClient([VALID_REPLY])

    result = diagnose(ALERT, client, "test-model")

    assert result.root_cause is RootCause.WORKER_DOWN
    assert result.confidence == 0.82
    assert result.evidence[0].source_id == ALERT_SOURCE_ID
    assert len(client.calls) == 1, "a valid reply must not be retried"


def test_invalid_then_valid():
    client = FakeClient([INVALID_REPLY, VALID_REPLY])

    result = diagnose(ALERT, client, "test-model")

    assert result.root_cause is RootCause.WORKER_DOWN
    assert len(client.calls) == 2, "the bad reply must be retried exactly once"

    retry_messages = client.calls[1]["messages"]
    first_messages = client.calls[0]["messages"]
    assert len(retry_messages) > len(first_messages), "the retry must add context"

    appended = "\n".join(m["content"] for m in retry_messages[len(first_messages):])
    assert INVALID_REPLY in appended, "the retry must show the model its bad reply"
    assert "worker crashed" in appended


def test_invalid_twice_raises():
    client = FakeClient([INVALID_REPLY, INVALID_REPLY])

    with pytest.raises(DiagnosisError):
        diagnose(ALERT, client, "test-model")

    assert len(client.calls) == 2, "there must be exactly one retry, not more"


def test_empty_reply_is_retried():
    client = FakeClient([None, VALID_REPLY])

    result = diagnose(ALERT, client, "test-model")

    assert result.root_cause is RootCause.WORKER_DOWN
    assert len(client.calls) == 2, "an empty reply must be retried like an invalid one"


def test_bad_quote_is_retried_then_succeeds():
    client = FakeClient([BAD_QUOTE_REPLY, VALID_REPLY])

    result = diagnose(ALERT, client, "test-model")

    assert result.evidence[0].quote in ALERT, "the accepted quote must be real"
    assert len(client.calls) == 2, "an unquotable reply must be retried once"

    retry_messages = client.calls[1]["messages"]
    appended = "\n".join(m["content"] for m in retry_messages[len(client.calls[0]["messages"]):])
    assert "both workers have stopped polling entirely" in appended, (
        "the retry must tell the model which quote did not check out"
    )


def test_bad_quotes_twice_raises():
    client = FakeClient([BAD_QUOTE_REPLY, BAD_QUOTE_REPLY])

    with pytest.raises(DiagnosisError):
        diagnose(ALERT, client, "test-model")

    assert len(client.calls) == 2, "there must be exactly one retry, not more"
