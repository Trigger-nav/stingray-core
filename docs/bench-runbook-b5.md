# Bench runbook — NMEA 2000 hardware-in-the-loop capture verification (ticket B5)

Purpose: prove `capture.service` decodes and stores real NMEA 2000 traffic that
has crossed a real CAN bus through a real gateway — the pending real-hardware
step `capture/gateway.py`'s module docstring flags. The simulator
(`capture/n2k_sim.py`) transmits synthetic traffic for the four PGNs
`capture.service` maps; a YDEN-02 gateway serves it to `capture.service` over
Ethernet.

**Prerequisite gate:** `tests/test_n2k_sim.py` must be green first. It proves,
in software with no hardware, that what the simulator encodes is exactly what
the pipeline decodes (all four PGNs, including 127489 fast-packet). Once green,
the only thing the bench adds is the physical wire — so any failure here is a
transport/wiring problem, not a decode-logic one. Do not start bench work
against a red round-trip test.

## 1. Bill of materials

- **Kvaser** CAN interface (Leaf Light v2 / USBcan) + Kvaser drivers (canlib)
  installed on the transmit PC. python-can talks to it via `interface="kvaser"`.
- **Yacht Devices YDEN-02** NMEA 2000 Ethernet gateway (the capture-side device
  `capture.service --gateway yacht-devices` reads).
- **2 × 120 Ω terminating resistors** (one at each physical end of the backbone).
  A NMEA 2000 bus **will not communicate** with 0 or 1 terminators, or with the
  wrong resistance — this is the single most common bench-bring-up failure.
- **12 V bus power** injected via a NMEA 2000 power T (the network's NET-S/NET-C
  power pair). The YDEN-02 is bus-powered; the Kvaser is USB-powered from its PC.
- NMEA 2000 / DeviceNet micro-C tees and drop cables (Kvaser and YDEN-02 each on
  their own drop off the backbone).
- (Optional) **CanKing** (Kvaser's free bus tool) on the transmit PC for the
  single-frame smoke check below.

## 2. Wiring

```
        120Ω                                                   120Ω
         |                                                      |
   [term]+---T---------T------------------T---------------T---+[term]
             |         |                  |               |
         (12V power   Kvaser drop      YDEN-02 drop    (spare)
          T: NET-S/                    (bus-powered)
          NET-C)
```

1. Build the backbone: terminator → tee → tee → … → tee → terminator. **Exactly
   two terminators, at the two ends.**
2. Add a power tee near the middle; feed it 12 V (NET-S = +12 V, NET-C = ground).
   Do **not** let the Kvaser or the transmit PC back-power the bus.
3. Drop the Kvaser onto one tee, the YDEN-02 onto another.
4. Confirm bus voltage across CAN-H/CAN-L data pair is idle-recessive (~2.5 V)
   and NET-S/NET-C reads ~12 V before powering the gateways.
5. Note the YDEN-02's IP (DHCP or its documented default); RAW data server port
   is 1457 (the `capture.service` default).

## 3. Single-frame smoke check with CanKing (before the sim)

Prove the bus carries frames end-to-end using the three **single-frame** PGNs
(129025 / 129026 / 127488) — deliberately not the fast-packet 127489, which
CanKing cannot hand-assemble as one frame. In CanKing, set the channel to
**250 kbit/s** and send **extended (29-bit)** frames with these arbitration IDs
(priority/source chosen to match the sim; data payloads are illustrative — the
smoke check only needs frames to appear, values come later from the sim):

| PGN | example 29-bit ID (hex) | meaning |
|-----|-------------------------|---------|
| 129025 Position | `19F80117` | prio 6, PGN 129025, src 0x17 |
| 129026 COG/SOG  | `09F80217` | prio 2, PGN 129026, src 0x17 |
| 127488 Eng rapid| `09F2002A` | prio 2, PGN 127488, src 0x2A |

To generate the exact IDs the sim uses (and confirm your CanKing entry), run on
the transmit PC:

```bash
python3 -c "from capture.gateway import recompose_can_id; \
print(f'{recompose_can_id(6,129025,0x17):08X}', \
      f'{recompose_can_id(2,129026,0x17):08X}', \
      f'{recompose_can_id(2,127488,0x2A):08X}')"
```

Success = the frames appear in CanKing's own receive window and/or in the
YDEN-02's web/RAW output. If nothing appears, stop and fix wiring/termination/
bitrate before running the sim — the sim will not fare better than a hand frame.

## 4. Run the simulator (transmit PC, Kvaser)

Install the `capture` extra so python-can + the sim are present:

```bash
pip install -e '.[capture]'
```

Stream all four PGNs (this is where 127489 fast-packet gets exercised — CanKing
cannot, the library encoder does):

```bash
python3 -m capture.n2k_sim --channel 0 --bitrate 250000 --rate 5
```

Useful flags: `--pgns 129025,127489` (subset), `--rate 1` (slower),
`--duration 120` (stop after 2 min), `--pgns all` (default). The sim logs a
progress line every ~10 s (SOG/RPM/fuel/position/frame count). A Kvaser driver
error here means canlib isn't installed or the channel index is wrong.

## 5. Run the capture service (capture PC)

```bash
python3 -m capture.service \
  --gateway yacht-devices \
  --host <yden-ip> \
  --port 1457 \
  --db-path data/telemetry/telemetry.sqlite3 \
  --sensor-tier full_integration
```

It logs `stingray capture service starting (gateway=yacht-devices)` and then
runs silently, appending a row per decoded, mapped PGN.

## 6. Verify rows landed (capture PC)

```bash
sqlite3 data/telemetry/telemetry.sqlite3 \
  "SELECT source_pgn, COUNT(*),
          ROUND(MIN(sog_kn),2), ROUND(MAX(sog_kn),2),
          ROUND(MIN(engine_rpm),0), ROUND(MAX(engine_rpm),0),
          ROUND(MIN(engine_fuel_rate_l_per_h),0), ROUND(MAX(engine_fuel_rate_l_per_h),0)
     FROM telemetry GROUP BY source_pgn;"
```

(Table `telemetry`, columns per `capture/store.py`'s schema; each PGN populates
only its own columns, others are NULL.) Acceptance:

- **All four `source_pgn` values present** — 129025, 129026, 127488, **127489**.
  127489's presence is the fast-packet-over-the-wire proof: it only lands if the
  YDEN-02 reassembled its multi-frame sequence and `capture.pgn` decoded it.
- Values track the synthetic passage: SOG in 2–16 kn, RPM ~600–2100, fuel
  ~20–380 L/h, latitude/longitude advancing smoothly along the course.
- Row counts scale with `--rate` × runtime.

If 129025/129026/127488 land but **127489 does not**, suspect fast-packet
handling at the gateway or a bus-load/timing issue — not the decode logic (the
round-trip test already cleared that). If nothing lands, check the YDEN-02 IP/
port and that the sim is actually transmitting (its frame counter increasing).

## 7. Teardown

Stop the sim (Ctrl-C — it logs the total frame count) and the service (Ctrl-C).
Power down the bus. Record the run (PGNs seen, row counts, any anomaly) against
the B5 ROADMAP row.
