"""Shared statistics fixtures for Statistics Backfill tests."""

from collections.abc import Container
from datetime import datetime, timedelta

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
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers.recorder import get_instance
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.stats_backfill.const import DOMAIN, TITLE

ENTITY_STAT = "sensor.water"
EXTERNAL_STAT = "test:water"
INITIAL = 100.0
SERIES_HOURS = 72
HOLE = range(30, 40)
SECOND_HOLE = range(50, 56)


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


def _statistics(start: datetime, skip: Container[int]) -> list[StatisticData]:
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
