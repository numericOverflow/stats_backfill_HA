"""Tests for the Statistics Backfill fill_gaps action."""

from typing import Any
from unittest.mock import patch

from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.stats_backfill.const import (
    BACKUP_DOMAIN,
    BACKUP_SERVICE,
    CONF_BACKUP,
    CONF_DRY_RUN,
    CONF_FALLBACK_TO_LINEAR,
    CONF_MIN_PROFILE_DAYS,
    CONF_SETTLE_TIME,
    CONF_STATISTIC_ID,
    DOMAIN,
    SERVICE_FILL_GAPS,
)
from custom_components.stats_backfill.engine import BackfillError

from .common import (
    ENTITY_STAT,
    HOLE,
    INITIAL,
    SECOND_HOLE,
    SERIES_HOURS,
    _import,
    _metadata,
    _series_start,
    _setup_entry,
    _statistics,
    _sums,
)

SERVICES = "custom_components.stats_backfill.services"
FULL_SERIES = [INITIAL + hour + 1 for hour in range(SERIES_HOURS)]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    recorder_mock: Recorder, enable_custom_integrations: None
) -> None:
    """Start the recorder before hass, then enable custom_components."""


async def _call(hass: HomeAssistant, **data: Any) -> ServiceResponse:
    return await hass.services.async_call(
        DOMAIN,
        SERVICE_FILL_GAPS,
        {CONF_STATISTIC_ID: ENTITY_STAT, **data},
        blocking=True,
        return_response=True,
    )


async def _setup_with_holes(hass: HomeAssistant, *holes: range) -> None:
    skip = {hour for hole in holes for hour in hole}
    await _import(hass, _metadata(ENTITY_STAT), _statistics(_series_start(), skip))
    await _setup_entry(hass)


async def test_not_loaded(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass)
    assert err.value.translation_key == "not_loaded"


async def test_statistic_not_found(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _setup_entry(hass)

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass)
    assert err.value.translation_key == "statistic_not_found"


async def test_dry_run_writes_nothing(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _setup_with_holes(hass, HOLE, SECOND_HOLE)

    response = await _call(hass)

    assert response is not None
    assert response[CONF_DRY_RUN] is True
    assert response["distribution"] == "linear"
    assert len(response["filled"]) == 2
    assert response["amount"] == pytest.approx(len(HOLE) + len(SECOND_HOLE) + 2)
    assert response["rows_written"] == 0
    rows = await _sums(hass, ENTITY_STAT, _series_start())
    assert len(rows) == SERIES_HOURS - len(HOLE) - len(SECOND_HOLE)


async def test_fill_writes_all_gaps(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _setup_with_holes(hass, HOLE, SECOND_HOLE)

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_FILL_GAPS,
        {CONF_STATISTIC_ID: ENTITY_STAT, CONF_DRY_RUN: False},
        blocking=True,
    )

    assert response is None
    await async_wait_recording_done(hass)
    assert await _sums(hass, ENTITY_STAT, _series_start()) == pytest.approx(FULL_SERIES)
    response = await _call(hass, **{CONF_DRY_RUN: False})
    assert response is not None
    assert response["filled"] == []


async def test_profile_when_baseline_is_enough(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _setup_with_holes(hass, HOLE)

    response = await _call(hass, **{CONF_MIN_PROFILE_DAYS: 1})

    assert response is not None
    assert response["distribution"] == "profile"


async def test_no_fallback_raises(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    await _setup_with_holes(hass, HOLE)

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, **{CONF_FALLBACK_TO_LINEAR: False})
    assert err.value.translation_key == "baseline_too_thin"


async def test_recent_gap_is_unsettled(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _setup_with_holes(hass, HOLE)

    response = await _call(hass, **{CONF_SETTLE_TIME: {"days": 3}})

    assert response is not None
    assert response["filled"] == []
    assert len(response["unsettled"]) == 1


async def test_unfillable_gap_is_skipped(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _setup_with_holes(hass, HOLE)

    with patch(f"{SERVICES}.build_plan", side_effect=BackfillError("meter_reset")):
        response = await _call(hass, **{CONF_DRY_RUN: False})

    assert response is not None
    assert response["filled"] == []
    assert response["skipped"][0]["reason"] == "meter_reset"
    assert response["rows_written"] == 0


async def test_verification_failure_writes_nothing(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _setup_with_holes(hass, HOLE)

    with (
        patch(
            f"{SERVICES}.verify_plans",
            side_effect=BackfillError("verification_failed"),
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _call(hass, **{CONF_DRY_RUN: False})

    assert err.value.translation_key == "verification_failed"
    rows = await _sums(hass, ENTITY_STAT, _series_start())
    assert len(rows) == SERIES_HOURS - len(HOLE)


async def test_backup_unavailable(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    await _setup_with_holes(hass, HOLE)

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, **{CONF_DRY_RUN: False, CONF_BACKUP: True})
    assert err.value.translation_key == "backup_unavailable"


@pytest.mark.parametrize("fail", [False, True])
async def test_backup_before_write(
    recorder_mock: Recorder, hass: HomeAssistant, fail: bool
) -> None:
    calls: list[ServiceCall] = []

    async def create_automatic(call: ServiceCall) -> None:
        calls.append(call)
        if fail:
            raise HomeAssistantError("backup failed")

    hass.services.async_register(BACKUP_DOMAIN, BACKUP_SERVICE, create_automatic)
    await _setup_with_holes(hass, HOLE)

    if fail:
        with pytest.raises(HomeAssistantError) as err:
            await _call(hass, **{CONF_DRY_RUN: False, CONF_BACKUP: True})
        assert err.value.translation_key == "backup_failed"
    else:
        response = await _call(hass, **{CONF_DRY_RUN: False, CONF_BACKUP: True})
        assert response is not None
        assert response["rows_written"] == len(HOLE)

    assert len(calls) == 1
