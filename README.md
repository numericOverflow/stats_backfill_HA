# Statistics Backfill

A Home Assistant custom integration with a wizard that spreads an outage lump in a cumulative statistic (water, gas, energy meter totals) over the outage hours. The lump that landed on the reconnect hour is moved back to the hours where the usage happened.

It uses only the public recorder statistics API. It does not use SQL and does not edit `.storage`.

## What it changes

- Changes: hourly long-term statistics (`sum` and `state`) for the hours between the last good row and the first row after the outage. Missing hours are inserted. Flat hours are updated.
- Does not change: rows before or after the gap, 5-minute short-term statistics, or state history.
- **There is no undo.** Use **Create backup, then commit** if you want a rollback point.

## Install

1. HACS → Custom repositories → add `https://github.com/numericOverflow/stats_backfill_HA` as an Integration.
2. Install **Statistics Backfill** and restart Home Assistant.
3. Settings → Devices & services → Add integration → **Statistics Backfill**.

Requires Home Assistant 2026.10 or later.

## Use

Settings → Devices & services → Statistics Backfill → **Configure**.

1. **Pick a statistic.** It must have a sum (a `total` or `total_increasing` sensor, or an external statistic with a sum).
2. **Search window.** Set the look-back. Or set a manual gap start and end to skip detection.
3. **Pick a gap and distribution.**
   - **Linear**: the lump is spread evenly over the gap hours.
   - **Profile**: the lump follows your mean usage per hour of the day, from normal hours in the look-back window.
4. **Dry run.** Shows daily totals now and after the change. Then choose **Commit**, **Create backup, then commit**, **Back**, or **Cancel**.

Before writing, the wizard reads the rows again. If they changed after the dry run, it stops and writes nothing.

## Detection settings

| Setting | Default | Meaning |
|---|---|---|
| Minimum missing hours | 3 | A stretch with at least this many hours without statistics is a gap. |
| Minimum flat hours | 12 | A stretch with at least this many hours without usage, followed by a spike, is a gap. |
| Spike factor | 5 | The spike must be at least this many times the mean hourly usage. |
| Flat tolerance | 0 | Hourly changes up to this value count as no usage. |
| Minimum profile baseline | 7 days | Days of normal data that profile mode needs. |

Two outage types are found:

- **Missing hours**: the sensor was `unavailable`, so the recorder stored no rows.
- **Flat, then spike**: the sensor kept its last value (no availability topic or `expire_after`), so the recorder stored flat rows.

## Limits

- One gap per commit.
- Gaps where the meter value goes down (reset) or `last_reset` changes are refused.
- External statistics can be overwritten later by the integration that owns them.

## Remove

Settings → Devices & services → Statistics Backfill → Delete. Then remove it in HACS. Statistics already written stay as they are.
