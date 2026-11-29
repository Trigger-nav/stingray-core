"""Replay export (ticket SYN1 Part 3): a synthetic voyage as an NMEA 2000
frame stream, through the B5-sim encoder path (`capture/n2k_sim.py`'s
builders -> `message_to_raw_frames`), so the capture stack (gateway frame
-> `capture.pgn.decode_frame` -> `capture.service.sample_from_decoded_pgn`
-> `capture.store`) can be rehearsed with zero hardware on realistic,
truth-backed data instead of `SyntheticPassage`'s illustrative throttle
cycle.

Per observed sample: PGN 129025 position, 129026 COG/SOG, and per active
engine (instance 0..n-1) 127488 RPM and 127489 fuel rate -- the sample's
total fuel split evenly across running engines and converted to the L/h
an ECU reports. The frames carry exactly what an NMEA + engine-fuel-rate
installation would put on the bus; STW and sea state have no PGN in the
capture set and are not emitted.

Named gap, not built here: nothing in `fit/` reads `capture.store` yet
(B7's adapters are file-based), so "store -> import" stops at the store.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

from capture.gateway import RawFrame
from capture.n2k_sim import (
    build_cog_sog,
    build_engine_dynamic,
    build_engine_rapid,
    build_position,
    message_to_raw_frames,
)
from capture.pgn import decode_frame
from capture.service import sample_from_decoded_pgn
from capture.store import append
from capture.telemetry import TelemetrySample
from synth.records import ObservedSample, SensorTier


def frames_for_sample(
    sample: ObservedSample, *, fuel_density_kg_per_l: float = 0.85
) -> list[RawFrame]:
    """Every frame one observed instant produces. A channel that didn't
    report (`None`) emits no PGN -- a dropout on the bus is silence."""
    ts = sample.t_epoch_s
    frames: list[RawFrame] = []
    if sample.lat_deg is not None and sample.lon_deg is not None:
        frames += message_to_raw_frames(build_position(sample.lat_deg, sample.lon_deg), ts)
    if sample.cog_deg is not None and sample.sog_kn is not None:
        frames += message_to_raw_frames(build_cog_sog(sample.cog_deg, sample.sog_kn), ts)
    engines = sample.active_engines or 0
    for instance in range(engines):
        if sample.engine_rpm is not None:
            frames += message_to_raw_frames(build_engine_rapid(sample.engine_rpm, instance), ts)
        if sample.fuel_kg_per_h is not None:
            lph = sample.fuel_kg_per_h / engines / fuel_density_kg_per_l
            frames += message_to_raw_frames(build_engine_dynamic(lph, instance), ts)
    return frames


def voyage_frames(
    samples: list[ObservedSample], *, fuel_density_kg_per_l: float = 0.85
) -> Iterator[RawFrame]:
    for s in samples:
        yield from frames_for_sample(s, fuel_density_kg_per_l=fuel_density_kg_per_l)


def decode_frames(frames: Iterator[RawFrame], tier: SensorTier) -> Iterator[TelemetrySample]:
    """The capture service's own per-frame path (decode -> map), minus
    the transport and the store write. Fast-packet PGNs yield a sample
    only on their completing frame, as on a real bus."""
    for frame in frames:
        decoded = decode_frame(frame)
        if decoded is None:
            continue
        sample = sample_from_decoded_pgn(decoded, frame.timestamp, tier)
        if sample is not None:
            yield sample


def replay_into_store(
    samples: list[ObservedSample],
    conn: sqlite3.Connection,
    *,
    tier: SensorTier = "nmea_engine_fuel_rate",
    fuel_density_kg_per_l: float = 0.85,
) -> int:
    """Wire-to-store rehearsal: encode, decode and `capture.store.append`
    every resulting sample. Returns samples stored."""
    n = 0
    for t in decode_frames(voyage_frames(samples, fuel_density_kg_per_l=fuel_density_kg_per_l),
                           tier):
        append(conn, t)
        n += 1
    return n
