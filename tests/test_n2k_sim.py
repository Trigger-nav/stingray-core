"""Software round-trip test for the NMEA 2000 bench simulator (ticket
B5-sim). Proves the simulator's encoded frames decode back through the
real capture pipeline to the injected values -- for all four mapped PGNs
including the fast-packet one (127489) -- with NO hardware. This is the
ticket's acceptance bar: once green, the physical bench adds only the
wire, not new untested code.

The path exercised is byte-for-byte the production one minus the
transport: sim message -> encode (python-can Messages) -> decompose CAN
id into a `RawFrame` (exactly what a real YachtDevicesEthernetGateway
yields) -> `capture.pgn.decode_frame` -> `sample_from_decoded_pgn`.

No `can.Bus` is ever constructed, so this runs with no Kvaser canlib
driver present (confirmed: the sim's builders/encoders never touch the
bus, only `main()` does).
"""

from __future__ import annotations

import pytest

from capture.n2k_sim import (
    ALL_PGNS,
    COG_SOG_PGN,
    ENGINE_DYNAMIC_PGN,
    ENGINE_RAPID_PGN,
    POSITION_PGN,
    SyntheticPassage,
    build_cog_sog,
    build_engine_dynamic,
    build_engine_rapid,
    build_frames_for_state,
    build_position,
    message_to_raw_frames,
)
from capture.pgn import decode_frame
from capture.service import sample_from_decoded_pgn

_TIER = "full_integration"


def _decode_sample(message):
    """Run a built message through the full sim->pipeline path, returning
    the final TelemetrySample (the last non-None sample across all frames
    -- fast-packet PGNs only yield a sample on their final frame)."""
    sample = None
    frames = message_to_raw_frames(message, timestamp=1000.0)
    for frame in frames:
        decoded = decode_frame(frame)
        if decoded is None:
            continue
        result = sample_from_decoded_pgn(decoded, frame.timestamp, _TIER)
        if result is not None:
            sample = result
    return sample, frames


def test_position_129025_round_trip():
    sample, frames = _decode_sample(build_position(43.5, 7.02))
    assert len(frames) == 1  # single-frame PGN
    assert sample is not None
    assert sample.source_pgn == POSITION_PGN
    assert sample.lat_deg == pytest.approx(43.5, abs=1e-4)
    assert sample.lon_deg == pytest.approx(7.02, abs=1e-4)


def test_cog_sog_129026_round_trip():
    sample, frames = _decode_sample(build_cog_sog(217.0, 6.2))
    assert len(frames) == 1
    assert sample is not None
    assert sample.source_pgn == COG_SOG_PGN
    # cog quantises to the PGN's 1e-4 rad resolution (~0.006 deg); sog to
    # its 0.01 m/s resolution (~0.02 kn) -- assert within those bounds.
    assert sample.cog_deg == pytest.approx(217.0, abs=0.05)
    assert sample.sog_kn == pytest.approx(6.2, abs=0.05)


def test_engine_rapid_127488_round_trip():
    sample, frames = _decode_sample(build_engine_rapid(1850.0))
    assert len(frames) == 1
    assert sample is not None
    assert sample.source_pgn == ENGINE_RAPID_PGN
    assert sample.engine_rpm == pytest.approx(1850.0, abs=0.25)  # 0.25 rpm resolution


def test_engine_dynamic_127489_is_fast_packet_and_round_trips():
    """The reason to use the library encoder over hand-crafted CanKing
    frames: 127489 is fast-packet and must emit a multi-frame sequence
    that the decoder reassembles."""
    message = build_engine_dynamic(123.4)
    sample, frames = _decode_sample(message)
    # Fast-packet: strictly more than one CAN frame on the wire.
    assert len(frames) > 1, "127489 must be transmitted as a multi-frame fast-packet sequence"
    assert sample is not None
    assert sample.source_pgn == ENGINE_DYNAMIC_PGN
    assert sample.engine_fuel_rate_l_per_h == pytest.approx(123.4, abs=0.2)  # 0.1 L/h resolution


def test_all_four_pgns_from_one_passage_state():
    """One synthetic-passage instant produces all four PGNs, and every
    one decodes to the field it carries."""
    passage = SyntheticPassage()
    state = passage.state_at(120.0)  # mid-ramp, non-trivial values
    messages = build_frames_for_state(state, ALL_PGNS)
    by_pgn = {m.PGN: m for m in messages}
    assert set(by_pgn) == set(ALL_PGNS)

    pos, _ = _decode_sample(by_pgn[POSITION_PGN])
    cog, _ = _decode_sample(by_pgn[COG_SOG_PGN])
    rpm, _ = _decode_sample(by_pgn[ENGINE_RAPID_PGN])
    fuel, _ = _decode_sample(by_pgn[ENGINE_DYNAMIC_PGN])

    assert pos.lat_deg == pytest.approx(state.lat_deg, abs=1e-4)
    assert pos.lon_deg == pytest.approx(state.lon_deg, abs=1e-4)
    assert cog.cog_deg == pytest.approx(state.cog_deg, abs=0.05)
    assert cog.sog_kn == pytest.approx(state.sog_kn, abs=0.05)
    assert rpm.engine_rpm == pytest.approx(state.rpm, abs=0.25)
    assert fuel.engine_fuel_rate_l_per_h == pytest.approx(state.fuel_rate_lph, abs=0.2)


def test_synthetic_passage_stays_within_plausible_bounds():
    passage = SyntheticPassage()
    for tick in range(0, 1200, 7):  # ~two full throttle cycles
        state = passage.state_at(float(tick))
        assert 0.0 <= state.sog_kn <= 16.0
        assert 600.0 <= state.rpm <= 2100.0
        assert 20.0 <= state.fuel_rate_lph <= 380.0
        assert 0.0 <= state.cog_deg < 360.0


def test_position_advances_along_course():
    passage = SyntheticPassage(start_lat_deg=43.55, start_lon_deg=7.02)
    first = passage.state_at(0.0)
    passage.advance(first, dt_s=60.0)
    moved = passage.state_at(0.0)
    # After advancing at a positive speed the running position must change.
    assert (moved.lat_deg, moved.lon_deg) != (43.55, 7.02)
