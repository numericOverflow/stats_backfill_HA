"""Steps shared by the wizard and the fill_gaps action."""

from collections.abc import Mapping, Sequence
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    CONF_FLAT_EPSILON,
    CONF_MIN_FLAT_HOURS,
    CONF_MIN_GAP_HOURS,
    CONF_SPIKE_FACTOR,
)
from .engine import DetectionParams, Distribution, Gap, Row, find_gaps, hour_profile


def detection_params(data: Mapping[str, Any]) -> DetectionParams:
    """Build detection thresholds from wizard or action data."""
    return DetectionParams(
        min_gap_hours=int(data[CONF_MIN_GAP_HOURS]),
        min_flat_hours=int(data[CONF_MIN_FLAT_HOURS]),
        spike_factor=float(data[CONF_SPIKE_FACTOR]),
        flat_epsilon=float(data[CONF_FLAT_EPSILON]),
    )


def profile_for(
    rows: Sequence[Row],
    gaps: Sequence[Gap],
    params: DetectionParams,
    min_profile_days: int,
    distribution: Distribution,
) -> tuple[float, ...] | None:
    """Hour-of-day weights for `distribution`; None means linear."""
    if distribution is Distribution.LINEAR:
        return None
    exclude = [*find_gaps(rows, params), *gaps]
    return hour_profile(
        rows, exclude, dt_util.get_default_time_zone(), min_profile_days
    )
