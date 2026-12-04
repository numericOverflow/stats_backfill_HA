# Statistics Backfill

A Home Assistant custom integration with a wizard that spreads an outage lump in a cumulative statistic (water, gas, energy meter totals) over the outage hours. The lump that landed on the reconnect hour is moved back to the hours where the usage happened.

It uses only the public recorder statistics API. It does not use SQL and does not edit `.storage`.

![Hourly statistics before and after a backfill: the outage lump is spread over the missing hours](docs/images/00_animated_stats_fix.gif)

# It's not perfect, but it's far better than nothing.
It might eat your babies and break your data, but it probably wont.©  It should clean up your stats a bit and as with everything, take a backup before you do anything and ***use at your own risk***.  I guided AI to make this. I would say it's slightly better than vibe coded trash but it's got vibe-tendencies. I vetted for my needs and seems to work good enough for me.  You're welcome to use it too, but don't complain if it breaks or doesn't fit your super-duper niche situation just exactly right. [YMMV](https://en.wiktionary.org/wiki/your_mileage_may_vary)
## What it changes

- Changes: hourly long-term statistics (`sum` and `state`) for the hours between the last good row and the first row after the outage. Missing hours are inserted. Flat hours are updated.
- Does not change: rows before or after the gap, 5-minute short-term statistics, or state history.
- **There is no undo.** Use **Create backup, then commit** if you want a rollback point.
## What it won't change

The raw sensor data still shows the outage, as `unavailable` or as a flat line followed by a jump:

- State history: history graphs within the recorder retention period, and the logbook.
- 5-minute short-term statistics, for example a statistics graph with a 5-minute period.

This is expected. The raw data records what the sensor reported; the long-term statistics record where the usage belongs.
## Where the fix shows

Only the hourly long-term statistics are repaired. Views built on them show the filled hours:

- Energy dashboard.
- Statistics graph and statistic cards with an hourly or longer period.
- History graphs for time ranges older than the recorder keeps raw states.

## How to Install

1. HACS → Custom repositories → add `https://github.com/numericOverflow/stats_backfill_HA` as an Integration.
2. Install **Statistics Backfill** and restart Home Assistant.
3. Settings → Devices & services → Add integration → **Statistics Backfill**.

Requires Home Assistant 2026.10 or later.

## How to Use

Settings → Devices & services → Statistics Backfill → **Configure**.

1. **Pick a statistic.** It must have a sum (a `total` or `total_increasing` sensor, or an external statistic with a sum).
2. **Search window.** Set the look-back. Or set a manual gap start and end to skip detection.
3. **Pick gaps and distribution.** All detected gaps are selected. Clear any you want to skip.
   - **Profile** (default): each lump follows your mean usage per hour of the day, from normal hours in the look-back window.
   - **Linear**: each lump is spread evenly over its gap hours.
4. **Dry run.** Shows each gap, daily totals now and after the change, and the usage added per hour of day. Then choose **Commit**, **Create backup, then commit**, **Back**, or **Cancel**.

Before the dry run, every plan is checked: gaps do not overlap, values never go down, and each gap's added usage equals its lump. Before writing, the wizard reads the rows again. If they changed after the dry run, it stops and writes nothing.

## Automation via Action: `stats_backfill.fill_gaps`

Runs the same detection, plan, and check without the wizard, so an automation can clean up gaps on a schedule. It writes nothing unless `dry_run` is `false`.

| Field | Default | Meaning |
|---|---|---|
| `statistic_id` | (required) | The cumulative statistic to repair. |
| `lookback` | 30 days | How far back from now to search for gaps. |
| `distribution` | `profile` | `profile` or `linear`. |
| `fallback_to_linear` | `true` | Use linear when there is not enough normal data for profile mode. If `false`, the action fails. |
| `settle_time` | 2 hours | Gaps that ended less than this long ago are left alone. |
| `dry_run` | `true` | Only report what would change. |
| `backup` | `false` | Create a backup before writing. |
| Detection settings | See below | Same as the wizard. |

A gap that cannot be filled (for example a meter reset) is skipped and listed in the response. If the safety check fails, nothing is written. A filled gap is not detected again, so it is safe to run the action repeatedly.

The response contains `filled`, `skipped`, `unsettled`, `amount`, and `rows_written`.

```yaml
triggers:
  - trigger: time
    at: "03:30:00"
actions:
  - action: stats_backfill.fill_gaps
    data:
      statistic_id: sensor.water_meter_reading
      lookback:
        days: 3
      dry_run: false
    response_variable: backfill
  - action: logbook.log
    data:
      name: Statistics Backfill
      message: "{{ backfill.filled | count }} gap(s) filled, {{ backfill.rows_written }} rows written"
```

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

- Gaps where the meter value goes down (reset) or `last_reset` changes are refused.
- External statistics can be overwritten later by the integration that owns them.

## Remove

Settings → Devices & services → Statistics Backfill → Delete. Then remove it in HACS. Statistics already written stay as they are.

## Screenshots

![Pick the gaps you want to backfill](docs/images/pick_gaps.gif)

![Example dry run of backfill](docs/images/dry_run.gif)