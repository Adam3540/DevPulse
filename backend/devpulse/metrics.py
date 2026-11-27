import hashlib
from collections import Counter
from datetime import UTC, datetime, time
from statistics import median

from .domain import Coverage, Evidence, Period, Problem, Pull, Snapshot


def midnight(day):
    return datetime.combine(day, time.min, UTC)


def summarize(pulls: list[Pull]) -> dict[str, tuple[float | None, int]]:
    cycles, waits, tails = [], [], []
    reviewers: Counter[str] = Counter()
    for p in pulls:
        cycles.append((p.merged - p.created).total_seconds() / 3600)
        submitted = []
        for r in p.reviews:
            if (
                r.reviewer
                and p.author
                and r.reviewer.casefold() != p.author.casefold()
                and not r.bot
                and r.state in {"COMMENTED", "APPROVED", "CHANGES_REQUESTED"}
                and r.submitted
                and p.created <= r.submitted <= p.merged
            ):
                reviewers[r.reviewer.casefold()] += 1
                submitted.append(r.submitted)
        if submitted:
            first = min(submitted)
            waits.append((first - p.created).total_seconds() / 3600)
            tails.append((p.merged - first).total_seconds() / 3600)
    events = reviewers.total()
    top = sum(v for _, v in reviewers.most_common(2))
    return {
        "throughput": (len(pulls), len(pulls)),
        "cycle": (median(cycles) if cycles else None, len(cycles)),
        "wait": (median(waits) if waits else None, len(waits)),
        "tail": (median(tails) if tails else None, len(tails)),
        "concentration": (100 * top / events if events else None, events),
        "coverage": (100 * len(waits) / len(pulls) if pulls else None, len(pulls)),
    }


def measure(period: Period, coverage: Coverage, pulls: list[Pull]) -> Snapshot:
    if period.prior < coverage.start or period.end > coverage.end:
        raise Problem(
            422, "insufficient_data", "Both periods must fit within synchronized coverage."
        )

    def cohort(start, end):
        return summarize([p for p in pulls if midnight(start) <= p.merged < midnight(end)])

    current, previous = cohort(period.start, period.end), cohort(period.prior, period.start)
    evidence = []
    for key, (value, n) in current.items():
        old, m = previous[key]
        evidence.append(
            Evidence(
                id=key,
                current=value,
                previous=old,
                current_n=n,
                previous_n=m,
                unit="PRs"
                if key == "throughput"
                else "%"
                if key in {"coverage", "concentration"}
                else "hours",
                delta=None if value is None or old is None else value - old,
            )
        )
    result = Snapshot(
        snapshot_id="",
        period=period,
        previous=Period(start=period.prior, end=period.start),
        coverage=coverage,
        evidence=evidence,
    )
    result.snapshot_id = hashlib.sha256(result.model_dump_json().encode()).hexdigest()
    return result
