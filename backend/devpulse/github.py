import asyncio
from datetime import datetime

import httpx
from pydantic import AwareDatetime, BaseModel, ValidationError

from .domain import Problem, Pull, Review


class Actor(BaseModel):
    login: str
    type: str


class RemotePull(BaseModel):
    number: int
    user: Actor | None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    merged_at: AwareDatetime | None


class RemoteReview(BaseModel):
    id: int
    user: Actor | None
    state: str
    submitted_at: AwareDatetime | None = None


async def fetch(client: httpx.AsyncClient, repo: str, start: datetime, end: datetime) -> list[Pull]:
    budget = 180

    async def pages(path: str, params: dict[str, str]):
        nonlocal budget
        page = 1
        while True:
            for attempt in range(3):
                if budget <= 0:
                    raise Problem(
                        503, "github_budget", "Request budget exceeded. Shorten SYNC_DAYS."
                    )
                budget -= 1
                try:
                    response = await client.get(
                        f"/repos/{repo}/pulls{path}",
                        params={**params, "page": page, "per_page": 100},
                    )
                except httpx.TransportError:
                    if attempt == 2:
                        raise Problem(
                            503, "github_transport", "GitHub could not be reached."
                        ) from None
                    await asyncio.sleep(0.3 * 2**attempt)
                    continue
                if response.status_code == 429 or (
                    response.status_code == 403
                    and (
                        response.headers.get("x-ratelimit-remaining") == "0"
                        or "retry-after" in response.headers
                        or "rate limit" in response.text.lower()
                    )
                ):
                    raise Problem(
                        503, "github_rate_limit", "GitHub rate limit reached. Retry later."
                    )
                if response.status_code in {500, 502, 503, 504} and attempt < 2:
                    await asyncio.sleep(0.3 * 2**attempt)
                    continue
                if response.status_code != 200:
                    raise Problem(
                        502, "github_response", f"GitHub returned HTTP {response.status_code}."
                    )
                break
            batch = response.json()
            if not isinstance(batch, list):
                raise ValueError("Unexpected page")
            yield batch
            if "next" not in response.links:
                return
            page += 1  # Do not follow an upstream-supplied URL with our credentials.

    selected: dict[int, Pull] = {}
    try:
        async for batch in pages("", {"state": "closed", "sort": "updated", "direction": "desc"}):
            for item in batch:
                p = RemotePull.model_validate(item)
                if p.merged_at and start <= p.merged_at < end:
                    if p.merged_at < p.created_at:
                        raise ValueError("Invalid lifecycle")
                    selected[p.number] = Pull(
                        number=p.number,
                        author=p.user.login if p.user else None,
                        created=p.created_at,
                        merged=p.merged_at,
                        reviews=[],
                    )
            if batch and RemotePull.model_validate(batch[-1]).updated_at < start:
                break
        for pull in selected.values():
            events: dict[int, Review] = {}
            async for batch in pages(f"/{pull.number}/reviews", {}):
                for item in batch:
                    r = RemoteReview.model_validate(item)
                    events[r.id] = Review(
                        id=r.id,
                        reviewer=r.user.login if r.user else None,
                        bot=bool(
                            r.user and (r.user.type == "Bot" or r.user.login.endswith("[bot]"))
                        ),
                        state=r.state,
                        submitted=r.submitted_at,
                    )
            pull.reviews = list(events.values())
    except (ValueError, ValidationError, KeyError) as exc:
        raise Problem(502, "github_payload", "GitHub returned invalid data.") from exc
    return list(selected.values())
