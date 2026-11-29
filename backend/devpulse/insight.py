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

from .codex_cli import CodexCLI
from .domain import Evidence, Problem, Snapshot

VERSION = "review-v4"
INSTRUCTIONS = """Compare equal-duration cohorts of merged PRs, current versus previous.
cycle is creation to merge. wait and tail are creation to first qualifying review and first
review to merge, conditional on having a review. Draft time is included in wait.
coverage is the percent of merged PRs reviewed. concentration is the top two reviewers'
share of submitted external human review events. throughput counts merged PRs.
Select two or three distinct observations that together suggest something worth investigating.
Supply each evidence ID and its direction. The server renders the factual sentences.
Write the possible mechanism as a single question beginning with Could, with no asserted
historical event or named person. Give a measurement limitation and a way to test the idea.
If the comparison cannot support an explanation, abstain with a null hypothesis.
Use qualitative prose. Never infer capacity or individual performance from event share alone."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Observation(Strict):
    id: str
    direction: Literal["increased", "decreased", "held steady"]


class Reasoning(Strict):
    status: Literal["hypothesis", "insufficient_evidence"]
    observations: list[Observation] = Field(min_length=2, max_length=3)
    hypothesis: str | None
    limitation: str = Field(min_length=8, max_length=350)
    investigation: str = Field(min_length=8, max_length=350)

    @model_validator(mode="after")
    def coherent(self) -> Self:
        h = self.hypothesis or ""
        if self.status == "insufficient_evidence":
            if self.hypothesis is not None:
                raise ValueError("Abstention must have null hypothesis.")
        elif not 10 <= len(h) <= 500 or not re.fullmatch(r"Could [^.!?]+\?", h):
            raise ValueError("Use a single tentative question beginning with Could.")
        prose = " ".join((h, self.limitation, self.investigation))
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


def resolve(snapshot: Snapshot, result: Reasoning, *, cycle_only: bool = False) -> dict:
    by_id = {e.id: e for e in snapshot.evidence}
    allowed = {"throughput", "cycle"} if cycle_only else by_id.keys()
    chain = []
    for observation in result.observations:
        e = by_id.get(observation.id)
        if (
            observation.id not in allowed
            or not e
            or e in chain
            or e.delta is None
            or observation.direction != direction(e)
        ):
            raise ValueError("Unknown, duplicated, missing, or directionally unsupported evidence.")
        chain.append(e)
    if result.hypothesis and not any(e.delta for e in chain):
        raise ValueError("No change supports a comparative hypothesis.")
    # An ordinal evidence rubric, not a probability of causation.
    reviewed = by_id["wait"]
    samples = min(reviewed.current_n, reviewed.previous_n)
    coverage = min(by_id["coverage"].current or 0, by_id["coverage"].previous or 0)
    wait_delta, tail_delta = by_id["wait"].delta or 0, by_id["tail"].delta or 0
    if not result.hypothesis:
        score, basis = 0.0, "Abstained."
    elif cycle_only:
        score, basis = 0.25, "The comparison uses merged PR counts and overall cycle time."
    elif samples < 10 or coverage < 60:
        score, basis = 0.25, "Limited reviewed-PR sample or coverage."
    elif wait_delta * tail_delta < 0:
        score, basis = 0.5, "Review phases moved in opposite directions."
    else:
        score, basis = (
            0.75,
            "Both cohorts have at least ten reviewed PRs and at least 60% coverage.",
        )
    return dict(
        status=result.status,
        narrative=" ".join(f"{LABELS[e.id]} {direction(e)}." for e in chain),
        evidence=chain,
        hypothesis=result.hypothesis,
        confidence=score,
        confidence_basis=basis,
        limitation=(
            "Too few qualifying reviews to compare review timing. " + result.limitation
            if cycle_only
            else result.limitation
        ),
        investigation=result.investigation,
    )


async def generate(client: AsyncOpenAI | CodexCLI | None, model: str, snapshot: Snapshot) -> dict:
    start = time.monotonic()
    review = next(e for e in snapshot.evidence if e.id == "wait")
    coverage = next(e for e in snapshot.evidence if e.id == "coverage")
    cycle_only = min(review.current_n, review.previous_n) < 3
    if cycle_only and (client is None or min(coverage.current_n, coverage.previous_n) < 3):
        return dict(
            status="insufficient_evidence",
            narrative=(
                f"Qualifying reviews were recorded for {review.current_n} of "
                f"{coverage.current_n} merged PRs in the current period and "
                f"{review.previous_n} of {coverage.previous_n} in the previous period."
            ),
            confidence=0,
            confidence_basis="Fewer than three reviewed PRs in at least one cohort.",
            evidence=[review],
            hypothesis=None,
            limitation="A few individual PRs can drive the review-time comparison.",
            investigation=(
                "Check whether feedback was recorded in GitHub PR comments, other channels, "
                "or submitted as reviews after the merge. Compare longer periods if more "
                "history is available."
            ),
            model=None,
            version=VERSION,
            snapshot_id=snapshot.snapshot_id,
        )
    if client is None:
        raise Problem(
            503, "missing_openai_key", "Set OPENAI_API_KEY in the backend .env and restart."
        )
    instructions = INSTRUCTIONS
    evidence = snapshot.evidence
    if cycle_only:
        evidence = [e for e in evidence if e.id in {"throughput", "cycle"}]
        instructions += (
            " Compare the two supplied metrics: merged PR throughput and overall cycle time."
            " Review data is too sparse to analyze. Do not hypothesize about review timing,"
            " review practices, reviewer behavior, or which phase contributed to cycle time."
            " Suggest checking differences in PR size, age, or change type."
        )
    packet = json.dumps([e.model_dump() for e in evidence], allow_nan=False)
    for attempt in range(2):
        try:
            if isinstance(client, CodexCLI):
                payload = await client.run(instructions, packet, Reasoning.model_json_schema())
                reasoning = Reasoning.model_validate_json(payload)
                model_used = model
                usage = None
            else:
                raw = await client.responses.with_raw_response.parse(
                    model=model,
                    instructions=instructions,
                    input=packet,
                    text_format=Reasoning,
                    store=False,
                    max_output_tokens=700,
                )
                # The SDK parses output_text eagerly, even when the provider truncated it.
                if raw.http_response.json().get("status") != "completed":
                    raise Problem(502, "model_incomplete", "The model response was incomplete.")
                response = raw.parse()
                if any(
                    part.type == "refusal"
                    for item in response.output
                    if item.type == "message"
                    for part in item.content
                ):
                    raise Problem(422, "model_refusal", "The model declined this analysis.")
                if response.output_parsed is None:
                    raise ValueError("Missing parsed response")
                reasoning = response.output_parsed
                model_used = response.model
                usage = (
                    response.usage.model_dump(include={"input_tokens", "output_tokens"})
                    if response.usage
                    else None
                )
            output = resolve(snapshot, reasoning, cycle_only=cycle_only)
            elapsed = round((time.monotonic() - start) * 1000)
            logging.getLogger("uvicorn.error").info(
                json.dumps(
                    dict(
                        event="insight",
                        model=model_used,
                        snapshot=snapshot.snapshot_id,
                        version=VERSION,
                        latency_ms=elapsed,
                        usage=usage,
                    )
                )
            )
            return dict(
                **output,
                model=model_used,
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
