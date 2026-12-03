"""Tests for the Statistics Backfill config flow and wizard."""

from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch

from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    async_import_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant, ServiceCall, valid_entity_id
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.recorder import get_instance
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.stats_backfill.const import (
    BACKUP_DOMAIN,
    BACKUP_SERVICE,
    CONF_DETECTION,
    CONF_DISTRIBUTION,
    CONF_GAP,
    CONF_LOOKBACK,
    CONF_MANUAL_END,
    CONF_MANUAL_START,
    CONF_MIN_PROFILE_DAYS,
    CONF_STATISTIC_ID,
    DOMAIN,
    TITLE,
)
from custom_components.stats_backfill.engine import Row
from custom_components.stats_backfill.recorder_io import _to_statistic_data

ENTITY_STAT = "sensor.water"
EXTERNAL_STAT = "test:water"
INITIAL = 100.0
SERIES_HOURS = 72
HOLE = range(30, 40)
SEARCH_INPUT = {CONF_LOOKBACK: {"days": 30}, CONF_DETECTION: {}}
LINEAR_INPUT = {CONF_GAP: "0", CONF_DISTRIBUTION: "linear"}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    recorder_mock: Recorder, enable_custom_integrations: None
) -> None:
    """Start the recorder before hass, then enable custom_components."""


def _metadata(statistic_id: str, has_sum: bool = True) -> StatisticMetaData:
    return {
        "mean_type": StatisticMeanType.NONE
        if has_sum
        else StatisticMeanType.ARITHMETIC,
        "has_sum": has_sum,
        "name": None,
        "source": "recorder" if valid_entity_id(statistic_id) else "test",
        "statistic_id": statistic_id,
        "unit_class": "volume",
        "unit_of_measurement": UnitOfVolume.CUBIC_METERS,
    }


def _series_start() -> datetime:
    return dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(
        days=4
    )


def _statistics(start: datetime, skip: range) -> list[StatisticData]:
    """Usage 1 per hour; hours in `skip` have no row."""
    return [
        {
            "start": start + timedelta(hours=hour),
            "sum": INITIAL + hour + 1,
            "state": INITIAL + hour + 1,
        }
        for hour in range(SERIES_HOURS)
        if hour not in skip
    ]


async def _import(
    hass: HomeAssistant, metadata: StatisticMetaData, stats: list[StatisticData]
) -> None:
    if valid_entity_id(metadata["statistic_id"]):
        async_import_statistics(hass, metadata, stats)
    else:
        async_add_external_statistics(hass, metadata, stats)
    await async_wait_recording_done(hass)


async def _sums(hass: HomeAssistant, statistic_id: str, start: datetime) -> list[float]:
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        None,
        {statistic_id},
        "hour",
        None,
        {"sum"},
    )
    return [row["sum"] for row in result[statistic_id]]


async def _setup_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title=TITLE)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _to_step(
    hass: HomeAssistant, statistic_id: str, *inputs: dict[str, Any]
) -> dict[str, Any]:
    entry = await _setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_STATISTIC_ID: statistic_id}
    )
    for user_input in inputs:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input
        )
    return dict(result)


async def _to_preview(
    hass: HomeAssistant, statistic_id: str = ENTITY_STAT
) -> dict[str, Any]:
    await _import(hass, _metadata(statistic_id), _statistics(_series_start(), HOLE))
    result = await _to_step(hass, statistic_id, SEARCH_INPUT, LINEAR_INPUT)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "preview"
    return result


async def test_user_flow_single_instance(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_unload(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    entry = await _setup_entry(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("statistic_id", [ENTITY_STAT, EXTERNAL_STAT])
async def test_commit_fills_hole(
    recorder_mock: Recorder, hass: HomeAssistant, statistic_id: str
) -> None:
    result = await _to_preview(hass, statistic_id)
    assert result["menu_options"] == ["commit", "gap", "cancel"]
    assert result["description_placeholders"]["inserts"] == str(len(HOLE))

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "commit"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "committed"
    await async_wait_recording_done(hass)
    assert await _sums(hass, statistic_id, _series_start()) == pytest.approx(
        [INITIAL + hour + 1 for hour in range(SERIES_HOURS)]
    )


async def test_statistic_data_keeps_last_reset(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    row = Row(start=0.0, sum=1.0, state=1.0, last_reset=0.0)

    assert _to_statistic_data(row)["last_reset"] == dt_util.utc_from_timestamp(0.0)


async def test_cancel_writes_nothing(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    result = await _to_preview(hass)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "cancel"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cancelled"
    assert len(await _sums(hass, ENTITY_STAT, _series_start())) == SERIES_HOURS - len(
        HOLE
    )


async def test_back_returns_to_gap_step(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    result = await _to_preview(hass)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "gap"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "gap"


async def test_hour_table_without_profile_baseline(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    result = await _to_preview(hass)

    note, table = result["description_placeholders"]["hour_table"].split("\n\n")
    lines = table.splitlines()

    assert note == "**Backfill Method Selected: linear.**"
    assert len(lines) == 2 + 24
    assert "**✔ Linear share**" in lines[0]
    assert "Profile" not in lines[0]
    assert lines[2].startswith("| 0 | 12 AM | **4.2%** |")


async def test_hour_table_compares_linear_and_profile(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _import(hass, _metadata(ENTITY_STAT), _statistics(_series_start(), HOLE))

    result = await _to_step(
        hass,
        ENTITY_STAT,
        SEARCH_INPUT | {CONF_DETECTION: {CONF_MIN_PROFILE_DAYS: 1}},
        {CONF_GAP: "0", CONF_DISTRIBUTION: "profile"},
    )

    assert result["step_id"] == "preview"
    note, table = result["description_placeholders"]["hour_table"].split("\n\n")
    lines = table.splitlines()
    assert note == (
        "**Backfill Method Selected: profile.** Linear shown only for comparison."
    )
    assert len(lines) == 2 + 24
    assert lines[0].index("**✔ Profile share**") < lines[0].index("Linear share")
    assert "Linear (Compare)" in lines[0]
    assert lines[2].startswith("| 0 | 12 AM | **")
    assert "█" in table
    assert "░" in table
    assert lines[-1].startswith("| 23 | 11 PM |")


async def test_statistic_required(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    entry = await _setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})

    assert result["step_id"] == "init"
    assert result["errors"] == {CONF_STATISTIC_ID: "statistic_required"}


async def test_unknown_statistic(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    result = await _to_step(hass, "sensor.missing")

    assert result["errors"] == {CONF_STATISTIC_ID: "statistic_not_found"}


async def test_mean_statistic_rejected(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    start = _series_start()
    await _import(
        hass,
        _metadata(ENTITY_STAT, has_sum=False),
        [{"start": start, "mean": 1.0, "min": 1.0, "max": 1.0}],
    )

    result = await _to_step(hass, ENTITY_STAT)

    assert result["errors"] == {CONF_STATISTIC_ID: "not_sum_statistic"}


@pytest.mark.parametrize(
    ("skip", "extra", "reason"),
    [
        (range(0), {}, "no_gaps"),
        (HOLE, {CONF_MANUAL_START: "2026-01-01 00:00:00"}, "manual_incomplete"),
        (
            HOLE,
            {
                CONF_MANUAL_START: "2026-01-02 00:00:00",
                CONF_MANUAL_END: "2026-01-01 00:00:00",
            },
            "manual_order",
        ),
    ],
)
async def test_search_errors(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    skip: range,
    extra: dict[str, str],
    reason: str,
) -> None:
    await _import(hass, _metadata(ENTITY_STAT), _statistics(_series_start(), skip))

    result = await _to_step(hass, ENTITY_STAT, SEARCH_INPUT | extra)

    assert result["step_id"] == "search"
    assert result["errors"] == {"base": reason}


async def test_no_data_in_window(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    await _import(hass, _metadata(ENTITY_STAT), _statistics(_series_start(), HOLE))

    result = await _to_step(
        hass, ENTITY_STAT, {CONF_LOOKBACK: {"hours": 1}, CONF_DETECTION: {}}
    )

    assert result["errors"] == {"base": "no_data"}


async def test_manual_window(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    start = _series_start()
    await _import(hass, _metadata(ENTITY_STAT), _statistics(start, HOLE))
    local = dt_util.as_local
    manual = {
        CONF_MANUAL_START: local(start + timedelta(hours=HOLE.start)).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        CONF_MANUAL_END: local(start + timedelta(hours=HOLE.stop)).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
    }

    result = await _to_step(hass, ENTITY_STAT, SEARCH_INPUT | manual, LINEAR_INPUT)

    assert result["step_id"] == "preview"
    assert result["description_placeholders"]["dead_hours"] == str(len(HOLE))


async def test_profile_needs_baseline(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    await _import(hass, _metadata(ENTITY_STAT), _statistics(_series_start(), HOLE))

    result = await _to_step(
        hass,
        ENTITY_STAT,
        SEARCH_INPUT,
        {CONF_GAP: "0", CONF_DISTRIBUTION: "profile"},
    )

    assert result["step_id"] == "gap"
    assert result["errors"] == {"base": "baseline_too_thin"}


async def test_data_changed_after_preview(
    recorder_mock: Recorder, hass: HomeAssistant
) -> None:
    result = await _to_preview(hass)
    hole_start = _series_start() + timedelta(hours=HOLE.start)
    await _import(
        hass,
        _metadata(ENTITY_STAT),
        [
            {
                "start": hole_start,
                "sum": INITIAL + HOLE.start + 1,
                "state": INITIAL + HOLE.start + 1,
            }
        ],
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "commit"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "data_changed"


async def test_import_failed(recorder_mock: Recorder, hass: HomeAssistant) -> None:
    result = await _to_preview(hass)

    with patch(
        "custom_components.stats_backfill.config_flow.async_apply_plan",
        side_effect=HomeAssistantError("boom"),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "commit"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "import_failed"


@pytest.mark.parametrize(
    ("fail", "reason"), [(False, "committed"), (True, "backup_failed")]
)
async def test_backup_then_commit(
    recorder_mock: Recorder, hass: HomeAssistant, fail: bool, reason: str
) -> None:
    calls: list[ServiceCall] = []

    async def create_automatic(call: ServiceCall) -> None:
        calls.append(call)
        if fail:
            raise HomeAssistantError("backup failed")

    hass.services.async_register(BACKUP_DOMAIN, BACKUP_SERVICE, create_automatic)
    result = await _to_preview(hass)
    assert "backup_commit" in result["menu_options"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "backup_commit"}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(result["flow_id"])

    assert len(calls) == 1
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
