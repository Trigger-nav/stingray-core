# Ticket E1 — Per-engine telemetry: engine instance in the capture store

Status: **done (2026-11-29)**. Implementation record, two deviations, and one
pre-existing defect found and fixed are in §6. Priority: **blocker for the Green
Storm install** (twin-engine CTV, CMDC7 WP1 data campaign) — as shipped, the
capture store keeps one engine's fuel rate, not the vessel's.

## 1. The defect (verified against the code, SYN1 finding #2)

`capture/store.py`'s telemetry table has `PRIMARY KEY (timestamp, source_pgn)`
and writes with `INSERT OR REPLACE`. A twin-engine vessel emits two
PGN 127489 (engine dynamic / fuel rate) and two PGN 127488 (engine rapid /
RPM) messages per instant — one per engine instance. The second row replaces
the first: silently, half the vessel's fuel disappears from the record.
`tests/test_synth_replay.py::test_capture_store_collapses_multi_engine_rows_known_gap`
pins the behaviour; this ticket flips that test deliberately.

## 2. Design

### Schema

- Add `engine_instance INTEGER NOT NULL DEFAULT 0` to the telemetry table;
  primary key becomes `(timestamp, source_pgn, engine_instance)`.
  `NOT NULL DEFAULT 0` rather than nullable: SQLite permits NULL in non-INTEGER
  primary-key columns (a known footgun — NULLs compare unequal, so duplicate
  "NULL-instance" rows would silently multiply instead of replacing). Non-engine
  PGNs (position, COG/SOG) write instance 0 always.
- **Migration**: SQLite cannot alter a primary key in place. Use
  `PRAGMA user_version` (currently unset = 0 → version 1): on `connect()`, if
  the table exists at version 0, rebuild (`CREATE TABLE telemetry_new …`,
  `INSERT … SELECT …, 0 AS engine_instance`, drop, rename) inside one
  transaction, then set `user_version = 1`. Existing bench DBs migrate
  losslessly (their data was single-engine-collapsed already; nothing to
  recover, nothing to lose). WAL mode and the existing busy-timeout semantics
  unchanged; migration tested under the same cross-process concurrency test
  the store already has.

### Decode path

- `capture/pgn.py` / `capture/service.py`: extract the `instance` field from
  decoded 127488/127489 (the `nmea2000` library exposes it; the B5-sim
  builders already take `instance=` — confirming the field exists end-to-end)
  and thread it through `TelemetrySample` (new field, default 0) into
  `append()`. Unknown/missing instance decodes to 0 **with a logged WARNING
  once per session** — never dropped (graceful degradation), never invented
  beyond the default.

### Downstream semantics — vessel fuel is a SUM, state it once

Per-engine rows are the stored truth. Consumers that want *vessel* fuel rate
must aggregate: add one documented helper in `capture/store.py`
(`vessel_fuel_rate_rows(conn, …)`: SUM of fuel rate over instances per
timestamp, requiring all expected instances present before emitting a row —
a half-reported instant is a gap, not a half-rate vessel) rather than letting
each future consumer invent its own join. The B7 import path and
`fit/` consume passage-level fuel from monitoring exports today, not from this
store — confirm by inventory that nothing currently reads 127489 rows as
vessel totals (expected: nothing does yet; the point is Green Storm's campaign
will).

## 3. Lockstep changes

- Flip the pinned known-gap test to assert both engines' rows survive and that
  the aggregation helper returns the true vessel total (and refuses
  half-reported instants).
- `synth/replay.py` already emits per-instance frames (SYN1) — extend its
  round-trip test to two instances through the migrated store.
- `deploy/README.md` hardware-verification checklist: add "confirm two engine
  instances visible in the store" to the Green Storm commissioning steps.

## 4. Acceptance criteria

1. Two simultaneous 127489 frames (instances 0 and 1) produce two rows; the
   aggregation helper returns their sum; a missing instance yields no vessel
   row for that instant (tested).
2. Migration: a version-0 DB with existing rows opens, migrates in one
   transaction to version 1 with data intact (instance 0), and is idempotent
   on reopen; concurrent-access test still green.
3. The pinned known-gap test is flipped (and the flip is the diff — the
   project's confirm-the-regression-regresses discipline in reverse).
4. Zero diff outside `capture/`, `synth/replay` tests, and docs; `pytest -m ""`
   green; `ruff` clean.

## 5. Out of scope

- Multi-engine *display* in the demo/bridge UI (consumes vessel totals only).
- Fuel-rate sensor calibration/cross-checking between engines (Phase 1
  commissioning territory).
- Any `fit/` change: per-source aggregation to passage level already happens
  upstream of the fit; the new helper is capture-side only.

## 6. Implementation record (2026-11-29)

### What changed (all under `capture/`, plus tests and docs)

- **`capture/store.py`**: `engine_instance INTEGER NOT NULL DEFAULT 0`,
  primary key `(timestamp, source_pgn, engine_instance)`. `SCHEMA_VERSION = 1`
  in `PRAGMA user_version`. `_migrate` runs inside `BEGIN IMMEDIATE`,
  re-reads `user_version` inside the transaction (so racing first opens
  migrate exactly once), and rebuilds a version-0 table by copying every row
  across as instance 0. A file whose version is *newer* than the code is
  refused with a `RuntimeError` rather than opened. `append`/`read_all`
  carry the instance. New `vessel_fuel_rate_rows(conn, expected_instances,
  *, pairing_window_s=0.25, t_start, t_end)` returns `VesselFuelRow`s.
- **`capture/telemetry.py`**: `TelemetrySample.engine_instance: int = 0`.
- **`capture/pgn.py`**: `DecodedField.raw_value` (see deviation 1).
- **`capture/service.py`**: `_engine_instance()` threads the real instance
  into 127488/127489 samples. A missing instance falls back to 0, with one
  `WARNING` per process; the reading is kept, not dropped.

**Consumer inventory** (grep `capture.store`/`from capture` across `api
core fit ingest deploy synth`): `api/routes.py` uses only `query_status`,
whose `sample_count` now counts per-engine rows. That's honest (it's a
row count, not a vessel-sample count) and nothing reads it as more.
`synth/replay.py` writes through `append`. Nothing reads 127489 rows as
vessel totals, as expected. `vessel_fuel_rate_rows` is now the only
definition of vessel fuel over this store.

### Deviations from the plan, each deliberate

1. **The instance comes from `raw_value`, not `value`.** Checked against
   the real `nmea2000` decoder: `instance` is a lookup field that decodes
   to the *label* "Single Engine or Dual Engine Port" for 0, "Dual Engine
   Starboard" for 1, and to `None` for 2 and above. Reading `value` would
   have collapsed every engine past the second to the fallback. `capture.pgn`
   (the library's one wrapper module) gained `DecodedField.raw_value`, so
   the library stays isolated behind it.
2. **Vessel fuel pairs readings in a time window, not on exact
   timestamps.** The plan said "SUM ... per timestamp". But a real gateway
   stamps every CAN frame at receipt (`RawFrame.timestamp = time.time()`
   in both gateway readers), so one cycle's two engine frames land
   milliseconds apart and never share a timestamp. Exact-timestamp
   grouping would pass on synthetic replay (identical stamps) and produce
   nothing but gaps on the real boat. Readings are therefore grouped into
   instants in time order, within `pairing_window_s` = 0.25s (half PGN
   127489's nominal 500ms interval: groups one cycle, never merges two),
   with no instance repeated. A group emits only if it holds exactly
   `expected_instances`, all non-null. Half-reported instants, null
   readings and groups containing an unexpected instance are gaps. All
   five cases are tested, including 12ms and 4ms real-gateway-style
   offsets and a 400ms split that must *not* pair.
   `expected_instances` is a vessel fact the caller supplies. The store
   can't infer it, because "which instances appeared" can't tell a
   switched-off engine from a silent ECU.

### Pre-existing defect found and fixed: the WAL-switch race

The concurrent-migration test (four processes opening one pre-E1 file)
failed at `PRAGMA journal_mode=WAL` with `database is locked`, before the
migration even ran. I checked whether E1 introduced it: HEAD's `connect()`,
run verbatim in an isolated race script, failed **27 of 80** opens (20
trials × 4 processes) on a not-yet-WAL file. SQLite can return
`SQLITE_BUSY` for the exclusive lock the journal-mode switch needs without
consulting the busy handler. This is narrow in production today
(`query_status` skips a missing file, and every store has been WAL since
its first open), but a first-boot race between the capture service and the
planner is plausible, and E1's migration is exactly that path.
`_enable_wal` retries the switch with backoff within the same 5s budget as
`busy_timeout`, and `busy_timeout` is now set first. The concurrent test
runs 5 trials × 4 processes. With the retry temporarily removed it fails;
with the retry it passes 5/5 consecutive runs.

### Acceptance criteria

1. Two simultaneous 127489 frames (instances 0 and 1) produce two rows; the
   helper returns their sum; a missing instance yields no vessel row
   (`tests/test_capture_store.py`, 4 aggregation tests).
2. A version-0 DB built with the exact pre-E1 DDL migrates in one
   transaction to version 1 with data intact (instance 0). It's idempotent
   on reopen, the new key is verified via `PRAGMA table_info`, and a
   newer-than-code file is refused. Concurrent first opens migrate exactly
   once. The existing cross-process read/write test is still green.
3. SYN1's pinned known-gap test is flipped:
   `test_capture_store_collapses_multi_engine_rows_known_gap` (asserted one
   surviving row with half the vessel's fuel) became
   `test_capture_store_keeps_every_engine_and_sums_vessel_fuel` (both
   engines' 127488/127489 rows survive, non-engine PGNs stay instance 0,
   and the helper returns each instant's true vessel total).
4. Changes are confined to `capture/`, tests and docs (the
   `deploy/README.md` commissioning checklist gained the multi-engine
   step). `pytest -m ""` green, `ruff` clean. Real instances 0–3 were
   verified end-to-end through the real encoder/decoder
   (`tests/test_capture_service.py`).
