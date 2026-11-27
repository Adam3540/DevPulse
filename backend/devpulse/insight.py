import json
import logging
import re
import time
from typing import Literal, Self

from openai import (
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .domain import Evidence, Problem, Snapshot

VERSION = "review-v1"
INSTRUCTIONS = """Study the aggregate PR cohorts. Select two or three distinct comparable observations
that matter together. For each give its evidence ID and exact direction (current versus previous).
Write a short qualitative synthesis sentence relating those observations. The server also renders their exact directions. Infer a tentative process explanation that connects
the selected evidence. Say may, might or could. If signals conflict or do not support an explanation,
abstain. Supply an alternative explanation or measurement limitation and one actionable investigation.
Do not assert causes, identity, individual performance, team events or quantities in prose.
Use only qualitative language. Confidence is your assessment of evidence strength. For abstention
return a null hypothesis and zero confidence. Never infer capacity from event share alone."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Observation(Strict):
    id: str
    direction: Literal["increased", "decreased", "held steady"]


class Reasoning(Strict):
    status: Literal["hypothesis", "insufficient_evidence"]
    observations: list[Observation] = Field(min_length=2, max_length=3)
    synthesis: str = Field(min_length=8, max_length=240)
    hypothesis: str | None
    confidence: float = Field(ge=0, le=1)
    limitation: str = Field(min_length=8, max_length=350)
    investigation: str = Field(min_length=8, max_length=350)

    @model_validator(mode="after")
    def coherent(self) -> Self:
        h = self.hypothesis or ""
        if self.status == "insufficient_evidence":
            if self.hypothesis is not None or self.confidence != 0:
                raise ValueError("Abstention must have null hypothesis and zero confidence.")
        elif not 10 <= len(h) <= 500 or not re.search(r"\b(may|might|could)\b", h, re.I):
            raise ValueError("State a tentative explanation.")
        prose = " ".join((h, self.synthesis, self.limitation, self.investigation))
        if re.search(
            r"\d|%|\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|half|twice|double[ds]?|triple[ds]?|quarter|percent|majority|minority)\b",
            prose,
            re.I,
        ):
            raise ValueError("Use qualitative prose.")
        return self


LABELS = {
    "cycle": "Median PR cycle time",
    "wait": "Median first-review wait",
    "tail": "Median review-to-merge time",
    "coverage": "Review coverage",
    "concentration": "Reviewer concentration",
    "throughput": "Merged PR throughput",
}


def direction(e: Evidence):
    return (
        "increased"
        if e.delta and e.delta > 0
        else "decreased"
        if e.delta and e.delta < 0
        else "held steady"
    )


def resolve(snapshot: Snapshot, result: Reasoning) -> dict:
    by_id = {e.id: e for e in snapshot.evidence}
    chain = []
    for observation in result.observations:
        e = by_id.get(observation.id)
        if not e or e in chain or e.delta is None or observation.direction != direction(e):
            raise ValueError("Unknown, duplicated, missing, or directionally unsupported evidence.")
        chain.append(e)
    if result.hypothesis and not any(e.delta for e in chain):
        raise ValueError("No change supports a comparative hypothesis.")
    cap = 0.8
    if min(min(e.current_n, e.previous_n) for e in chain) < 10:
        cap = 0.45
    if min(by_id["coverage"].current or 0, by_id["coverage"].previous or 0) < 60:
        cap = min(cap, 0.4)
    # Opposing phase movements weaken a single explanation of overall cycle time.
    if (by_id["wait"].delta or 0) * (by_id["tail"].delta or 0) < 0:
        cap = min(cap, 0.5)
    return dict(
        status=result.status,
        narrative=" ".join(f"{LABELS[e.id]} {direction(e)}." for e in chain)
        + " "
        + result.synthesis,
        evidence=chain,
        hypothesis=result.hypothesis,
        confidence=min(result.confidence, cap),
        limitation=result.limitation,
        investigation=result.investigation,
    )


async def generate(client: AsyncOpenAI, model: str, snapshot: Snapshot) -> dict:
    start = time.monotonic()
    throughput = snapshot.evidence[0]
    if min(throughput.current_n, throughput.previous_n) < 3:
        return dict(
            status="insufficient_evidence",
            narrative="Too few merged PRs for a comparison.",
            confidence=0,
            evidence=[throughput],
            hypothesis=None,
            limitation="Small cohort.",
            investigation="Select a wider covered period.",
            model=None,
            version=VERSION,
            snapshot_id=snapshot.snapshot_id,
        )
    packet = json.dumps([e.model_dump() for e in snapshot.evidence], allow_nan=False)
    instructions = INSTRUCTIONS
    for attempt in range(2):
        try:
            response = await client.responses.parse(
                model=model,
                instructions=instructions,
                input=packet,
                text_format=Reasoning,
                store=False,
                max_output_tokens=700,
            )
            if any(
                part.type == "refusal"
                for item in response.output
                if item.type == "message"
                for part in item.content
            ):
                raise Problem(422, "model_refusal", "The model declined this analysis.")
            if response.status != "completed":
                raise Problem(502, "model_incomplete", "The model response was incomplete.")
            if response.output_parsed is None:
                raise ValueError("Missing parsed response")
            output = resolve(snapshot, response.output_parsed)
            usage = (
                response.usage.model_dump(include={"input_tokens", "output_tokens"})
                if response.usage
                else None
            )
            elapsed = round((time.monotonic() - start) * 1000)
            logging.getLogger("uvicorn.error").info(
                json.dumps(
                    dict(
                        event="insight",
                        model=response.model,
                        snapshot=snapshot.snapshot_id,
                        version=VERSION,
                        latency_ms=elapsed,
                        usage=usage,
                    )
                )
            )
            return dict(
                **output,
                model=response.model,
                version=VERSION,
                snapshot_id=snapshot.snapshot_id,
                latency_ms=elapsed,
                usage=usage,
            )
        except (ValueError, ValidationError):
            if attempt:
                raise Problem(
                    502,
                    "invalid_insight",
                    "The model output failed grounding or schema validation.",
                ) from None
            instructions += (
                " Correct the schema, qualitative wording, evidence selection and directions."
            )
        except (AuthenticationError, PermissionDeniedError):
            raise Problem(
                503, "openai_auth", "Check backend OpenAI credentials and model access."
            ) from None
        except RateLimitError:
            raise Problem(503, "openai_rate_limit", "OpenAI quota or rate limit reached.") from None
        except APITimeoutError:
            raise Problem(504, "openai_timeout", "OpenAI timed out.") from None
        except APIError:
            raise Problem(
                502, "openai_service", "OpenAI could not complete this request."
            ) from None
    raise AssertionError("unreachable")
