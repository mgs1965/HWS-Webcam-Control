"""Option C selection over explicitly mapped, normalized minute candidates."""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations


@dataclass(frozen=True)
class Target:
    station_id: int
    physical_sensor: str
    metric: str
    unit: str
    aggregation: str


@dataclass(frozen=True)
class Candidate:
    target: Target
    source: str
    event_id: str
    interval_start_utc: int
    interval_seconds: int
    observed_utc: int | None
    received_utc: int
    value: float | None
    valid: bool = True


@dataclass(frozen=True)
class Policy:
    source_order: tuple[str, ...]
    max_age_seconds: int
    disagreement_threshold: float
    disagreement_source: str = 'meteobridge'
    circular_degrees: bool = False

    def __post_init__(self):
        if (not self.source_order or not all(self.source_order)
                or len(set(self.source_order)) != len(self.source_order)):
            raise ValueError('Provide an ordered list of unique source IDs')
        if type(self.max_age_seconds) is not int or self.max_age_seconds < 0:
            raise ValueError('Maximum age must be a nonnegative integer')
        if not math.isfinite(self.disagreement_threshold) or self.disagreement_threshold < 0:
            raise ValueError('Disagreement threshold must be finite and nonnegative')


@dataclass(frozen=True)
class Disagreement:
    first: Candidate
    second: Candidate
    difference: float


@dataclass(frozen=True)
class Decision:
    selected: Candidate | None
    disagreements: tuple[Disagreement, ...] = ()
    conflicting_events: tuple[tuple[str, str], ...] = ()


def select_minute(target: Target, minute_utc: int, as_of_utc: int,
                  candidates: Iterable[Candidate], policy: Policy) -> Decision:
    """Choose one measured aggregate without mixing sources or writing history."""
    end = minute_utc + 60
    if minute_utc < 0 or minute_utc % 60 or as_of_utc < end:
        raise ValueError('Selection requires a completed UTC minute')
    ranks = {source: i for i, source in enumerate(policy.source_order)}
    by_id = {}
    conflicting = set()
    for candidate in candidates:
        if (candidate.target != target or candidate.source not in ranks
                or not candidate.event_id or candidate.interval_start_utc != minute_utc
                or candidate.interval_seconds != 60 or candidate.received_utc > as_of_utc):
            continue
        key = (candidate.source, candidate.event_id)
        prior = by_id.setdefault(key, candidate)
        if prior != candidate:
            # A retransmission may change only the reception timestamp.
            if (prior.observed_utc, prior.value, prior.valid) != (
                candidate.observed_utc, candidate.value, candidate.valid
            ):
                conflicting.add(key)
            elif candidate.received_utc < prior.received_utc:
                by_id[key] = candidate

    eligible = []
    for key, candidate in by_id.items():
        observed, value = candidate.observed_utc, candidate.value
        if (key in conflicting or not candidate.valid or value is None
                or not math.isfinite(value) or observed is None
                or not minute_utc <= observed <= end
                or not observed <= candidate.received_utc <= as_of_utc
                or as_of_utc - observed > policy.max_age_seconds
                or (policy.circular_degrees and not 0 <= value <= 360)):
            continue
        eligible.append((ranks[candidate.source], -observed, candidate.event_id, candidate, value))

    best = {}
    for _, _, _, candidate, value in sorted(eligible, key=lambda row: row[:3]):
        best.setdefault(candidate.source, (candidate, value))
    if not best:
        return Decision(None, conflicting_events=tuple(sorted(conflicting)))
    disagreements = []
    for (first, first_value), (second, second_value) in combinations(best.values(), 2):
        difference = abs(first_value - second_value)
        if policy.circular_degrees:
            difference = min(difference, 360 - difference)
        if difference > policy.disagreement_threshold:
            disagreements.append(Disagreement(first, second, difference))
    selected, _ = next(iter(best.values()))
    if disagreements:
        preferred = best.get(policy.disagreement_source)
        if preferred is not None:
            selected = preferred[0]
    return Decision(selected, tuple(disagreements), tuple(sorted(conflicting)))
