# retention-sched

A records retention schedule engine for small GRC and records teams. You give it a retention
schedule, a record inventory and your legal holds. It tells you, for any date, which records
have reached the end of retention, which are held, which are still waiting on a trigger event,
and what comes due over the next months. It writes an approval sheet and an append-only,
hash-chained disposition log.

![Overview of a disposition run](docs/overview.png)

## Read this first

- **Not legal advice.** Retention periods, trigger events, citations and legal hold obligations
  depend on jurisdiction, industry and your own counsel. Every period, citation and hold in this
  tool is supplied by you. The citation field is free text that the tool stores and prints; it
  does not check it.
- **It does not delete anything.** It only produces lists, reports and a log. People decide and
  carry out disposal in the systems that hold the records.
- The demo data is synthetic: a fictional organization, made-up record ids and custodians named
  like "Custodian 07". No real schedule or legal citation is included.

## Install

Python 3.11 or newer. No runtime dependencies; xlsx input and output need the optional extra.

```
pip install -e ".[xlsx]"        # add ,dev for pytest and ruff
retention-sched --version
```

## Quick start

```
retention-sched generate --out demo                      # synthetic schedule, inventory, holds, exceptions
retention-sched lint-schedule demo/schedule.toml --holds demo/holds.csv --inventory demo/inventory.csv
retention-sched evaluate --data demo --as-of 2026-12-01 --out out --formats csv,json,xlsx,md,html
retention-sched forecast --data demo --as-of 2026-12-01 --months 12
retention-sched dispose  --data demo --as-of 2026-12-01 --approve-by "Custodian 07" --log disposition_log.csv --out signoff
retention-sched verify-log disposition_log.csv --expect-head <head hash printed by dispose>
retention-sched eval                                     # differential test + mutation test
```

`--data DIR` picks up `schedule.toml` (or `.csv`), `inventory.csv` (or `.xlsx`), `holds.csv`
(or `.toml`) and `exceptions.csv` from one folder. Each can also be given on its own
(`--schedule`, `--inventory`, `--holds`, `--exceptions`). The `generate` demo includes a few
deliberate problems (a series with no retention, a rule using an undeclared event, a hold naming a
retired series) so lint and conflict reporting have something to show; `--clean` leaves them out.

## Retention expressions

```
expression := "permanent"
            | duration "after" trigger
            | "until" event [ "+" duration ]
duration   := term { ["+"] term }          e.g. 7y, 18m, 90d, 2w, 1y6m, "1 year + 6 months"
unit       := y|yr|years  m|mo|months  w|wk|weeks  d|days      (m is months, never minutes)
trigger    := "created" | event
event      := "event:" NAME | "superseded"  (superseded is short for event:superseded)
```

| Expression | Meaning |
|---|---|
| `7y after event:contract_end` | 7 years after the record's `contract_end` date |
| `3y after created` | 3 years after the record's created date |
| `permanent` | never eligible |
| `until superseded + 1y` | 1 year after the record's `superseded` date |
| `1y6m after created` | 18 months after created |

Errors point at the column:

```
unknown trigger 'contract_end'; write 'event:contract_end' or 'created'
    7y after contract_end
             ^
```

### Date rules

- **Eligible date** = start of the clock + the period. A record is eligible on that date
  (`eligible_on <= as_of`).
- **Cutoff** (schedule-wide `cutoff`, overridable per series): `exact` starts the clock on the
  trigger date; `calendar_year` starts it on 1 January after the trigger's year; `fiscal_year`
  starts it the day after the fiscal year end (`fiscal_year_end = "06-30"`) on or after the trigger.
  Example: created 2018-05-10, `3y after created`: exact 2021-05-10, calendar year 2022-01-01,
  fiscal year ending 06-30 gives 2021-07-01.
- **Years and months** are added as one month count, then days. `1y6m` after 2020-02-29 is
  2021-08-29.
- **Short months and leap days** (`day_overflow`): `clamp` (default) gives the last day of the
  month (2020-02-29 + 1y = 2021-02-28, Jan 31 + 1m = Feb 28 or 29); `roll` gives the first day
  of the next month (2021-03-01). 2020-02-29 + 4y stays 2024-02-29. Century rules apply
  (2100 is not a leap year).
- **Missing trigger**: if the trigger event has no date, the record stays retained with status
  `event_pending`. A missing created date is treated the same way.

## Inputs

**Schedule (TOML)**

```toml
[schedule]
name = "Example schedule"
cutoff = "calendar_year"        # exact | calendar_year | fiscal_year
fiscal_year_end = "06-30"
day_overflow = "clamp"          # clamp | roll
events = ["contract_end", "superseded", "termination"]

[[series]]
id = "CON-AGR"
title = "Contracts and agreements"
retention = "7y after event:contract_end"
trigger_events = ["contract_end"]
disposition = "review"          # destroy | transfer | review
citation = "Free text you supply"
cutoff = "exact"                # optional per-series override
```

A CSV schedule has one series per row: `series_id,title,retention,trigger_events,disposition,citation,cutoff`.
The settings then come from `--cutoff`, `--fiscal-year-end` and `--day-overflow`, and the declared
events are the union of the `trigger_events` column.

**Inventory (CSV or xlsx):** `record_id, series_id, system (or location), owner, created`, plus one
`event:<name>` column per event type (`event:contract_end`). `series_id` may list several series
separated by `;`.

**Legal holds (CSV or TOML `[[hold]]`):** `hold_id, title, series, record_ids, custodians, date_from,
date_to, start, release`. Lists are `;` separated. A hold covers a record when the record id is
named, or when every scope field that is set matches (series, custodian = record owner, created
date within `date_from..date_to`). A record with no created date matches a date range, so it is
preserved when unsure. A hold is active from `start` (inclusive) until `release` (exclusive).

**Exceptions (CSV, optional):** `exception_id, record_id, override, retain_until, reason`.
`override` is a retention expression that replaces the schedule rule for that record;
`retain_until` sets a floor on the eligible date.

## What it reports

Statuses: `eligible`, `retained`, `permanent`, `event_pending`, `no_rule`, `unmapped`, `on_hold`.
Held records keep their `base_status` and list every hold that covers them. Releasing a hold
(or evaluating after its release date) recomputes the record's normal status.

Conflicts and lint:

| Check | Level |
|---|---|
| record mapped to several series (longest retention wins: no rule > permanent > event pending > latest date; the winner is reported) | info |
| record mapped to an unknown series | error |
| series with no retention, or an expression that does not parse | error |
| rule references an event the schedule does not declare | error |
| hold references an unknown series, has no scope, or is released before it starts | error |
| bad disposition or cutoff value, duplicate ids, unparseable dates | error |
| inventory event columns the schedule does not declare, events before created | warning |

Outputs from `evaluate --out`: `results.csv`, `eligible.csv`, `approval_sheet.csv`, `issues.csv`,
`forecast.csv`, `results.json`, `results.xlsx`, `memo.md` and `report.html` (self-contained, no
external requests, light and dark themes).

![Forecast view](docs/forecast.png)

## The disposition log

`dispose` appends one CSV row per eligible record with the run id, as-of date, approver and the
record details. Each row stores the previous row's hash and its own
`sha256(json([prev_hash, ...fields]))`. `verify-log` recomputes the chain and reports the line
where it breaks:

- an edited field: `entry_hash does not match its contents`
- an edited row whose hash was recomputed: the next row's `prev_hash` no longer matches
- a deleted, inserted or moved row: `seq` and `prev_hash` errors

Cutting rows off the end leaves a valid, shorter chain. `dispose` prints the head hash; keep it
somewhere else and pass it to `verify-log --expect-head` to catch truncation. Records already in
the log are skipped on a rerun, and `dispose` refuses to append to a log that fails verification.

The hash chain shows tampering; it does not prevent it, and it does not identify who signed.
Anyone who can rewrite the whole file can rebuild a valid chain. Store the head hash and the
signed approval sheet outside the log.

## Safety details

- Every CSV and xlsx cell that starts with `=`, `+`, `-`, `@`, tab, CR or LF is prefixed with `'`
  so spreadsheets do not run it as a formula. The disposition log hashes the guarded text.
- Paths go through `pathlib`; files are read as UTF-8 (BOM tolerated) and written with
  `newline=""`, so the same commands work on Windows and Linux, including paths with spaces.
- The HTML report embeds its data as escaped JSON and escapes every value it renders.

## Evaluation

`retention-sched eval` builds random schedules (random expression spellings, invalid
expressions, all three cutoffs, random fiscal year ends, both overflow modes), random inventories
biased toward leap days, month ends, fiscal year boundaries and records that fall due exactly on
the as-of date, random holds with start and release dates around the as-of date, and random
exceptions. Each case is written to real TOML and CSV files and loaded through the normal loaders.
A separate implementation (`oracle.py`: regex parsing, month-by-month stepping, its own leap
rule, plain loops) evaluates the same case, and every record's status, base status, eligible
date, winning series, action, holds and pending event are compared.

Run on Windows, Python 3.14, seed 20261205:

| Run | Cases | Records | Mismatches |
|---|---|---|---|
| `eval` (default) | 200 | 12,000 | 0 |
| `eval --cases 1000 --records 60 --mutant-cases 200` | 1,000 | 60,000 | 0 |

Mutation test: each mutant patches one deliberate bug into the engine and reruns the
differential check (200 cases, 12,000 records each in the larger run).

| Mutant | Bug injected | Mismatches found |
|---|---|---|
| roll_treated_as_clamp | `day_overflow = roll` ignored | 29 |
| feb_always_28 | leap years ignored | 107 |
| days_before_months | days added before months | 331 |
| fy_cutoff_off_by_one | fiscal clock starts on the FY end day | 2,067 |
| calendar_cutoff_dec31 | calendar clock starts 31 December | 1,676 |
| hold_release_ignored | released holds stay active | 1,072 |
| hold_release_inclusive | hold still active on its release day | 366 |
| hold_custodian_ignored | custodian scope skipped | 967 |
| shortest_retention_wins | multi-series picks the earliest date | 1,743 |
| pending_uses_created | missing event falls back to created date | 1,764 |
| eligible_strictly_after | as-of boundary uses `<` instead of `<=` | 361 |
| weeks_as_5_days | week unit counted as 5 days | 551 |

12 of 12 mutants caught. The oracle was written by the same author from the same spec, so
agreement is evidence that the code does what the spec says, not that the spec is right for your
jurisdiction. The hand-checked date cases in `tests/test_dates.py` cover the spec itself.

## Development

```
pip install -e ".[dev,xlsx]"
ruff check .
pytest
```

CI runs ruff and pytest on Ubuntu and Windows with Python 3.11 and 3.14.

## Limits

- One date per event type per record. Repeating events (several contract renewals) need one
  record row per instance or a pre-computed latest date.
- No business-day or holiday calendars; all periods are calendar periods.
- Holds scope by series, named records, custodian (matched to the record owner) and created-date
  range only. Holds on systems or keywords are not modelled.
- `superseded` is an ordinary event date; the tool does not link a record to the one that
  replaced it.
- The log's `logged_at` uses the machine clock; there is no trusted timestamp or signature.

## Related projects

- [vendor-risk](https://github.com/chasebuilds/vendor-risk): vendor security risk tracker
- [access-review](https://github.com/chasebuilds/access-review): identity and access review for small organizations

## License

MIT. See `LICENSE`.
