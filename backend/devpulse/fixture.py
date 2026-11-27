from datetime import UTC, date, datetime, timedelta

from .domain import Coverage, Pull, Review


def demo():
    start = datetime(2026, 1, 5, tzinfo=UTC)
    data = []
    for i in range(56):
        recent = i >= 28
        if recent and i % 7 == 0:
            continue
        merged = start + timedelta(hours=i * 12 + 3)
        wait = (17 if recent else 6) + i % 5
        tail = 5 + i % 4
        created = merged - timedelta(hours=wait + tail)
        reviewers = [f"reviewer-{i % (3 if recent else 7)}"]
        if i % 3 == 0:
            reviewers.append("reviewer-0")
        data.append(
            Pull(
                number=i + 1,
                author="author",
                created=created,
                merged=merged,
                reviews=[]
                if i % 9 == 0
                else [
                    Review(
                        id=10 * i + j,
                        reviewer=r,
                        bot=False,
                        state="APPROVED",
                        submitted=created + timedelta(hours=wait + j),
                    )
                    for j, r in enumerate(reviewers)
                ],
            )
        )
    return Coverage(
        repo="example/review-lab",
        source="fixture",
        start=start.date(),
        end=date(2026, 2, 2),
        synced_at=datetime(2026, 2, 2, tzinfo=UTC),
    ), data
