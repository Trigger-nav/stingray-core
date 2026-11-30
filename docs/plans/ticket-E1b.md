# Ticket E1b — Record the CAN source address on every telemetry row

Status: **done (2026-11-29)**. Implementation record in §6. E1's own follow-up, raised during
its review. Priority: **before any real vessel logging** — like E1, the point
is that data not recorded at capture time is unrecoverable afterwards. Small
by design: one column, one schema bump, one key change, tests.

## 1. Why

PGNs without an instance field (position 129025, COG/SOG 129026) can still
have multiple senders on a real bus — two GPS units, a heading sensor and an
autopilot both emitting COG — distinguished only by **CAN source address**.
`capture/gateway.py`'s `RawFrame` already decodes `source_address`; the store
discards it. Two consequences:

1. A same-timestamp collision between two senders of the same PGN replays the
   E1 collapse one layer up (`INSERT OR REPLACE` on
   `(timestamp, source_pgn, engine_instance)` — both senders record instance
   0). Rare in practice (receipt timestamps differ by milliseconds), but the
   identical bug shape.
2. More practically: an interleaved two-source position stream is recorded
   with no way to tell the sources apart afterwards. The day one GPS degrades,
   the track can't be filtered by sender.

Principle (consistent with E1): **store the bus truth; filter later.** Source
*selection* policy — primary/secondary GPS, deduplication, per-device quality
— is deliberately out of scope here; that is ticket 1.3's
real-vessel-variability job, which this ticket merely makes possible.

## 2. Design

- `source_address INTEGER NOT NULL DEFAULT 255` column (255 = the J1939 null
  address, used only for legacy migrated rows and synthetic rows with no bus
  origin; live capture always has a real 0–253 address from `RawFrame`).
  Same NOT-NULL rationale as E1: SQLite tolerates NULL in non-INTEGER-PK
  columns, and NULLs compare unequal — nullable would turn replace-collapse
  into silent row multiplication.
- Primary key becomes `(timestamp, source_pgn, engine_instance,
  source_address)`.
- Schema version 1 → 2 via the existing `PRAGMA user_version` migration
  mechanism E1 built (`connect()` migrates in one transaction; idempotent on
  reopen; v0 → v2 migrates through both steps). Existing rows get 255.
- `TelemetrySample` gains `source_address: int = 255`; `capture/service.py`
  threads `frame.source_address` through (it is already on every `RawFrame`
  the gateway yields — no decode change needed).
- `vessel_fuel_rate_rows` unchanged in signature and semantics: engine
  identity remains the *instance* (the installer-configured label), never the
  source address (an ECU swap changes the address, not the engine). Stated in
  its docstring.

## 3. Tests

1. Two senders, same PGN, same timestamp, different source addresses → two
   rows (and the pre-E1b collapse is pinned first, then flipped — the E1
   discipline).
2. Migration v1 → v2 and v0 → v2: data intact, legacy rows at 255,
   idempotent reopen, concurrent-access test still green.
3. Replay path (`synth/replay.py`) round-trips with its frames' real source
   addresses recorded.

## 4. Out of scope (named)

- Source selection/deduplication policy and per-device quality scoring —
  ticket 1.3.
- Any change to `vessel_fuel_rate_rows` semantics.
- Device-identity mapping (source address ↔ product info via PGN 60928/126996
  address-claim tracking) — a real 1.3 enabler, noted for its plan, not built
  here; addresses can change at bus restart, which is precisely why identity
  policy is a commissioning/1.3 concern and the store just records what was
  on the wire.

## 5. Companion process changes (no code)

`docs/pilot/install-survey.md` gains two commissioning items (done alongside
this ticket): record each engine's **actual instance number** off the live bus
and its **role** (propulsion vs generator) in the vessel config — the
propulsion set is what `expected_instances` gets for fit-bound aggregation,
and genset instances are excluded from propulsion fitting while still counted
in total-burn reporting; and note every position/COG sender observed on the
bus (source address + device) so 1.3's selection policy starts from a real
inventory.

## 6. Implementation record (2026-11-29)

### What changed (all under `capture/`, plus tests and docs)

- **`capture/store.py`**: `source_address INTEGER NOT NULL DEFAULT 255`.
  Primary key `(timestamp, source_pgn, engine_instance, source_address)`.
  `SCHEMA_VERSION = 2`. E1's single-step migration became an ordered
  step table (`_MIGRATION_STEPS = {1: _step_to_v1, 2: _step_to_v2}`) run
  from the file's version up to current, all inside E1's one
  `BEGIN IMMEDIATE` transaction, so a v0 file goes v0 → v1 → v2 or not at
  all. Each step's starting schema is a frozen literal DDL
  (`_V1_TABLE_DDL`), never derived from the current one, so later schema
  changes can't silently rewrite history. Existing rows get 255.
- **`capture/pgn.py`**: `DecodedPgn.source_address` (default 255,
  `NULL_SOURCE_ADDRESS`), copied from the frame in `decode_frame`.
- **`capture/telemetry.py`**: `TelemetrySample.source_address: int = 255`.
- **`capture/service.py`**: all four mapped PGNs carry
  `decoded.source_address`.
- **`vessel_fuel_rate_rows`**: signature and semantics unchanged (engine
  identity is the instance). Its docstring now states that, and what
  happens with a duplicate sender (below).

### One deviation from the plan

The plan said to thread `frame.source_address` through `capture/service.py`
with "no decode change needed". I put it on `DecodedPgn` in
`decode_frame` instead. `sample_from_decoded_pgn` takes a decoded PGN, not
the frame, so threading it through the service would have meant a new
parameter on that function and on every caller (`_handle_frame`, and
`synth/replay.py`'s `decode_frames`), each one a place to forget it.
Carrying it on the decoded PGN means every current and future consumer
gets it automatically. `synth/replay.py` needed no change.

### Duplicate senders in `vessel_fuel_rate_rows`: found by its own test

I first documented that a duplicate sender (two addresses reporting the
same engine instance) would make the instant a gap. The new test showed
the real behaviour is subtler. The repeated instance closes the open group
(incomplete, so a gap) and starts a new one, which can still pair with the
other engine. The invariant that actually holds, and is now what the
docstring and test state, is that **an engine is never counted twice**.
Which duplicate's reading lands in a complete instant follows arrival
order. Deduplication policy stays with ticket 1.3, as planned.

### Tests

1. The collapse was pinned first: a test asserting two GPS fixes at one
   timestamp leave only the second ran green against the pre-E1b code.
   It was then flipped to `test_two_senders_same_pgn_same_instant_are_two_rows`.
   Also: the same sender at the same instant still replaces.
2. Migration: v1 → v2 (E1-era file, exact E1 DDL, three rows incl. two
   engines) and v0 → v2 through both steps. Data intact, legacy rows at
   255, the full four-column key verified via `PRAGMA table_info`,
   idempotent reopen. **Added:** a failure injected in step 2 of a v0 → v2
   chain rolls the whole file back to v0, not stranded at v1. The existing
   concurrent first-open test (5 × 4 processes) now lands at v2, still
   green. E1's own migration tests were updated from "version 1" to the
   current version, since they test v0 → current.
3. Replay: the B5-sim encoder's real node addresses (GPS `0x17`, engine
   `0x2A`) are recorded exactly through the real decode path into the
   store, never 255. A service test confirms an arbitrary frame address
   (`0x42`) reaches the sample, and that hand-built decoded PGNs default
   to 255.

`pytest -m ""` green, `ruff` clean, changes confined to `capture/`, tests
and docs. §5's install-survey items were already in
`docs/pilot/install-survey.md` (added with this plan), so no change was
needed.
