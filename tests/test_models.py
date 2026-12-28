import pytest
from pydantic import ValidationError

from investigator.models import Diagnosis, RootCause


def valid_data():
    return {
        "root_cause": "worker_down",
        "confidence": 0.9,
        "evidence": [
            {
                "source_id": "alert",
                "quote": "only 1 of 2 workers is reporting",
                "claim": "One worker has stopped.",
            }
        ],
        "explanation": "One worker is down, so the queue is growing.",
    }


def test_valid_diagnosis_passes():
    diagnosis = Diagnosis.model_validate(valid_data())
    assert diagnosis.root_cause is RootCause.WORKER_DOWN


def test_unknown_root_cause_fails():
    data = valid_data()
    data["root_cause"] = "worker crashed"
    with pytest.raises(ValidationError):
        Diagnosis.model_validate(data)


def test_confidence_above_one_fails():
    data = valid_data()
    data["confidence"] = 1.5
    with pytest.raises(ValidationError):
        Diagnosis.model_validate(data)


def test_confidence_below_zero_fails():
    data = valid_data()
    data["confidence"] = -0.1
    with pytest.raises(ValidationError):
        Diagnosis.model_validate(data)


def test_empty_evidence_fails():
    data = valid_data()
    data["evidence"] = []
    with pytest.raises(ValidationError):
        Diagnosis.model_validate(data)
