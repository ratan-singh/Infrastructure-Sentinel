"""Evidence freshness, health combination and readiness verdicts (ADR-0006).

The combination tests are exhaustive over every state combination for up to three components/checks, and assert
properties stated independently of the implementation.
"""

from __future__ import annotations

import datetime as dt
import inspect
import itertools

import pytest

from infra_sentinel.domain.evidence import (
    HEALTH_PRECEDENCE,
    CheckOutcome,
    FreshnessPolicy,
    check_state_from_evidence,
    classify_freshness,
    combine_health,
    health_from_evidence,
    readiness_verdict,
)
from infra_sentinel.domain.states import CheckState, Freshness, HealthState, ReadinessVerdict

T0 = dt.datetime(2026, 11, 24, 10, 0, 0, tzinfo=dt.UTC)
POLICY = FreshnessPolicy(max_age=dt.timedelta(seconds=60), max_future_skew=dt.timedelta(seconds=30))
US = dt.timedelta(microseconds=1)


class TestFreshness:
    def test_missing_observation(self) -> None:
        assert classify_freshness(None, T0, POLICY) is Freshness.MISSING

    def test_exactly_max_age_is_fresh(self) -> None:
        assert classify_freshness(T0 - dt.timedelta(seconds=60), T0, POLICY) is Freshness.FRESH

    def test_one_microsecond_older_is_stale(self) -> None:
        assert classify_freshness(T0 - dt.timedelta(seconds=60) - US, T0, POLICY) is Freshness.STALE

    def test_future_within_skew_is_fresh(self) -> None:
        assert classify_freshness(T0 + dt.timedelta(seconds=30), T0, POLICY) is Freshness.FRESH

    def test_future_beyond_skew_is_invalid(self) -> None:
        assert classify_freshness(T0 + dt.timedelta(seconds=30) + US, T0, POLICY) is Freshness.INVALID

    def test_naive_observation_is_invalid(self) -> None:
        assert classify_freshness(dt.datetime(2026, 11, 24, 10, 0, 0), T0, POLICY) is Freshness.INVALID

    def test_naive_now_is_a_programming_error(self) -> None:
        with pytest.raises(ValueError, match="timezone-aware"):
            classify_freshness(T0, dt.datetime(2026, 11, 24, 10, 0, 0), POLICY)

    def test_other_timezones_compare_by_instant(self) -> None:
        ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
        assert classify_freshness(T0.astimezone(ist), T0, POLICY) is Freshness.FRESH

    def test_policy_rejects_non_positive_max_age(self) -> None:
        with pytest.raises(ValueError):
            FreshnessPolicy(max_age=dt.timedelta(0))


def health_combinations() -> list[tuple[HealthState, ...]]:
    return [c for n in range(4) for c in itertools.product(HealthState, repeat=n)]


class TestCombineHealth:
    def test_no_components_is_unknown(self) -> None:
        assert combine_health([]) is HealthState.UNKNOWN

    def test_exhaustive_properties(self) -> None:
        cases = health_combinations()
        assert len(cases) == 1 + 5 + 25 + 125
        for states in cases:
            result = combine_health(states)
            if not states:
                assert result is HealthState.UNKNOWN
                continue
            # The worst present state wins.
            assert result in states
            assert all(HEALTH_PRECEDENCE.index(result) <= HEALTH_PRECEDENCE.index(s) for s in states)
            # HEALTHY only when every component is HEALTHY; an UNKNOWN can never be hidden by HEALTHY ones.
            assert (result is HealthState.HEALTHY) == all(s is HealthState.HEALTHY for s in states)
            if HealthState.UNKNOWN in states:
                assert result is not HealthState.HEALTHY

    @pytest.mark.parametrize(
        ("states", "expected"),
        [
            ([HealthState.HEALTHY, HealthState.UNKNOWN], HealthState.UNKNOWN),
            ([HealthState.UNKNOWN, HealthState.DEGRADED], HealthState.DEGRADED),
            ([HealthState.OFFLINE, HealthState.CRITICAL], HealthState.CRITICAL),
            ([HealthState.HEALTHY, HealthState.OFFLINE], HealthState.OFFLINE),
        ],
    )
    def test_examples(self, states: list[HealthState], expected: HealthState) -> None:
        assert combine_health(states) is expected


class TestEvidenceGate:
    def test_only_fresh_evidence_keeps_its_state(self) -> None:
        for state, freshness in itertools.product(HealthState, Freshness):
            expected = state if freshness is Freshness.FRESH else HealthState.UNKNOWN
            assert health_from_evidence(state, freshness) is expected
        for check, freshness in itertools.product(CheckState, Freshness):
            expected_check = check if freshness is Freshness.FRESH else CheckState.UNKNOWN
            assert check_state_from_evidence(check, freshness) is expected_check

    def test_stale_pass_does_not_make_ready(self) -> None:
        state = check_state_from_evidence(CheckState.PASS, Freshness.STALE)
        assert readiness_verdict([CheckOutcome("disk free", True, state)]) is ReadinessVerdict.UNKNOWN

    def test_end_to_end_stale_observation(self) -> None:
        observed = T0 - dt.timedelta(minutes=5)
        freshness = classify_freshness(observed, T0, POLICY)
        assert health_from_evidence(HealthState.HEALTHY, freshness) is HealthState.UNKNOWN


def readiness_combinations() -> list[list[CheckOutcome]]:
    cases = []
    for n in range(4):
        for flags in itertools.product([True, False], repeat=n):
            for states in itertools.product(CheckState, repeat=n):
                cases.append([CheckOutcome(f"c{i}", f, s) for i, (f, s) in enumerate(zip(flags, states, strict=True))])
    return cases


class TestReadinessVerdict:
    def test_exhaustive_properties(self) -> None:
        cases = readiness_combinations()
        assert len(cases) == 1 + 8 + 64 + 512
        for outcomes in cases:
            verdict = readiness_verdict(outcomes)
            mandatory = [o.state for o in outcomes if o.mandatory]
            everything = [o.state for o in outcomes]
            assert (verdict is ReadinessVerdict.NOT_READY) == (CheckState.FAIL in mandatory)
            assert (verdict is ReadinessVerdict.READY) == (
                bool(mandatory) and all(s is CheckState.PASS for s in everything)
            )
            assert (verdict is ReadinessVerdict.UNKNOWN) == (
                not mandatory or (CheckState.FAIL not in mandatory and CheckState.UNKNOWN in mandatory)
            )
            if verdict in (ReadinessVerdict.READY, ReadinessVerdict.READY_WITH_WARNINGS):
                assert CheckState.UNKNOWN not in mandatory and CheckState.FAIL not in mandatory

    @pytest.mark.parametrize(
        ("outcomes", "expected"),
        [
            ([], ReadinessVerdict.UNKNOWN),
            ([("opt", False, CheckState.PASS)], ReadinessVerdict.UNKNOWN),
            ([("host online", True, CheckState.PASS)], ReadinessVerdict.READY),
            (
                [("host online", True, CheckState.PASS), ("jenkins", False, CheckState.FAIL)],
                ReadinessVerdict.READY_WITH_WARNINGS,
            ),
            (
                [("host online", True, CheckState.PASS), ("jenkins", False, CheckState.UNKNOWN)],
                ReadinessVerdict.READY_WITH_WARNINGS,
            ),
            ([("disk", True, CheckState.WARN)], ReadinessVerdict.READY_WITH_WARNINGS),
            ([("host online", True, CheckState.PASS), ("disk", True, CheckState.UNKNOWN)], ReadinessVerdict.UNKNOWN),
            ([("disk", True, CheckState.FAIL), ("ram", True, CheckState.UNKNOWN)], ReadinessVerdict.NOT_READY),
        ],
    )
    def test_examples(self, outcomes: list[tuple[str, bool, CheckState]], expected: ReadinessVerdict) -> None:
        assert readiness_verdict([CheckOutcome(*o) for o in outcomes]) is expected

    def test_rules_take_no_override(self) -> None:
        # No parameter through which anything (an AI, a caller) could force a verdict.
        assert list(inspect.signature(readiness_verdict).parameters) == ["outcomes"]
        assert list(inspect.signature(combine_health).parameters) == ["states"]
