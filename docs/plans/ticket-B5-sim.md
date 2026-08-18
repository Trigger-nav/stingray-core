# Ticket B5-sim — NMEA 2000 bench simulator (hardware-in-the-loop capture testing)

Status: **plan** (2026-08-18). Scope: one new tool + one CI-able test + one
bench runbook. Zero `core/` changes; freeze-safe (new `capture/`-side tooling
only, no edits to any existing module). Commits left to Jack.

## 1. Why

`capture/` (ticket B1/B5) — gateway → PGN decode → telemetry normalise →
SQLite — has only ever been exercised against synthetic in-process
`RawFrame`s (`ReplayGateway`) and the `nmea2000` library's own encode/decode
round-trip. It has **never** seen real bytes cross a real CAN bus into a real
gateway. B5's pending manual step (`capture/gateway.py`'s own module docstring:
"A real-hardware verification pass … is listed … as a pending manual step") is
exactly that gap.

A bench simulator closes it without a real vessel: a Kvaser CAN interface
transmits synthetic NMEA 2000 traffic onto a terminated bench bus; a real
YDEN-02 gateway on the same bus serves it over Ethernet to
`capture.service`, which must decode and store it. This ticket builds the
**transmit** side plus a **software** proof that what the simulator emits is
exactly what the pipeline decodes — so the only thing the physical bench adds
is the wire itself, not a second untested codebase.

## 2. Encoder API investigation (done, real installed `nmea2000` 2026.5)

`capture/pgn.py` uses `NMEA2000Decoder().decode(line)`. Its encode counterpart:

- **`NMEA2000Encoder(output_format)`** (`nmea2000/encoder.py`), method
  `.encode(msg: NMEA2000Message, output_format=None) -> N2KEncoded`. Bound to
  one wire format at construction (a format dispatcher; handlers registered in
  `nmea2000/encoder_formats.py`).
- **Output format `N2KFormat.PYTHON_CAN`** returns a **`list[can.message.Message]`**
  — python-can `Message` objects with `arbitration_id` (29-bit, `is_extended_id=True`)
  and `data`, i.e. **directly transmittable via `bus.send()`**. This is the format
  the simulator uses.
- **Message/field model** (`nmea2000/message.py`): `NMEA2000Message` has
  `PGN, id, fields: list[NMEA2000Field], source, destination, priority, timestamp`.
  Each `NMEA2000Field` has `id, value, raw_value, unit_of_measurement, type`.
  The PGN's encode function (`nmea2000.pgns.encode_pgn_<PGN>`) requires **every**
  field present (`get_field_by_id` raises if one is missing); it prefers
  `raw_value` when set, otherwise encodes `value` at the field's own resolution.
- **Fast-packet framing is automatic.** `EncoderBase._encode` calls
  `NMEA2000Decoder.is_fast_pgn(PGN)`; if fast, `_encode_fast_message` splits the
  payload into the multi-frame sequence (6 data bytes in frame 0 after the
  length byte, 7 per continuation frame, sequence counter in the high 3 bits of
  byte 0). Confirmed for our four PGNs: **only 127489 is fast** (129025/129026/
  127488 are single-frame).

### Message construction: decode-a-template → mutate → encode

Rather than hand-populate ~14 fields per PGN, the simulator decodes an
all-zero 8-byte frame for the target PGN to obtain a fully-populated
`NMEA2000Message` template (all fields present), then overrides only the
fields we care about (`field.value = X; field.raw_value = None`) and re-encodes.
Non-target fields keep harmless zero raw values. Verified this yields a valid
encode for all four PGNs.

### The sim↔pipeline bridge (what makes the software test exact)

An encoded `can.message.Message` maps to a `capture.gateway.RawFrame` via the
library-agnostic `decompose_can_id(msg.arbitration_id)` — the **same**
decomposition a real `YachtDevicesEthernetGateway` performs on a received CAN
ID. So `sim → can.Message → RawFrame → capture.pgn.decode_frame →
sample_from_decoded_pgn` is byte-for-byte the production path minus the wire.

### Empirical round-trip (already run, all four PGNs)

| PGN | injected | decoded back | notes |
|-----|----------|--------------|-------|
| 129025 position | lat 43.5, lon 7.02 | 43.5, 7.02 | 1 frame |
| 129026 COG/SOG | cog 217.0°, sog 6.2 m/s | 217.002°, 12.0518 kn | 1 frame; 6.2 m/s ×1.94384 = 12.052 kn |
| 127488 engine rapid | rpm 1850 | 1850 | 1 frame |
| **127489 engine dynamic** | fuelRate 123.4 L/h | 123.4 L/h | **4 frames (8,8,8,7) — fast-packet verified** |

The decoder reassembles 127489 across its 4 frames (stateful
`_decode_fast_message`); intermediate frames decode to `None`, the final frame
yields the complete message — matching `capture/pgn.py`'s documented behaviour.

### Units at the boundary (matches `capture/service.py`)

`sample_from_decoded_pgn` converts cog rad→deg and sog m/s→kn. The simulator
therefore takes **human units** (cog °, sog kn, rpm, L/h, lat/lon °) and
converts to the PGN's raw physical units when setting field values
(`cog = radians(deg)`, `sog = core.units.kn_to_ms(kn)`). Round-trip returns the
original human units, which the test asserts on.

## 3. Deliverables

### 3a. `capture/n2k_sim.py` (new tool)

- **Message builders** (pure, hardware-free, unit-converting):
  `build_position(lat, lon)` (129025), `build_cog_sog(cog_deg, sog_kn)` (129026),
  `build_engine_rapid(rpm)` (127488), `build_engine_dynamic(fuel_rate_lph)` (127489).
  Each returns an `NMEA2000Message` via the template approach above, with a
  per-PGN source address (GPS vs engine, as a real bus has distinct sources)
  and standard priority.
- **`encode_frames(msg) -> list[can.Message]`** via a module-level
  `NMEA2000Encoder(N2KFormat.PYTHON_CAN)`.
- **`SyntheticPassage`**: a deterministic generator of time-varying, plausible
  state — position drifting along a heading, SOG/RPM/fuel-rate co-varying with
  a smooth throttle profile (accel → cruise → manoeuvre), COG wandering a few
  degrees. Realistic bounds (SOG 0–16 kn, RPM 600–2100, fuel 20–380 L/h).
- **`transmit(bus, passage, rate_hz, pgns)`**: per tick, build the enabled
  PGNs at that instant, encode, `bus.send()` each frame. Engine-rapid PGNs
  naturally tick faster on a real bus; v1 sends all enabled PGNs at one CLI
  `--rate` for simplicity (documented).
- **`main()` / CLI**: `--channel` (Kvaser channel index, default 0),
  `--rate` (Hz, default 5), `--pgns` (comma list, default all four),
  `--bitrate` (default 250000), `--duration` (0 = forever), `--source-*` opt.
- **python-can guard**: `import can` at module top is safe (python-can is a
  transitive dep of `nmea2000`, always present). The **Kvaser bus** —
  `can.Bus(interface="kvaser", channel=…, bitrate=250000, fd=False)` with
  29-bit extended IDs — is constructed **only inside the transmit path
  (`main`)**, never at import or in any builder/encoder. So importing the
  module and calling the builders needs no Kvaser canlib driver (confirmed:
  `Kvaser canlib is unavailable` on this dev box, module still imports).

### 3b. `tests/test_n2k_sim.py` (new, CI-able, no hardware) — the acceptance bar

For each of the four PGNs: inject a known value → `encode_frames` →
`decompose_can_id` into `RawFrame`(s) → `capture.pgn.decode_frame` →
`sample_from_decoded_pgn`, and assert the decoded lat/lon/cog/sog/rpm/fuel_rate
match the injected value within tolerance. Explicitly assert **127489 emits >1
CAN frame** and still reassembles to the correct fuel rate — proving fast-packet
end-to-end in software. Also assert single-frame PGNs emit exactly one frame,
and that `SyntheticPassage` stays within plausible bounds. Never constructs a
`can.Bus`, so it runs with no Kvaser present.

### 3c. Bench runbook — `docs/bench-runbook-b5.md`

Physical HIL procedure: wiring (YDEN-02 + Kvaser Leaf/USBcan + two 120 Ω
terminators + 12 V bus power on a DeviceNet-style backbone), a CanKing
single-frame smoke-check for the three non-fast PGNs (129025/129026/127488)
to prove the bus before the sim, running the sim on the Kvaser PC, running
`python3 -m capture.service --gateway yacht-devices --host <yden-ip> …`, and
verifying rows land via `sqlite3`. Notes the software test (3b) is the
prerequisite gate — bench work only starts once it is green.

## 4. Constraints / verification

- **Zero `core/` changes.** Verified mechanically at the end (`git status`,
  diff confined to `capture/n2k_sim.py`, `tests/test_n2k_sim.py`,
  `docs/bench-runbook-b5.md`, and a one-line `python-can` declaration added to
  the `capture` optional-deps group in `pyproject.toml` — python-can is used
  directly now, mirroring the existing `python-dotenv` "declare a transitive
  dep we use directly" precedent; not a `core/` edit).
- **Freeze-safe.** No existing module edited; the sim imports read-only from
  `capture.*` and `core.units.kn_to_ms`.
- `pytest -m ""` green, `ruff check` clean.

## 5. Out of scope (named, not silently dropped)

- Per-PGN transmit rates (real buses tick engine-rapid ~10 Hz, position ~1 Hz);
  v1 uses one shared `--rate`. A `--rate-map` is a trivial follow-up.
- Address-claim (ISO 60928 / PGN 60928) and product-info PGNs — a real gateway
  tolerates their absence for RAW logging; not needed to exercise the four
  mapped PGNs.
- Real-vessel PGN variability (ticket 1.3) — this sim emits canonical,
  library-clean encodings, exactly as `capture/pgn.py`'s own coverage note
  scopes.
