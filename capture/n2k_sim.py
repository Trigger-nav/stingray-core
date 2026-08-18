"""NMEA 2000 bench simulator (ticket B5 hardware-in-the-loop capture
verification). Transmits synthetic NMEA 2000 traffic for the four PGNs
`capture/service.py` actually decodes onto a real CAN bus via a Kvaser
interface, so a real gateway (YDEN-02) + `capture.service` can be
exercised end-to-end without a real vessel -- closing the pending
real-hardware verification step `capture/gateway.py`'s module docstring
flags.

Only the *transmit* half lives here. The proof that what this simulator
emits is exactly what `capture/pgn.py` decodes is a pure-software
round-trip test (`tests/test_n2k_sim.py`) that needs no hardware -- so
the physical bench adds only the wire, not a second untested codebase.
See `docs/plans/ticket-B5-sim.md` for the encoder-API investigation and
`docs/bench-runbook-b5.md` for the wiring/procedure.

Design notes
------------
* Messages are built by decoding an all-zero template frame for the PGN
  (which yields a fully-populated `NMEA2000Message` -- every field
  present, as the encode functions require) and overriding only the
  fields we care about. See the plan doc for why this beats
  hand-populating ~14 fields per PGN.
* `NMEA2000Encoder(N2KFormat.PYTHON_CAN)` emits `can.message.Message`
  objects directly -- fast-packet PGNs (127489) are split into their
  multi-frame sequence automatically by the library, which is the whole
  reason to encode with it rather than hand-craft CAN frames.
* Human units in, PGN raw units out: this module takes cog in degrees,
  sog in knots, rpm, fuel rate in L/h, lat/lon in degrees, and converts
  to the PGN's native units (radians, m/s, ...) at the field boundary --
  the inverse of `capture/service.py`'s decode-side conversion, so a
  round-trip returns the injected human-unit values.

The Kvaser bus is constructed *only* inside `main()`'s transmit path,
never at import or in any builder/encoder, so this module imports and its
builders run with no Kvaser canlib driver present (as CI and the
round-trip test require).
"""

from __future__ import annotations

import argparse
import logging
import math
import time
from collections.abc import Iterator
from dataclasses import dataclass

from nmea2000 import NMEA2000Decoder, NMEA2000Encoder, NMEA2000Message
from nmea2000.input_formats import N2KFormat

from capture.gateway import RawFrame, decompose_can_id, recompose_can_id
from core.units import kn_to_ms

logger = logging.getLogger(__name__)

# The four PGNs capture/service.py maps (see its module docstring).
POSITION_PGN = 129025
COG_SOG_PGN = 129026
ENGINE_RAPID_PGN = 127488
ENGINE_DYNAMIC_PGN = 127489
ALL_PGNS: tuple[int, ...] = (POSITION_PGN, COG_SOG_PGN, ENGINE_RAPID_PGN, ENGINE_DYNAMIC_PGN)

# Distinct source addresses, as a real bus has (a GPS and an engine ECU
# are separate nodes). Arbitrary but stable J1939 device addresses.
GPS_SOURCE = 0x17
ENGINE_SOURCE = 0x2A

# Standard NMEA 2000 priorities for these PGNs (lower = higher priority).
_POSITION_PRIORITY = 6
_COG_SOG_PRIORITY = 2
_ENGINE_PRIORITY = 2

_BROADCAST_DEST = 255

# One template decoder (builds field-populated messages) and one encoder
# (PYTHON_CAN -> can.message.Message). Both are pure/stateless w.r.t.
# hardware; the encoder does carry a fast-packet sequence counter, which
# is exactly the wire behaviour we want across successive fast-packet
# sends.
_template_decoder = NMEA2000Decoder()
_encoder = NMEA2000Encoder(N2KFormat.PYTHON_CAN)


def _template_message(pgn: int, source: int, priority: int) -> NMEA2000Message:
    """Return a fully-field-populated `NMEA2000Message` for `pgn` by
    decoding an all-zero 8-byte frame -- every field present with a
    harmless zero raw value, ready to have the fields we care about
    overridden. Raises if the library doesn't know the PGN."""
    # Reuse the project's own CAN-id composition (handles the data-page
    # bit and PDU1/PDU2 group-extension correctly) rather than re-deriving
    # it here.
    can_id = recompose_can_id(priority, pgn, source)
    line = f"sim {can_id:08X} [8] " + " ".join("00" for _ in range(8))
    message = _template_decoder.decode(line)
    if message is None:  # pragma: no cover - all four target PGNs are known
        raise ValueError(f"nmea2000 library did not recognise PGN {pgn}")
    message.PGN = pgn
    message.source = source
    message.priority = priority
    message.destination = _BROADCAST_DEST
    return message


def _set(message: NMEA2000Message, field_id: str, value: float) -> None:
    field = message.get_field_by_id(field_id)
    field.value = value
    field.raw_value = None  # force re-encode from `value` at the field's resolution


def build_position(lat_deg: float, lon_deg: float) -> NMEA2000Message:
    """PGN 129025 -- Position, Rapid Update (lat/lon in degrees)."""
    message = _template_message(POSITION_PGN, GPS_SOURCE, _POSITION_PRIORITY)
    _set(message, "latitude", lat_deg)
    _set(message, "longitude", lon_deg)
    return message


def build_cog_sog(cog_deg: float, sog_kn: float) -> NMEA2000Message:
    """PGN 129026 -- COG & SOG, Rapid Update. Takes human units (degrees,
    knots); the PGN carries cog in radians and sog in m/s."""
    message = _template_message(COG_SOG_PGN, GPS_SOURCE, _COG_SOG_PRIORITY)
    _set(message, "cog", math.radians(cog_deg % 360.0))
    _set(message, "sog", kn_to_ms(sog_kn))
    return message


def build_engine_rapid(rpm: float, instance: int = 0) -> NMEA2000Message:
    """PGN 127488 -- Engine Parameters, Rapid Update. `speed` is engine
    RPM (the decoder reports it as-is; capture/service maps it to
    engine_rpm)."""
    message = _template_message(ENGINE_RAPID_PGN, ENGINE_SOURCE, _ENGINE_PRIORITY)
    message.get_field_by_id("instance").raw_value = instance
    _set(message, "speed", rpm)
    return message


def build_engine_dynamic(fuel_rate_lph: float, instance: int = 0) -> NMEA2000Message:
    """PGN 127489 -- Engine Parameters, Dynamic (FAST-PACKET). Carries
    fuel rate in L/h."""
    message = _template_message(ENGINE_DYNAMIC_PGN, ENGINE_SOURCE, _ENGINE_PRIORITY)
    message.get_field_by_id("instance").raw_value = instance
    _set(message, "fuelRate", fuel_rate_lph)
    return message


def encode_frames(message: NMEA2000Message) -> list:
    """Encode one `NMEA2000Message` to a list of python-can `Message`
    objects (one for a single-frame PGN, several for a fast-packet PGN
    such as 127489). Return type is `list[can.message.Message]`; annotated
    loosely to avoid importing `can` at module scope for typing only."""
    return _encoder.encode(message)


def message_to_raw_frames(
    message: NMEA2000Message, timestamp: float | None = None
) -> list[RawFrame]:
    """Encode `message` and re-decompose each CAN frame into a
    `capture.gateway.RawFrame` -- the exact shape a real
    `YachtDevicesEthernetGateway` yields from a received CAN ID. Used by
    the software round-trip test; the bench transmit path uses
    `encode_frames` + `bus.send` instead."""
    ts = time.time() if timestamp is None else timestamp
    frames: list[RawFrame] = []
    for can_message in encode_frames(message):
        priority, pgn, source, dest = decompose_can_id(can_message.arbitration_id)
        frames.append(
            RawFrame(
                pgn=pgn,
                priority=priority,
                source_address=source,
                destination_address=dest,
                data=bytes(can_message.data),
                timestamp=ts,
            )
        )
    return frames


@dataclass(frozen=True)
class PassageState:
    """One instant of synthetic vessel state, in human units."""

    lat_deg: float
    lon_deg: float
    cog_deg: float
    sog_kn: float
    rpm: float
    fuel_rate_lph: float


class SyntheticPassage:
    """Deterministic generator of plausible, smoothly time-varying vessel
    state: a departure accelerating to a cruise, a mid-passage manoeuvre,
    then a slow-down -- with position advancing along a wandering course
    and SOG/RPM/fuel co-varying with a smooth throttle profile. Bounds are
    realistic for a ~45 m motor yacht (the shipped hull): SOG 0-16 kn, RPM
    ~600-2100, fuel ~20-380 L/h. Deterministic (no RNG) so the round-trip
    test and any replay are reproducible."""

    def __init__(
        self,
        start_lat_deg: float = 43.55,
        start_lon_deg: float = 7.02,
        base_cog_deg: float = 110.0,
    ) -> None:
        self._lat = start_lat_deg
        self._lon = start_lon_deg
        self._base_cog = base_cog_deg

    def _throttle(self, t_s: float) -> float:
        """A smooth 0..1 throttle profile over a ~600 s cycle: ramp up,
        cruise, a dip (manoeuvre), cruise, ramp down; repeats."""
        phase = (t_s % 600.0) / 600.0
        # Two overlaid cosine humps -> a gentle, always-positive profile.
        base = 0.5 - 0.5 * math.cos(2 * math.pi * phase)
        dip = 0.15 * math.cos(2 * math.pi * 2 * phase)
        return max(0.0, min(1.0, base - dip + 0.15))

    def state_at(self, t_s: float) -> PassageState:
        throttle = self._throttle(t_s)
        sog_kn = 2.0 + throttle * 14.0  # 2 .. 16 kn
        rpm = 600.0 + throttle * 1500.0  # 600 .. 2100 rpm
        # Fuel rate grows super-linearly with throttle (roughly cubic, as
        # power does with speed) -- illustrative, not the twin's model.
        fuel_rate_lph = 20.0 + 360.0 * (throttle**2.6)
        cog_deg = (self._base_cog + 6.0 * math.sin(2 * math.pi * (t_s % 300.0) / 300.0)) % 360.0
        return PassageState(
            lat_deg=self._lat,
            lon_deg=self._lon,
            cog_deg=cog_deg,
            sog_kn=sog_kn,
            rpm=rpm,
            fuel_rate_lph=fuel_rate_lph,
        )

    def advance(self, state: PassageState, dt_s: float) -> None:
        """Move the running position forward one step along `state`'s
        course at its speed (simple flat-earth dead reckoning -- plenty
        for a bench feed)."""
        distance_nm = state.sog_kn * (dt_s / 3600.0)
        dlat = distance_nm / 60.0 * math.cos(math.radians(state.cog_deg))
        cos_lat = max(0.01, math.cos(math.radians(self._lat)))
        dlon = distance_nm / 60.0 * math.sin(math.radians(state.cog_deg)) / cos_lat
        self._lat += dlat
        self._lon += dlon


def build_frames_for_state(state: PassageState, pgns: tuple[int, ...]) -> list[NMEA2000Message]:
    """Build the enabled PGN messages for one instant of `state`."""
    messages: list[NMEA2000Message] = []
    if POSITION_PGN in pgns:
        messages.append(build_position(state.lat_deg, state.lon_deg))
    if COG_SOG_PGN in pgns:
        messages.append(build_cog_sog(state.cog_deg, state.sog_kn))
    if ENGINE_RAPID_PGN in pgns:
        messages.append(build_engine_rapid(state.rpm))
    if ENGINE_DYNAMIC_PGN in pgns:
        messages.append(build_engine_dynamic(state.fuel_rate_lph))
    return messages


def _ticks(rate_hz: float, duration_s: float) -> Iterator[float]:
    """Yield elapsed-second timestamps at `rate_hz`, pacing in real time.
    `duration_s <= 0` runs forever."""
    dt = 1.0 / rate_hz
    start = time.monotonic()
    tick = 0
    while True:
        t = tick * dt
        if duration_s > 0 and t > duration_s:
            return
        yield t
        tick += 1
        # Sleep until the next tick's wall-clock deadline.
        target = start + tick * dt
        sleep_for = target - time.monotonic()
        if sleep_for > 0:
            time.sleep(sleep_for)


def transmit(
    bus,
    passage: SyntheticPassage,
    rate_hz: float,
    pgns: tuple[int, ...],
    duration_s: float,
) -> None:
    """Stream `passage` onto `bus` at `rate_hz` until `duration_s`
    elapses (or forever if <= 0). `bus` is any object with a python-can
    `.send(msg)` method -- the caller owns its lifecycle."""
    dt = 1.0 / rate_hz
    sent_frames = 0
    for t in _ticks(rate_hz, duration_s):
        state = passage.state_at(t)
        for message in build_frames_for_state(state, pgns):
            for can_message in encode_frames(message):
                bus.send(can_message)
                sent_frames += 1
        passage.advance(state, dt)
        if int(t) != int(t - dt) and int(t) % 10 == 0:
            logger.info(
                "t=%.0fs sog=%.1fkn rpm=%.0f fuel=%.0fL/h pos=%.4f,%.4f frames=%d",
                t,
                state.sog_kn,
                state.rpm,
                state.fuel_rate_lph,
                state.lat_deg,
                state.lon_deg,
                sent_frames,
            )
    logger.info("transmit complete: %d CAN frames sent", sent_frames)


def _parse_pgns(spec: str) -> tuple[int, ...]:
    if spec.strip().lower() == "all":
        return ALL_PGNS
    pgns = tuple(int(p) for p in spec.split(",") if p.strip())
    unknown = [p for p in pgns if p not in ALL_PGNS]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unsupported PGN(s) {unknown}; choose from {list(ALL_PGNS)} or 'all'"
        )
    return pgns


def main() -> None:
    parser = argparse.ArgumentParser(description="NMEA 2000 bench simulator (Kvaser transmit)")
    parser.add_argument("--channel", type=int, default=0, help="Kvaser channel index")
    parser.add_argument(
        "--bitrate", type=int, default=250000, help="CAN bitrate (NMEA 2000 = 250000)"
    )
    parser.add_argument("--rate", type=float, default=5.0, help="transmit rate per PGN, Hz")
    parser.add_argument(
        "--pgns",
        type=_parse_pgns,
        default=ALL_PGNS,
        help="comma-separated PGNs to send, or 'all' (default). "
        f"Supported: {list(ALL_PGNS)}",
    )
    parser.add_argument("--duration", type=float, default=0.0, help="seconds to run (0 = forever)")
    parser.add_argument("--start-lat", type=float, default=43.55)
    parser.add_argument("--start-lon", type=float, default=7.02)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    # python-can and the Kvaser backend are only needed here, on the real
    # transmit path -- never at import (so the builders / round-trip test
    # run with no Kvaser canlib driver present).
    import can

    passage = SyntheticPassage(start_lat_deg=args.start_lat, start_lon_deg=args.start_lon)
    logger.info(
        "opening Kvaser channel %d @ %d bps, sending PGNs %s at %.1f Hz",
        args.channel, args.bitrate, list(args.pgns), args.rate,
    )
    with can.Bus(interface="kvaser", channel=args.channel, bitrate=args.bitrate, fd=False) as bus:
        try:
            transmit(bus, passage, args.rate, tuple(args.pgns), args.duration)
        except KeyboardInterrupt:
            logger.info("interrupted; stopping transmit")


if __name__ == "__main__":
    main()
