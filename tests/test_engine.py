"""Tests for the pure-Python backfill engine."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from itertools import accumulate, pairwise

import pytest

from custom_components.stats_backfill.engine import (
    HOUR,
    BackfillError,
    DetectionParams,
    Gap,
    Plan,
    Row,
    build_plan,
    daily_summary,
    find_gaps,
    fingerprint,
    hour_profile,
    hour_shares,
    manual_gap,
    merge_plans,
    verify_plans,
)

BASE = datetime(2026, 10, 1, tzinfo=UTC).timestamp()
INITIAL = 100.0
PARAMS = DetectionParams(
    min_gap_hours=3, min_flat_hours=12, spike_factor=5.0, flat_epsilon=0.0
)


def hourly(usages: list[float]) -> list[Row]:
    """Return one row per hour; row i holds the cumulative sum after usage i."""
    return [
        Row(start=BASE + index * HOUR, sum=INITIAL + total, state=INITIAL + total)
        for index, total in enumerate(accumulate(usages))
    ]


def drop(rows: list[Row], first: int, last: int) -> list[Row]:
    """Remove rows with index in `[first, last]`."""
    return rows[:first] + rows[last + 1 :]


def test_find_hole() -> None:
    rows = drop(hourly([1.0] * 48), 10, 19)

    gaps = find_gaps(rows, PARAMS)

    assert gaps == [
        Gap(
            t0=BASE + 9 * HOUR,
            t1=BASE + 20 * HOUR,
            missing_hours=10,
            flat_hours=0,
            delta=11.0,
        )
    ]


def test_find_flatline_then_spike() -> None:
    rows = hourly([1.0] * 10 + [0.0] * 20 + [21.0] + [1.0] * 17)

    gaps = find_gaps(rows, PARAMS)

    assert len(gaps) == 1
    assert gaps[0].t0 == BASE + 9 * HOUR
    assert gaps[0].t1 == BASE + 30 * HOUR
    assert gaps[0].flat_hours == 20
    assert gaps[0].missing_hours == 0


def test_short_flat_run_is_not_a_gap() -> None:
    rows = hourly(([1.0] * 16 + [0.0] * 8) * 3)

    assert find_gaps(rows, PARAMS) == []


def test_trailing_dead_hours_are_not_a_gap() -> None:
    rows = hourly([1.0] * 10 + [0.0] * 20)

    assert find_gaps(rows, PARAMS) == []


def test_manual_gap_uses_rows_outside_window() -> None:
    rows = hourly([1.0] * 24)

    gap = manual_gap(rows, BASE + 5 * HOUR, BASE + 10 * HOUR)

    assert (gap.t0, gap.t1) == (BASE + 4 * HOUR, BASE + 10 * HOUR)
    assert gap.flat_hours == 5


@pytest.mark.parametrize(
    ("start", "end", "reason"),
    [
        (BASE, BASE + 5 * HOUR, "no_anchor_before"),
        (BASE + 5 * HOUR, BASE + 30 * HOUR, "no_anchor_after"),
        (BASE + 5 * HOUR + 1, BASE + 5 * HOUR + 2, "manual_empty"),
    ],
)
def test_manual_gap_errors(start: float, end: float, reason: str) -> None:
    with pytest.raises(BackfillError) as err:
        manual_gap(hourly([1.0] * 24), start, end)
    assert err.value.reason == reason


def test_linear_plan_spreads_evenly() -> None:
    rows = drop(hourly([1.0] * 48), 10, 19)
    gap = find_gaps(rows, PARAMS)[0]

    plan = build_plan(rows, gap, UTC)

    assert plan.inserts == 10
    assert plan.updates == 0
    assert [row.start for row in plan.rows] == [BASE + h * HOUR for h in range(10, 20)]
    first_sum = INITIAL + 10.0
    steps = [first_sum, *(row.sum for row in plan.rows), INITIAL + 21.0]
    assert all(b - a == pytest.approx(1.0) for a, b in pairwise(steps))
    assert all(row.state == row.sum for row in plan.rows)


def test_flatline_plan_updates_existing_rows() -> None:
    rows = hourly([1.0] * 10 + [0.0] * 20 + [21.0] + [1.0] * 17)
    gap = find_gaps(rows, PARAMS)[0]

    plan = build_plan(rows, gap, UTC)

    assert (plan.inserts, plan.updates) == (0, 20)


def test_plan_rejects_meter_reset() -> None:
    rows = hourly([1.0] * 5)
    rows[4] = Row(start=rows[4].start, sum=rows[4].sum, state=0.0)
    gap = manual_gap(rows, BASE + 2 * HOUR, BASE + 4 * HOUR)

    with pytest.raises(BackfillError) as err:
        build_plan(rows, gap, UTC)
    assert err.value.reason == "meter_reset"


def test_plan_rejects_sum_decrease() -> None:
    rows = hourly([1.0] * 5)
    rows[4] = Row(start=rows[4].start, sum=0.0)
    gap = manual_gap(rows, BASE + 2 * HOUR, BASE + 4 * HOUR)

    with pytest.raises(BackfillError) as err:
        build_plan(rows, gap, UTC)
    assert err.value.reason == "meter_reset"


def test_plan_rejects_last_reset_change() -> None:
    rows = hourly([1.0] * 5)
    rows[4] = Row(start=rows[4].start, sum=rows[4].sum, last_reset=BASE)
    gap = manual_gap(rows, BASE + 2 * HOUR, BASE + 4 * HOUR)

    with pytest.raises(BackfillError) as err:
        build_plan(rows, gap, UTC)
    assert err.value.reason == "last_reset_changed"


def _daytime_only_usage(days: int) -> list[float]:
    """Usage 1 from 06:00 to 17:59 UTC, 0 otherwise."""
    return [1.0 if 6 <= hour < 18 else 0.0 for _ in range(days) for hour in range(24)]


def test_hour_profile_needs_baseline() -> None:
    rows = hourly(_daytime_only_usage(3))

    with pytest.raises(BackfillError) as err:
        hour_profile(rows, [], UTC, min_days=7)
    assert err.value.reason == "baseline_too_thin"


def test_profile_plan_follows_hour_of_day() -> None:
    rows = drop(hourly(_daytime_only_usage(10)), 24 * 8, 24 * 9 - 1)
    gap = find_gaps(rows, PARAMS)[0]
    profile = hour_profile(rows, [gap], UTC, min_days=7)

    plan = build_plan(rows, gap, UTC, profile)

    sums = {row.start: row.sum for row in plan.rows}
    night = BASE + (24 * 8 + 2) * HOUR
    assert sums[night] == sums[night - HOUR]
    noon = BASE + (24 * 8 + 12) * HOUR
    assert sums[noon] > sums[noon - HOUR]


def test_profile_plan_rejects_zero_profile() -> None:
    rows = hourly([1.0] * 10)
    gap = manual_gap(rows, BASE + 2 * HOUR, BASE + 4 * HOUR)

    with pytest.raises(BackfillError) as err:
        build_plan(rows, gap, UTC, [0.0] * 24)
    assert err.value.reason == "zero_profile"


def test_linear_hour_shares_are_even() -> None:
    rows = drop(hourly([1.0] * 48), 10, 19)
    gap = find_gaps(rows, PARAMS)[0]

    shares = hour_shares([gap], UTC)

    assert len(shares) == 24
    assert all(hour.share == pytest.approx(1 / 24) for hour in shares)
    # Gap hours are 10:00 through 20:00 (t1 absorbs the last share).
    assert [hour.amount for hour in shares] == pytest.approx(
        [1.0 if 10 <= index <= 20 else 0.0 for index in range(24)]
    )


def test_profile_hour_shares_match_plan() -> None:
    rows = drop(hourly(_daytime_only_usage(10)), 24 * 8, 24 * 9 - 1)
    gap = find_gaps(rows, PARAMS)[0]
    profile = hour_profile(rows, [gap], UTC, min_days=7)

    shares = hour_shares([gap], UTC, profile)
    plan = build_plan(rows, gap, UTC, profile)

    assert sum(hour.share for hour in shares) == pytest.approx(1.0)
    assert sum(hour.amount for hour in shares) == pytest.approx(gap.delta)
    assert shares[2].amount == 0.0
    sums = {row.start: row.sum for row in plan.rows}
    noon = BASE + (24 * 8 + 12) * HOUR
    assert sums[noon] - sums[noon - HOUR] == pytest.approx(shares[12].amount)


def _two_holes() -> tuple[list[Row], list[Row], list[Plan]]:
    full = hourly([float(1 + index % 3) for index in range(96)])
    rows = drop(drop(full, 50, 60), 10, 19)
    plans = [build_plan(rows, gap, UTC) for gap in find_gaps(rows, PARAMS)]
    return full, rows, plans


def test_verify_accepts_disjoint_plans_and_conserves_usage() -> None:
    full, rows, plans = _two_holes()

    verify_plans(rows, plans)

    after = merge_plans(rows, plans)
    assert len(plans) == 2
    assert [row.start for row in after] == [row.start for row in full]
    assert after[-1].sum - after[0].sum == pytest.approx(full[-1].sum - full[0].sum)
    assert all(b.sum >= a.sum for a, b in pairwise(after))
    added = sum(hour.amount for hour in hour_shares([p.gap for p in plans], UTC))
    assert added == pytest.approx(sum(plan.gap.delta for plan in plans))


def _decreasing(plan: Plan) -> Plan:
    first, *rest = plan.rows
    return replace(plan, rows=(replace(first, sum=first.sum - 5.0), *rest))


def _outside(plan: Plan) -> Plan:
    return replace(plan, rows=(*plan.rows, replace(plan.rows[0], start=plan.gap.t1)))


@pytest.mark.parametrize(
    "broken",
    [
        lambda plans: [plans[0], plans[0]],
        lambda plans: [_decreasing(plans[0]), plans[1]],
        lambda plans: [_outside(plans[0]), plans[1]],
    ],
    ids=["overlap", "decreasing", "outside_gap"],
)
def test_verify_rejects_broken_plans(
    broken: Callable[[list[Plan]], list[Plan]],
) -> None:
    _, rows, plans = _two_holes()

    with pytest.raises(BackfillError) as err:
        verify_plans(rows, broken(plans))
    assert err.value.reason == "verification_failed"


def test_daily_summary_conserves_total() -> None:
    rows = drop(hourly([1.0] * 96), 30, 60)
    plan = build_plan(rows, find_gaps(rows, PARAMS)[0], UTC)

    days = daily_summary(rows, [plan], UTC)

    assert [day.day.day for day in days] == [2, 3]
    assert sum(day.before for day in days) == pytest.approx(
        sum(day.after for day in days)
    )
    assert days[0].after == pytest.approx(24.0)


def test_fingerprint_detects_change() -> None:
    rows = hourly([1.0] * 5)
    changed = [*rows[:2], Row(start=rows[2].start, sum=999.0), *rows[3:]]

    assert fingerprint(rows, BASE, BASE + 4 * HOUR) == fingerprint(
        list(rows), BASE, BASE + 4 * HOUR
    )
    assert fingerprint(rows, BASE, BASE + 4 * HOUR) != fingerprint(
        changed, BASE, BASE + 4 * HOUR
    )
