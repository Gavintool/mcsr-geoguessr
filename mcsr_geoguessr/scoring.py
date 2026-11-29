from collections.abc import Iterable


def team_day_score(member_scores: Iterable[int]) -> int:
    return sum(member_scores)
