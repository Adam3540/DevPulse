"""Opt-in paid evaluation. Run from repository root with PYTHONPATH=backend."""

import asyncio
import json
from datetime import timedelta

from devpulse.config import Settings
from devpulse.domain import Period
from devpulse.fixture import demo
from devpulse.insight import generate
from devpulse.metrics import measure, midnight
from openai import AsyncOpenAI


async def main():
    cfg = Settings()
    if not cfg.openai_api_key:
        raise SystemExit("Configure OPENAI_API_KEY to run live evaluation.")
    info, rows = demo()
    period = Period.model_validate({"start": "2026-01-19", "end": "2026-02-02"})
    changed = [row.model_copy(deep=True) for row in rows]
    for row in changed:
        if row.merged >= midnight(period.start):
            for event in row.reviews:
                event.submitted = row.merged - timedelta(minutes=15)
    scenarios = [
        ("concentrated reviews and longer wait", rows),
        ("longer first wait but shorter review-to-merge", changed),
        ("empty cohorts", []),
    ]
    async with AsyncOpenAI(
        api_key=cfg.openai_api_key.get_secret_value(),
        base_url="https://api.openai.com/v1",
        timeout=15,
        max_retries=0,
    ) as client:
        for name, cohort in scenarios:
            snapshot = measure(period, info, cohort)
            result = await generate(client, cfg.openai_model, snapshot)
            print(
                json.dumps(
                    {
                        "scenario": name,
                        "packet": snapshot.model_dump(mode="json"),
                        "result": result,
                    },
                    default=lambda obj: obj.model_dump(mode="json"),
                )
            )


if __name__ == "__main__":
    asyncio.run(main())
