"""The fill_gaps action: detect, plan, verify, and write gap fills unattended."""

from datetime import timedelta
import logging
from typing import Any

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
import probatio

from .backfill import detection_params, profile_for
from .const import (
    BACKUP_DOMAIN,
    BACKUP_SERVICE,
    CONF_BACKUP,
    CONF_DISTRIBUTION,
    CONF_DRY_RUN,
    CONF_FALLBACK_TO_LINEAR,
    CONF_FLAT_EPSILON,
    CONF_LOOKBACK,
    CONF_MIN_FLAT_HOURS,
    CONF_MIN_GAP_HOURS,
    CONF_MIN_PROFILE_DAYS,
    CONF_SETTLE_TIME,
    CONF_SPIKE_FACTOR,
    CONF_STATISTIC_ID,
    DEFAULT_FLAT_EPSILON,
    DEFAULT_LOOKBACK,
    DEFAULT_MIN_FLAT_HOURS,
    DEFAULT_MIN_GAP_HOURS,
    DEFAULT_MIN_PROFILE_DAYS,
    DEFAULT_SETTLE_TIME,
    DEFAULT_SPIKE_FACTOR,
    DOMAIN,
    SERVICE_FILL_GAPS,
)
from .engine import (
    HOUR,
    BackfillError,
    Distribution,
    Gap,
    Plan,
    build_plan,
    find_gaps,
    verify_plans,
)
from .recorder_io import async_apply_plans, async_fetch_rows, async_get_sum_metadata

_LOGGER = logging.getLogger(__name__)

_AT_LEAST_ONE = probatio.All(probatio.Coerce(int), probatio.Range(min=1))
_FACTOR = probatio.All(probatio.Coerce(float), probatio.Range(min=1))
_NON_NEGATIVE = probatio.All(probatio.Coerce(float), probatio.Range(min=0))

FILL_GAPS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_STATISTIC_ID): cv.string,
        probatio.Optional(
            CONF_LOOKBACK, default=timedelta(**DEFAULT_LOOKBACK)
        ): cv.positive_time_period,
        probatio.Optional(
            CONF_DISTRIBUTION, default=Distribution.PROFILE
        ): probatio.Coerce(Distribution),
        probatio.Optional(CONF_FALLBACK_TO_LINEAR, default=True): cv.boolean,
        probatio.Optional(
            CONF_SETTLE_TIME, default=DEFAULT_SETTLE_TIME
        ): cv.positive_time_period,
        probatio.Optional(CONF_DRY_RUN, default=True): cv.boolean,
        probatio.Optional(CONF_BACKUP, default=False): cv.boolean,
        probatio.Optional(
            CONF_MIN_GAP_HOURS, default=DEFAULT_MIN_GAP_HOURS
        ): _AT_LEAST_ONE,
        probatio.Optional(
            CONF_MIN_FLAT_HOURS, default=DEFAULT_MIN_FLAT_HOURS
        ): _AT_LEAST_ONE,
        probatio.Optional(CONF_SPIKE_FACTOR, default=DEFAULT_SPIKE_FACTOR): _FACTOR,
        probatio.Optional(
            CONF_FLAT_EPSILON, default=DEFAULT_FLAT_EPSILON
        ): _NON_NEGATIVE,
        probatio.Optional(
            CONF_MIN_PROFILE_DAYS, default=DEFAULT_MIN_PROFILE_DAYS
        ): _AT_LEAST_ONE,
    }
)


def _gap_info(gap: Gap) -> dict[str, Any]:
    local = dt_util.as_local
    return {
        "start": local(dt_util.utc_from_timestamp(gap.t0 + HOUR)).isoformat(),
        "end": local(dt_util.utc_from_timestamp(gap.t1)).isoformat(),
        "hours": gap.dead_hours,
        "missing_hours": gap.missing_hours,
        "flat_hours": gap.flat_hours,
        "amount": gap.delta,
    }


def _plan_info(plan: Plan) -> dict[str, Any]:
    return _gap_info(plan.gap) | {"inserts": plan.inserts, "updates": plan.updates}


def _error(
    error: type[HomeAssistantError], reason: str, statistic_id: str
) -> HomeAssistantError:
    return error(
        translation_domain=DOMAIN,
        translation_key=reason,
        translation_placeholders={"statistic_id": statistic_id},
    )


async def _async_backup(hass: HomeAssistant, statistic_id: str) -> None:
    try:
        await hass.services.async_call(BACKUP_DOMAIN, BACKUP_SERVICE, blocking=True)
    except HomeAssistantError as err:
        raise _error(HomeAssistantError, "backup_failed", statistic_id) from err


async def _async_fill_gaps(call: ServiceCall) -> ServiceResponse:
    """Fill every settled gap in the look-back window of one statistic."""
    hass = call.hass
    data = call.data
    statistic_id: str = data[CONF_STATISTIC_ID]
    if not hass.config_entries.async_loaded_entries(DOMAIN):
        raise _error(ServiceValidationError, "not_loaded", statistic_id)
    dry_run: bool = data[CONF_DRY_RUN]
    backup = data[CONF_BACKUP] and not dry_run
    if backup and not hass.services.has_service(BACKUP_DOMAIN, BACKUP_SERVICE):
        raise _error(ServiceValidationError, "backup_unavailable", statistic_id)
    try:
        metadata = await async_get_sum_metadata(hass, statistic_id)
    except BackfillError as err:
        raise _error(ServiceValidationError, err.reason, statistic_id) from err

    now = dt_util.utcnow()
    rows = await async_fetch_rows(hass, metadata, now - data[CONF_LOOKBACK], now)
    params = detection_params(data)
    settled_before = (now - data[CONF_SETTLE_TIME]).timestamp()
    detected = find_gaps(rows, params)
    gaps = [gap for gap in detected if gap.t1 + HOUR <= settled_before]

    distribution: Distribution = data[CONF_DISTRIBUTION]
    profile = None
    if gaps:
        try:
            profile = profile_for(
                rows, gaps, params, data[CONF_MIN_PROFILE_DAYS], distribution
            )
        except BackfillError as err:
            if not data[CONF_FALLBACK_TO_LINEAR]:
                raise _error(ServiceValidationError, err.reason, statistic_id) from err
            distribution = Distribution.LINEAR

    tz = dt_util.get_default_time_zone()
    plans: list[Plan] = []
    skipped: list[dict[str, Any]] = []
    for gap in gaps:
        try:
            plans.append(build_plan(rows, gap, tz, profile))
        except BackfillError as err:
            skipped.append(_gap_info(gap) | {"reason": err.reason})
    if plans:
        try:
            verify_plans(rows, plans)
        except BackfillError as err:
            raise _error(HomeAssistantError, err.reason, statistic_id) from err

    rows_written = 0
    if plans and not dry_run:
        if backup:
            await _async_backup(hass, statistic_id)
        await async_apply_plans(hass, metadata, plans)
        rows_written = sum(len(plan.rows) for plan in plans)
        _LOGGER.info(
            "Filled %d gap(s) in %s: %d hourly rows written",
            len(plans),
            statistic_id,
            rows_written,
        )

    if not call.return_response:
        return None
    response: dict[str, Any] = {
        "statistic_id": statistic_id,
        "dry_run": dry_run,
        "distribution": distribution.value,
        "amount": sum(plan.gap.delta for plan in plans),
        "rows_written": rows_written,
        "filled": [_plan_info(plan) for plan in plans],
        "skipped": skipped,
        "unsettled": [_gap_info(gap) for gap in detected if gap not in gaps],
    }
    return response


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the Statistics Backfill actions."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_FILL_GAPS,
        _async_fill_gaps,
        schema=FILL_GAPS_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
