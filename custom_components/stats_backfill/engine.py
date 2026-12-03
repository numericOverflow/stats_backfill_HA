"""Gap detection and redistribution for cumulative hourly statistics.

Pure Python. No Home Assistant imports, so it is testable in isolation.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from enum import StrEnum
import hashlib
from itertools import pairwise
import math

HOUR = 3600
HOURS_PER_DAY = 24
# Float tolerance for the pre-write checks in `verify_plans`.
VERIFY_REL_TOL = 1e-9
VERIFY_ABS_TOL = 1e-9


class Distribution(StrEnum):
    """How a lumped amount is spread over the gap hours."""

    PROFILE = "profile"
    LINEAR = "linear"


class BackfillError(Exception):
    """A plan cannot be built. `reason` is a translation key."""

    def __init__(self, reason: str) -> None:
        """Store the translation key."""
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Row:
    """One hourly long-term statistics row. `start` is a UTC epoch timestamp."""

    start: float
    sum: float
    state: float | None = None
    last_reset: float | None = None


@dataclass(frozen=True, slots=True)
class DetectionParams:
    """Thresholds for automatic gap detection."""

    min_gap_hours: int
    min_flat_hours: int
    spike_factor: float
    flat_epsilon: float


@dataclass(frozen=True, slots=True)
class Gap:
    """Dead hours between anchor rows `t0` (last good) and `t1` (holds the lump)."""

    t0: float
    t1: float
    missing_hours: int
    flat_hours: int
    delta: float

    @property
    def dead_hours(self) -> int:
        """Hours strictly between the anchors."""
        return self.missing_hours + self.flat_hours


@dataclass(frozen=True, slots=True)
class Plan:
    """Replacement rows for every hour strictly between the gap anchors."""

    gap: Gap
    rows: tuple[Row, ...]
    inserts: int
    updates: int


@dataclass(frozen=True, slots=True)
class DayChange:
    """Usage for one local day, before and after the plan."""

    day: date
    before: float
    after: float


@dataclass(frozen=True, slots=True)
class HourShare:
    """One local hour-of-day: its share of a full day, and what each gap hour gets."""

    share: float
    amount: float


def _hours_between(start: float, end: float) -> int:
    return round((end - start) / HOUR)


def _gap_hours(gap: Gap) -> list[float]:
    """Hour starts after `t0`, up to and including `t1`."""
    return [
        gap.t0 + step * HOUR for step in range(1, _hours_between(gap.t0, gap.t1) + 1)
    ]


def _hour_weights(profile: Sequence[float] | None) -> Sequence[float]:
    return [1.0] * HOURS_PER_DAY if profile is None else profile


def _gap_shares(gap: Gap, tz: tzinfo, profile: Sequence[float] | None) -> list[float]:
    weights = _hour_weights(profile)
    shares = [
        weights[datetime.fromtimestamp(hour, tz).hour] for hour in _gap_hours(gap)
    ]
    if sum(shares) <= 0:
        raise BackfillError("zero_profile")
    return shares


def _gap_between(rows: Sequence[Row], first: int, last: int) -> Gap:
    dead = _hours_between(rows[first].start, rows[last].start) - 1
    flat = last - first - 1
    return Gap(
        t0=rows[first].start,
        t1=rows[last].start,
        missing_hours=dead - flat,
        flat_hours=flat,
        delta=rows[last].sum - rows[first].sum,
    )


def mean_hourly_usage(rows: Sequence[Row]) -> float | None:
    """Return mean usage over contiguous non-negative hourly steps."""
    deltas = [
        cur.sum - prev.sum
        for prev, cur in pairwise(rows)
        if _hours_between(prev.start, cur.start) == 1 and cur.sum >= prev.sum
    ]
    return sum(deltas) / len(deltas) if deltas else None


def find_gaps(rows: Sequence[Row], params: DetectionParams) -> list[Gap]:
    """Find stretches of missing or flat hours that end in a lump.

    A stretch qualifies if it has at least `min_gap_hours` missing hours, or at
    least `min_flat_hours` dead hours followed by a lump of at least
    `spike_factor` times the mean hourly usage.
    """
    mean_usage = mean_hourly_usage(rows)
    gaps: list[Gap] = []
    anchor = 0
    for index in range(1, len(rows)):
        step = rows[index].sum - rows[index - 1].sum
        if 0 <= step <= params.flat_epsilon:
            continue
        gap = _gap_between(rows, anchor, index)
        if _qualifies(gap, mean_usage, params):
            gaps.append(gap)
        anchor = index
    return gaps


def _qualifies(gap: Gap, mean_usage: float | None, params: DetectionParams) -> bool:
    if gap.dead_hours == 0 or gap.delta <= params.flat_epsilon:
        return False
    if gap.missing_hours >= params.min_gap_hours:
        return True
    return (
        mean_usage is not None
        and gap.dead_hours >= params.min_flat_hours
        and gap.delta >= params.spike_factor * mean_usage
    )


def manual_gap(rows: Sequence[Row], start: float, end: float) -> Gap:
    """Build a gap from a user window: anchors are the rows just outside it."""
    before = [i for i, row in enumerate(rows) if row.start < start]
    after = [i for i, row in enumerate(rows) if row.start >= end]
    if not before:
        raise BackfillError("no_anchor_before")
    if not after:
        raise BackfillError("no_anchor_after")
    gap = _gap_between(rows, before[-1], after[0])
    if gap.dead_hours == 0:
        raise BackfillError("manual_empty")
    return gap


def _in_any_gap(start: float, gaps: Iterable[Gap]) -> bool:
    return any(gap.t0 < start <= gap.t1 for gap in gaps)


def hour_profile(
    rows: Sequence[Row], exclude: Sequence[Gap], tz: tzinfo, min_days: int
) -> tuple[float, ...]:
    """Return mean usage per local hour-of-day, from hours outside `exclude`."""
    totals = [0.0] * HOURS_PER_DAY
    counts = [0] * HOURS_PER_DAY
    for prev, cur in pairwise(rows):
        if _hours_between(prev.start, cur.start) != 1 or cur.sum < prev.sum:
            continue
        if _in_any_gap(cur.start, exclude):
            continue
        hour = datetime.fromtimestamp(cur.start, tz).hour
        totals[hour] += cur.sum - prev.sum
        counts[hour] += 1
    if sum(counts) < min_days * HOURS_PER_DAY:
        raise BackfillError("baseline_too_thin")
    return tuple(
        total / count if count else 0.0
        for total, count in zip(totals, counts, strict=True)
    )


def build_plan(
    rows: Sequence[Row],
    gap: Gap,
    tz: tzinfo,
    profile: Sequence[float] | None = None,
) -> Plan:
    """Spread the gap delta over its hours: evenly, or weighted by `profile`."""
    by_start = {row.start: row for row in rows}
    first, last = by_start[gap.t0], by_start[gap.t1]
    sum_delta = last.sum - first.sum
    if sum_delta < 0:
        raise BackfillError("meter_reset")
    state_delta: float | None = None
    if first.state is not None and last.state is not None:
        state_delta = last.state - first.state
        if state_delta < 0:
            raise BackfillError("meter_reset")
    if first.last_reset != last.last_reset:
        raise BackfillError("last_reset_changed")

    hours = _gap_hours(gap)
    shares = _gap_shares(gap, tz, profile)
    total_share = sum(shares)

    new_rows: list[Row] = []
    cumulative = 0.0
    # The last hour is t1 itself; its row is kept and absorbs the final share.
    for hour, share in zip(hours[:-1], shares, strict=False):
        cumulative += share
        fraction = cumulative / total_share
        new_rows.append(
            Row(
                start=hour,
                sum=first.sum + sum_delta * fraction,
                state=(
                    None
                    if first.state is None or state_delta is None
                    else first.state + state_delta * fraction
                ),
                last_reset=first.last_reset,
            )
        )
    updates = sum(1 for row in new_rows if row.start in by_start)
    return Plan(
        gap=gap,
        rows=tuple(new_rows),
        inserts=len(new_rows) - updates,
        updates=updates,
    )


def hour_shares(
    gaps: Sequence[Gap], tz: tzinfo, profile: Sequence[float] | None = None
) -> list[HourShare]:
    """Return each local hour-of-day's weight and the usage it gets across `gaps`."""
    weights = _hour_weights(profile)
    amounts = [0.0] * HOURS_PER_DAY
    for gap in gaps:
        shares = _gap_shares(gap, tz, profile)
        scale = gap.delta / sum(shares)
        for hour, share in zip(_gap_hours(gap), shares, strict=True):
            amounts[datetime.fromtimestamp(hour, tz).hour] += share * scale
    day_weight = sum(weights)
    return [
        HourShare(weight / day_weight, amount)
        for weight, amount in zip(weights, amounts, strict=True)
    ]


def merge_plans(rows: Sequence[Row], plans: Iterable[Plan]) -> list[Row]:
    """Return `rows` with every plan row applied, sorted by start."""
    merged = {row.start: row for row in rows}
    for plan in plans:
        merged |= {row.start: row for row in plan.rows}
    return sorted(merged.values(), key=lambda row: row.start)


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=VERIFY_REL_TOL, abs_tol=VERIFY_ABS_TOL)


def _non_decreasing(values: Sequence[float]) -> bool:
    return all(b >= a or _close(a, b) for a, b in pairwise(values))


def _plan_ok(plan: Plan, by_start: dict[float, Row]) -> bool:
    gap = plan.gap
    series = [by_start[gap.t0], *plan.rows, by_start[gap.t1]]
    states = [row.state for row in series if row.state is not None]
    return (
        all(gap.t0 < row.start < gap.t1 for row in plan.rows)
        and _non_decreasing([row.sum for row in series])
        and _non_decreasing(states)
        and _close(series[-1].sum - series[0].sum, gap.delta)
    )


def verify_plans(rows: Sequence[Row], plans: Sequence[Plan]) -> None:
    """Raise unless plans are disjoint, never decrease, and conserve total usage."""
    by_start = {row.start: row for row in rows}
    ordered = sorted(plans, key=lambda plan: plan.gap.t0)
    after = merge_plans(rows, ordered)
    if not (
        all(prev.gap.t1 <= cur.gap.t0 for prev, cur in pairwise(ordered))
        and all(_plan_ok(plan, by_start) for plan in ordered)
        and _close(after[-1].sum - after[0].sum, rows[-1].sum - rows[0].sum)
    ):
        raise BackfillError("verification_failed")


def _local_day(timestamp: float, tz: tzinfo) -> date:
    return datetime.fromtimestamp(timestamp, tz).date()


def _daily_usage(rows: Sequence[Row], tz: tzinfo) -> dict[date, float]:
    usage: dict[date, float] = defaultdict(float)
    for prev, cur in pairwise(rows):
        usage[_local_day(cur.start, tz)] += cur.sum - prev.sum
    return usage


def daily_summary(
    rows: Sequence[Row], plans: Sequence[Plan], tz: tzinfo
) -> list[DayChange]:
    """Return per-day usage before and after the plans for every touched day."""
    before = _daily_usage(rows, tz)
    after = _daily_usage(merge_plans(rows, plans), tz)
    days = sorted(
        {_local_day(hour, tz) for plan in plans for hour in _gap_hours(plan.gap)}
    )
    return [DayChange(day, before.get(day, 0.0), after.get(day, 0.0)) for day in days]


def fingerprint(rows: Iterable[Row], t0: float, t1: float) -> str:
    """Hash the rows in `[t0, t1]` to detect changes between preview and commit."""
    digest = hashlib.sha256()
    for row in rows:
        if t0 <= row.start <= t1:
            digest.update(repr(row).encode())
    return digest.hexdigest()
