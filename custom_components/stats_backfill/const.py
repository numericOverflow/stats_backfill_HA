"""Constants for Statistics Backfill."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "stats_backfill"
TITLE: Final = "Statistics Backfill"

CONF_STATISTIC_ID: Final = "statistic_id"
CONF_LOOKBACK: Final = "lookback"
CONF_MANUAL_START: Final = "manual_start"
CONF_MANUAL_END: Final = "manual_end"
CONF_DETECTION: Final = "detection"
CONF_MIN_GAP_HOURS: Final = "min_gap_hours"
CONF_MIN_FLAT_HOURS: Final = "min_flat_hours"
CONF_SPIKE_FACTOR: Final = "spike_factor"
CONF_FLAT_EPSILON: Final = "flat_epsilon"
CONF_MIN_PROFILE_DAYS: Final = "min_profile_days"
CONF_GAP: Final = "gap"
CONF_DISTRIBUTION: Final = "distribution"
CONF_FALLBACK_TO_LINEAR: Final = "fallback_to_linear"
CONF_SETTLE_TIME: Final = "settle_time"
CONF_DRY_RUN: Final = "dry_run"
CONF_BACKUP: Final = "backup"

SERVICE_FILL_GAPS: Final = "fill_gaps"

DEFAULT_LOOKBACK: Final = {"days": 30}
DEFAULT_MIN_GAP_HOURS: Final = 3
# Long enough to skip normal overnight zero-usage runs on water meters.
DEFAULT_MIN_FLAT_HOURS: Final = 12
DEFAULT_SPIKE_FACTOR: Final = 5.0
DEFAULT_FLAT_EPSILON: Final = 0.0
DEFAULT_MIN_PROFILE_DAYS: Final = 7
# Gaps that ended more recently than this are left alone; the meter may still catch up.
DEFAULT_SETTLE_TIME: Final = timedelta(hours=2)

# Extra history fetched before a manual window so an anchor row exists.
MANUAL_ANCHOR_MARGIN: Final = timedelta(days=1)

DISPLAY_DATETIME_FORMAT: Final = "%Y-%m-%d %H:%M"
DISPLAY_DATE_FORMAT: Final = "%Y-%m-%d"
DISPLAY_PRECISION: Final = 3
DISPLAY_BAR_WIDTH: Final = 10
# Bar glyphs for 1/8 to 8/8 of one character cell.
DISPLAY_BAR_BLOCKS: Final = "▏▎▍▌▋▊▉█"
# Whole-cell bar glyph for modes shown only for comparison.
DISPLAY_COMPARE_BLOCK: Final = "░"

BACKUP_DOMAIN: Final = "backup"
BACKUP_SERVICE: Final = "create_automatic"
