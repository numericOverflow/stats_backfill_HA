"""Recorder access. DB reads run in the recorder executor; writes use the import API."""

from datetime import datetime
from functools import partial

from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    async_import_statistics,
    get_metadata,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers.recorder import get_instance
from homeassistant.util import dt as dt_util

from .engine import Plan, Row


async def async_get_metadata(
    hass: HomeAssistant, statistic_id: str
) -> StatisticMetaData | None:
    """Return stored metadata for a statistic, or None if it does not exist."""
    result = await get_instance(hass).async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={statistic_id})
    )
    if statistic_id not in result:
        return None
    return result[statistic_id][1]


async def async_fetch_rows(
    hass: HomeAssistant,
    metadata: StatisticMetaData,
    start: datetime,
    end: datetime,
) -> list[Row]:
    """Return hourly rows in `[start, end)` in the stored unit."""
    statistic_id = metadata["statistic_id"]
    unit_class = metadata["unit_class"]
    unit = metadata["unit_of_measurement"]
    # Request the stored unit so values are never converted to the display unit.
    units = {unit_class: unit} if unit_class and unit else None
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        end,
        {statistic_id},
        "hour",
        units,
        {"state", "sum", "last_reset"},
    )
    rows = [
        Row(
            start=raw["start"],
            sum=total,
            state=raw.get("state"),
            last_reset=raw.get("last_reset"),
        )
        for raw in result.get(statistic_id, [])
        if (total := raw.get("sum")) is not None
    ]
    return sorted(rows, key=lambda row: row.start)


def _to_statistic_data(row: Row) -> StatisticData:
    data: StatisticData = {
        "start": dt_util.utc_from_timestamp(row.start),
        "sum": row.sum,
    }
    if row.state is not None:
        data["state"] = row.state
    if row.last_reset is not None:
        data["last_reset"] = dt_util.utc_from_timestamp(row.last_reset)
    return data


async def async_apply_plan(
    hass: HomeAssistant, metadata: StatisticMetaData, plan: Plan
) -> None:
    """Queue the upsert in the recorder, then wait for its pending work."""
    import_metadata: StatisticMetaData = {
        "mean_type": metadata["mean_type"],
        "has_sum": metadata["has_sum"],
        "name": metadata["name"],
        "source": metadata["source"],
        "statistic_id": metadata["statistic_id"],
        "unit_class": metadata["unit_class"],
        "unit_of_measurement": metadata["unit_of_measurement"],
    }
    statistics = [_to_statistic_data(row) for row in plan.rows]
    if valid_entity_id(metadata["statistic_id"]):
        async_import_statistics(hass, import_metadata, statistics)
    else:
        async_add_external_statistics(hass, import_metadata, statistics)
    await get_instance(hass).async_block_till_done()
