from collections import defaultdict
from collections.abc import Iterable
from math import asin, cos, radians, sin, sqrt


MINECRAFT_MAX_POINTS = 5_000
MINECRAFT_MAX_TIME_MS = 15 * 60_000


def dilute(score: int) -> int:
    return score // 10


def team_day_score(member_scores: Iterable[int]) -> int:
    return sum(dilute(score) for score in member_scores)


def minecraft_points(place: int, players: int) -> int:
    return MINECRAFT_MAX_POINTS * (players - place + 1) // players


def round_highlights(locations, rounds):
    official = {point.round_index: point for point in locations}
    scores = defaultdict(list)
    closest = None
    for detail, player in rounds:
        index = detail.round_index
        if detail.score is not None:
            scores[index].append(detail.score)
        point = official.get(index)
        if point is None or detail.guess_lat is None or detail.guess_lng is None:
            continue
        lat, guess_lat = radians(point.lat), radians(detail.guess_lat)
        delta_lng = radians(detail.guess_lng - point.lng)
        arc = sin((guess_lat - lat) / 2) ** 2 + cos(lat) * cos(guess_lat) * sin(delta_lng / 2) ** 2
        km = 2 * 6371.0088 * asin(sqrt(min(1, arc)))
        if closest is None or km < closest[0]:
            closest = (km, detail, player)

    averages = [
        (sum(values) / len(values), index, len(values)) for index, values in scores.items()
    ]
    return closest, min(averages, default=None)


def format_distance(km):
    if km < 1:
        return f"{km * 1000:,.0f} m"
    return f"{km:,.1f} km"
