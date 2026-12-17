from dataclasses import replace

import pytest

from hws_multi_source.selection import Candidate, Policy, Target, select_minute

MINUTE = 1700000040
NOW = MINUTE + 65
TEMP = Target(0, 'davis:outdoor', 'air_temperature', 'degC', 'minute_mean')
METEO = Candidate(TEMP, 'meteobridge', 'mb1', MINUTE, 60, MINUTE + 20, MINUTE + 21, 12.0)
DIRECT = Candidate(TEMP, 'meteostick', 'rf1', MINUTE, 60, MINUTE + 25, MINUTE + 26, 12.1)
POLICY = Policy(('meteostick', 'meteobridge'), max_age_seconds=50, disagreement_threshold=.5)


@pytest.mark.parametrize(('candidates', 'expected'), [
    ([METEO, DIRECT], DIRECT),
    ([DIRECT, METEO], DIRECT),
    ([METEO], METEO),
    ([DIRECT], DIRECT),
    ([], None),
    ([METEO, replace(DIRECT, observed_utc=MINUTE + 5)], METEO),
    ([METEO, replace(DIRECT, received_utc=NOW + 1)], METEO),
    ([METEO, replace(DIRECT, observed_utc=None)], METEO),
    ([METEO, replace(DIRECT, valid=False)], METEO),
    ([METEO, replace(DIRECT, target=replace(TEMP, physical_sensor='greenhouse'))], METEO),
    ([METEO, replace(DIRECT, target=replace(TEMP, aggregation='peak'))], METEO),
    ([METEO, replace(DIRECT, interval_seconds=120)], METEO),
])
def test_eligibility_and_fallback(candidates, expected):
    decision = select_minute(TEMP, MINUTE, NOW, candidates, POLICY)
    assert decision.selected == expected
    assert not decision.disagreements


def test_disagreement_records_both_candidates_and_prefers_meteobridge():
    different = replace(DIRECT, value=16)
    decision = select_minute(TEMP, MINUTE, NOW, [different, METEO], POLICY)
    disagreement, = decision.disagreements
    assert (disagreement.first, disagreement.second, disagreement.difference) == (different, METEO, 4)
    assert decision.selected == METEO


def test_tie_breaks_by_event_id_and_deduplicates_receptions():
    later_replay = replace(DIRECT, received_utc=MINUTE + 29)
    other = replace(DIRECT, event_id='rf2')
    for candidates in ([other, later_replay, DIRECT], [DIRECT, later_replay, other]):
        assert select_minute(TEMP, MINUTE, NOW, candidates, POLICY).selected == DIRECT


def test_conflicting_replay_is_excluded_not_arbitrarily_overwritten():
    for candidates in ([replace(DIRECT, value=14), METEO, DIRECT],
                       [DIRECT, replace(DIRECT, value=14), METEO]):
        decision = select_minute(TEMP, MINUTE, NOW, candidates, POLICY)
        assert decision.selected == METEO
        assert decision.conflicting_events == (('meteostick', 'rf1'),)


def test_data_arriving_after_cutoff_cannot_change_replayed_decision():
    late = replace(DIRECT, value=14, received_utc=NOW + 1)
    decision = select_minute(TEMP, MINUTE, NOW, [late, DIRECT, METEO], POLICY)
    assert decision.selected == DIRECT
    assert not decision.conflicting_events


def test_circular_disagreement_takes_shortest_arc():
    wind = replace(TEMP, metric='wind_direction', unit='degree', aggregation='circular_mean')
    candidates = [replace(METEO, target=wind, value=359), replace(DIRECT, target=wind, value=1)]
    policy = replace(POLICY, circular_degrees=True, disagreement_threshold=5)
    assert select_minute(wind, MINUTE, NOW, candidates, policy).disagreements == ()
