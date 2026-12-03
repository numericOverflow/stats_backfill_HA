"""Config flow and backfill wizard (options flow) for Statistics Backfill."""

import asyncio
from contextlib import suppress
from datetime import datetime
from typing import Any

from homeassistant.components.recorder.models import StatisticMetaData
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.selector import (
    DateTimeSelector,
    DurationSelector,
    DurationSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    StatisticSelector,
)
from homeassistant.util import dt as dt_util
import probatio

from .const import (
    BACKUP_DOMAIN,
    BACKUP_SERVICE,
    CONF_DETECTION,
    CONF_DISTRIBUTION,
    CONF_FLAT_EPSILON,
    CONF_GAP,
    CONF_LOOKBACK,
    CONF_MANUAL_END,
    CONF_MANUAL_START,
    CONF_MIN_FLAT_HOURS,
    CONF_MIN_GAP_HOURS,
    CONF_MIN_PROFILE_DAYS,
    CONF_SPIKE_FACTOR,
    CONF_STATISTIC_ID,
    DEFAULT_FLAT_EPSILON,
    DEFAULT_LOOKBACK,
    DEFAULT_MIN_FLAT_HOURS,
    DEFAULT_MIN_GAP_HOURS,
    DEFAULT_MIN_PROFILE_DAYS,
    DEFAULT_SPIKE_FACTOR,
    DISPLAY_BAR_BLOCKS,
    DISPLAY_BAR_WIDTH,
    DISPLAY_COMPARE_BLOCK,
    DISPLAY_DATE_FORMAT,
    DISPLAY_DATETIME_FORMAT,
    DISPLAY_PRECISION,
    DOMAIN,
    MANUAL_ANCHOR_MARGIN,
    TITLE,
)
from .engine import (
    HOUR,
    BackfillError,
    DetectionParams,
    Distribution,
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
)
from .recorder_io import async_apply_plan, async_fetch_rows, async_get_metadata

STEP_GAP = "gap"
MENU_COMMIT = "commit"
MENU_BACKUP_COMMIT = "backup_commit"
MENU_CANCEL = "cancel"


HOURS_SELECTOR = NumberSelector(
    NumberSelectorConfig(
        min=1, step=1, unit_of_measurement="h", mode=NumberSelectorMode.BOX
    )
)

STATISTIC_SCHEMA = probatio.Schema(
    # Optional: frontend throws on initial data for a Required statistic selector.
    {probatio.Optional(CONF_STATISTIC_ID): StatisticSelector()}
)

DETECTION_SCHEMA = probatio.Schema(
    {
        probatio.Required(
            CONF_MIN_GAP_HOURS, default=DEFAULT_MIN_GAP_HOURS
        ): HOURS_SELECTOR,
        probatio.Required(
            CONF_MIN_FLAT_HOURS, default=DEFAULT_MIN_FLAT_HOURS
        ): HOURS_SELECTOR,
        probatio.Required(
            CONF_SPIKE_FACTOR, default=DEFAULT_SPIKE_FACTOR
        ): NumberSelector(
            NumberSelectorConfig(min=1, step="any", mode=NumberSelectorMode.BOX)
        ),
        probatio.Required(
            CONF_FLAT_EPSILON, default=DEFAULT_FLAT_EPSILON
        ): NumberSelector(
            NumberSelectorConfig(min=0, step="any", mode=NumberSelectorMode.BOX)
        ),
        probatio.Required(
            CONF_MIN_PROFILE_DAYS, default=DEFAULT_MIN_PROFILE_DAYS
        ): NumberSelector(
            NumberSelectorConfig(
                min=1, step=1, unit_of_measurement="d", mode=NumberSelectorMode.BOX
            )
        ),
    }
)

SEARCH_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_LOOKBACK, default=DEFAULT_LOOKBACK): DurationSelector(
            DurationSelectorConfig(enable_day=True, enable_second=False)
        ),
        probatio.Optional(CONF_MANUAL_START): DateTimeSelector(),
        probatio.Optional(CONF_MANUAL_END): DateTimeSelector(),
        probatio.Required(CONF_DETECTION): section(
            DETECTION_SCHEMA, {"collapsed": True}
        ),
    }
)


def _local_text(timestamp: float) -> str:
    return dt_util.as_local(dt_util.utc_from_timestamp(timestamp)).strftime(
        DISPLAY_DATETIME_FORMAT
    )


def _amount(value: float) -> str:
    return f"{value:,.{DISPLAY_PRECISION}f}"


def _clock_hour(hour: int) -> str:
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def _bar(value: float, peak: float, *, solid: bool) -> str:
    cells = value / peak * DISPLAY_BAR_WIDTH if peak > 0 else 0.0
    if not solid:
        return DISPLAY_COMPARE_BLOCK * round(cells)
    steps = len(DISPLAY_BAR_BLOCKS)
    full, rest = divmod(round(cells * steps), steps)
    partial = DISPLAY_BAR_BLOCKS[rest - 1] if rest else ""
    return DISPLAY_BAR_BLOCKS[-1] * full + partial


def _manual_window(user_input: dict[str, Any]) -> tuple[datetime, datetime] | None:
    start_text = user_input.get(CONF_MANUAL_START)
    end_text = user_input.get(CONF_MANUAL_END)
    if start_text is None and end_text is None:
        return None
    if start_text is None or end_text is None:
        raise BackfillError("manual_incomplete")
    # Naive selector values are local time; as_utc applies the HA time zone.
    start = dt_util.as_utc(dt_util.parse_datetime(start_text, raise_on_error=True))
    end = dt_util.as_utc(dt_util.parse_datetime(end_text, raise_on_error=True))
    if start >= end:
        raise BackfillError("manual_order")
    return start, end


class BackfillOptionsFlow(OptionsFlow):
    """Wizard: pick statistic, search window, gap, preview, then commit or cancel."""

    def __init__(self) -> None:
        """Initialize wizard state."""
        self._metadata: StatisticMetaData | None = None
        self._search_input: dict[str, Any] | None = None
        self._gap_input: dict[str, Any] | None = None
        self._params: DetectionParams | None = None
        self._min_profile_days = DEFAULT_MIN_PROFILE_DAYS
        self._rows: list[Row] = []
        self._gaps: list[Gap] = []
        self._distribution = Distribution.LINEAR
        self._plan: Plan | None = None
        self._fingerprint = ""
        self._backup_task: asyncio.Task[Any] | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the statistic to repair."""
        errors: dict[str, str] = {}
        if user_input is not None and not user_input.get(CONF_STATISTIC_ID):
            errors[CONF_STATISTIC_ID] = "statistic_required"
        elif user_input is not None:
            metadata = await async_get_metadata(
                self.hass, user_input[CONF_STATISTIC_ID]
            )
            if metadata is None:
                errors[CONF_STATISTIC_ID] = "statistic_not_found"
            elif not metadata["has_sum"]:
                errors[CONF_STATISTIC_ID] = "not_sum_statistic"
            else:
                self._metadata = metadata
                return await self.async_step_search()
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                STATISTIC_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_search(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a look-back window or a manual window, then detect gaps."""
        assert self._metadata is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            self._search_input = user_input
            try:
                await self._async_load_gaps(user_input)
            except BackfillError as err:
                errors["base"] = err.reason
            else:
                self._gap_input = None
                return await self.async_step_gap()
        return self.async_show_form(
            step_id="search",
            data_schema=self.add_suggested_values_to_schema(
                SEARCH_SCHEMA, self._search_input
            ),
            errors=errors,
            description_placeholders={"statistic_id": self._metadata["statistic_id"]},
        )

    async def _async_load_gaps(self, user_input: dict[str, Any]) -> None:
        assert self._metadata is not None
        detection = user_input[CONF_DETECTION]
        self._params = DetectionParams(
            min_gap_hours=int(detection[CONF_MIN_GAP_HOURS]),
            min_flat_hours=int(detection[CONF_MIN_FLAT_HOURS]),
            spike_factor=float(detection[CONF_SPIKE_FACTOR]),
            flat_epsilon=float(detection[CONF_FLAT_EPSILON]),
        )
        self._min_profile_days = int(detection[CONF_MIN_PROFILE_DAYS])

        end = dt_util.utcnow()
        start = end - cv.time_period_dict(user_input[CONF_LOOKBACK])
        manual = _manual_window(user_input)
        if manual is not None:
            start = min(start, manual[0] - MANUAL_ANCHOR_MARGIN)

        self._rows = await async_fetch_rows(self.hass, self._metadata, start, end)
        if not self._rows:
            raise BackfillError("no_data")
        if manual is not None:
            self._gaps = [
                manual_gap(self._rows, manual[0].timestamp(), manual[1].timestamp())
            ]
        else:
            self._gaps = find_gaps(self._rows, self._params)
        if not self._gaps:
            raise BackfillError("no_gaps")

    async def async_step_gap(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick one gap and a distribution mode."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._gap_input = user_input
            gap = self._gaps[int(user_input[CONF_GAP])]
            distribution = Distribution(user_input[CONF_DISTRIBUTION])
            try:
                self._plan = self._build_plan(gap, distribution)
            except BackfillError as err:
                errors["base"] = err.reason
            else:
                self._distribution = distribution
                self._fingerprint = fingerprint(self._rows, gap.t0, gap.t1)
                return await self.async_step_preview()

        schema = probatio.Schema(
            {
                probatio.Required(CONF_GAP, default="0"): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(
                                value=str(index), label=self._gap_label(gap)
                            )
                            for index, gap in enumerate(self._gaps)
                        ],
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                probatio.Required(
                    CONF_DISTRIBUTION, default=Distribution.PROFILE.value
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[mode.value for mode in Distribution],
                        mode=SelectSelectorMode.LIST,
                        translation_key=CONF_DISTRIBUTION,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id=STEP_GAP,
            data_schema=self.add_suggested_values_to_schema(schema, self._gap_input),
            errors=errors,
            description_placeholders={"count": str(len(self._gaps))},
        )

    def _profile_for(
        self, gap: Gap, distribution: Distribution
    ) -> tuple[float, ...] | None:
        """Hour-of-day weights for `distribution`; None means linear."""
        if distribution is Distribution.LINEAR:
            return None
        assert self._params is not None
        exclude = [*find_gaps(self._rows, self._params), gap]
        return hour_profile(
            self._rows,
            exclude,
            dt_util.get_default_time_zone(),
            self._min_profile_days,
        )

    def _build_plan(self, gap: Gap, distribution: Distribution) -> Plan:
        profile = self._profile_for(gap, distribution)
        return build_plan(self._rows, gap, dt_util.get_default_time_zone(), profile)

    def _gap_label(self, gap: Gap) -> str:
        assert self._metadata is not None
        unit = self._metadata["unit_of_measurement"] or ""
        return (
            f"{_local_text(gap.t0 + HOUR)} → {_local_text(gap.t1)} · "
            f"{gap.dead_hours} h "
            f"({gap.missing_hours} missing, {gap.flat_hours} flat) · "
            f"{_amount(gap.delta)} {unit}"
        )

    async def async_step_preview(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the dry run and ask to commit, go back, or cancel."""
        menu = [MENU_COMMIT]
        if self.hass.services.has_service(BACKUP_DOMAIN, BACKUP_SERVICE):
            menu.append(MENU_BACKUP_COMMIT)
        menu += [STEP_GAP, MENU_CANCEL]
        return self.async_show_menu(
            step_id="preview",
            menu_options=menu,
            description_placeholders=self._preview_placeholders(),
        )

    def _preview_placeholders(self) -> dict[str, str]:
        assert self._metadata is not None
        assert self._plan is not None
        unit = self._metadata["unit_of_measurement"] or ""
        gap = self._plan.gap
        days = daily_summary(self._rows, self._plan, dt_util.get_default_time_zone())
        table = "\n".join(
            [
                f"| Date | Current ({unit}) | After ({unit}) | Δ |",
                "|---|---:|---:|---:|",
                *(
                    f"| {day.day.strftime(DISPLAY_DATE_FORMAT)} | {_amount(day.before)}"
                    f" | {_amount(day.after)} | {_amount(day.after - day.before)} |"
                    for day in days
                ),
            ]
        )
        return {
            "statistic_id": self._metadata["statistic_id"],
            "start": _local_text(gap.t0 + HOUR),
            "end": _local_text(gap.t1),
            "dead_hours": str(gap.dead_hours),
            "distribution": self._distribution.value,
            "amount": f"{_amount(gap.delta)} {unit}",
            "inserts": str(self._plan.inserts),
            "updates": str(self._plan.updates),
            "table": table,
            "hour_table": self._hour_table(unit),
        }

    def _hour_table(self, unit: str) -> str:
        """Selected mode first and highlighted; others shown for comparison."""
        assert self._plan is not None
        gap = self._plan.gap
        tz = dt_util.get_default_time_zone()
        selected = self._distribution
        columns = {selected: hour_shares(gap, tz, self._profile_for(gap, selected))}
        for mode in Distribution:
            if mode is selected:
                continue
            with suppress(BackfillError):
                columns[mode] = hour_shares(gap, tz, self._profile_for(gap, mode))
        peak = max(hour.amount for shares in columns.values() for hour in shares)
        note = f"**Backfill Method Selected: {selected.value}.**"
        compared = [mode.value.title() for mode in columns if mode is not selected]
        if compared:
            note += f" {', '.join(compared)} shown only for comparison."
        header = ["Hr", "Time"]
        for mode in columns:
            name = mode.value.title()
            if mode is selected:
                header += [
                    f"**✔ {name} share**",
                    f"**✔ {name} ({unit})**",
                    f"**✔ {name} (Selected)**",
                ]
            else:
                header += [f"{name} share", f"{name} ({unit})", f"{name} (Compare)"]
        lines = [
            f"| {' | '.join(header)} |",
            f"|{'---:|' * 2}{'---:|---:|:---|' * len(columns)}",
        ]
        for hour, shares in enumerate(zip(*columns.values(), strict=True)):
            cells = [str(hour), _clock_hour(hour)]
            for mode, share in zip(columns, shares, strict=True):
                values = [f"{share.share:.1%}", _amount(share.amount)]
                if mode is selected:
                    values = [f"**{value}**" for value in values]
                cells += [*values, _bar(share.amount, peak, solid=mode is selected)]
            lines.append(f"| {' | '.join(cells)} |")
        return f"{note}\n\n" + "\n".join(lines)

    async def async_step_cancel(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Leave without writing anything."""
        return self.async_abort(reason="cancelled")

    async def async_step_backup_commit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a backup with the automatic backup settings, then commit."""
        if self._backup_task is None:
            # Lazy start so the progress dialog is always shown first.
            self._backup_task = self.hass.async_create_task(
                self.hass.services.async_call(
                    BACKUP_DOMAIN, BACKUP_SERVICE, blocking=True
                ),
                eager_start=False,
            )
        if not self._backup_task.done():
            return self.async_show_progress(
                step_id=MENU_BACKUP_COMMIT,
                progress_action="backup",
                progress_task=self._backup_task,
            )
        if self._backup_task.exception() is not None:
            return self.async_show_progress_done(next_step_id="backup_failed")
        return self.async_show_progress_done(next_step_id=MENU_COMMIT)

    async def async_step_backup_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Stop: the backup did not finish, so nothing is written."""
        return self.async_abort(reason="backup_failed")

    async def async_step_commit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verify the rows did not change since the preview, then write."""
        assert self._metadata is not None
        assert self._plan is not None
        gap = self._plan.gap
        current = await async_fetch_rows(
            self.hass,
            self._metadata,
            dt_util.utc_from_timestamp(gap.t0),
            dt_util.utc_from_timestamp(gap.t1 + HOUR),
        )
        if fingerprint(current, gap.t0, gap.t1) != self._fingerprint:
            return self.async_abort(reason="data_changed")
        try:
            await async_apply_plan(self.hass, self._metadata, self._plan)
        except HomeAssistantError as err:
            return self.async_abort(
                reason="import_failed", description_placeholders={"error": str(err)}
            )
        return self.async_abort(
            reason="committed",
            description_placeholders={
                "statistic_id": self._metadata["statistic_id"],
                "rows": str(len(self._plan.rows)),
            },
        )


class StatsBackfillConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the single config entry that hosts the wizard."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm setup."""
        if user_input is not None:
            return self.async_create_entry(title=TITLE, data={})
        return self.async_show_form(step_id="user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> BackfillOptionsFlow:
        """Return the backfill wizard."""
        return BackfillOptionsFlow()
