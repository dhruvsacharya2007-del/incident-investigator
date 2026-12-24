from enum import StrEnum

from pydantic import BaseModel, Field


class RootCause(StrEnum):
    WORKER_DOWN = "worker_down"
    DATABASE_UNAVAILABLE = "database_unavailable"
    DATABASE_LOCK = "database_lock"
    RECEIVER_TIMEOUT = "receiver_timeout"
    RECEIVER_ERRORS = "receiver_errors"
    SIGNATURE_REJECTED = "signature_rejected"
    BREAKER_MISCONFIGURED = "breaker_misconfigured"
    NO_FAULT = "no_fault"


class Evidence(BaseModel):
    source_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    claim: str = Field(min_length=1)


class Diagnosis(BaseModel):
    root_cause: RootCause
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence] = Field(min_length=1)
    explanation: str = Field(min_length=1)
