from datetime import date, datetime
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        self.retry_after = retry_after
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


class Period(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date
    end: date

    @model_validator(mode="after")
    def valid(self) -> Self:
        if not 1 <= (self.end - self.start).days <= 45 or self.start.year < 2008:
            raise ValueError("Use a period of 1 to 45 days after 2007.")
        return self

    @property
    def prior(self) -> date:
        return self.start - (self.end - self.start)


class InsightRequest(Period):
    snapshot_id: str = Field(pattern=r"^[a-f0-9]{64}$")


class Review(BaseModel):
    id: int
    reviewer: str | None
    bot: bool
    state: str
    submitted: AwareDatetime | None


class Pull(BaseModel):
    number: int
    author: str | None
    created: AwareDatetime
    merged: AwareDatetime
    reviews: list[Review]


class Coverage(BaseModel):
    repo: str
    source: Literal["fixture", "github"]
    start: date
    end: date
    synced_at: datetime


class Evidence(BaseModel):
    id: str
    unit: Literal["PRs", "hours", "%"]
    current: float | None
    previous: float | None
    current_n: int
    previous_n: int
    delta: float | None


class Snapshot(BaseModel):
    snapshot_id: str
    period: Period
    previous: Period
    coverage: Coverage
    evidence: list[Evidence]


class Insight(BaseModel):
    status: Literal["hypothesis", "insufficient_evidence"]
    narrative: str
    hypothesis: str | None
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence]
    confidence_basis: str
    limitation: str
    investigation: str
    model: str | None
    version: str
    snapshot_id: str
    latency_ms: int | None = None
    usage: dict[str, int] | None = None


class Health(BaseModel):
    status: Literal["ok"]
    coverage: Coverage
    sync_repo: str
    ai_configured: bool
