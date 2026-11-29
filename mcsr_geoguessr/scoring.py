from collections.abc import Iterable


def dilute(score: int) -> int:
    return score // 10


def team_day_score(member_scores: Iterable[int]) -> int:
    return sum(dilute(score) for score in member_scores)
