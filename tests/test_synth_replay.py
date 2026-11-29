"""SYN1 acceptance 4 -- replay export round-trips through the B5-sim
encoder and the real capture decode path, unchanged."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from capture.store import connect, read_all
from synth.replay import decode_frames, frames_for_sample, replay_into_store, voyage_frames
from synth.sensors import SensorConfig, observe
from synth.truth import SemiPlaningTruthVessel
from synth.voyage import UK_WEATHER_NPZ, ctv_campaign_spec, generate_campaign, load_forecast_weather

TIER = "nmea_engine_fuel_rate"
DENSITY = 0.85


@pytest.fixture(scope="module")
def observed():
    spec = ctv_campaign_spec(SemiPlaningTruthVessel(), weeks=1, round_trips_per_day=1,
                             working_days_per_week=1)
    campaign = generate_campaign(spec, load_forecast_weather([UK_WEATHER_NPZ],
                                                             spec.start_epoch_s))
    return observe(campaign.samples, SensorConfig.engine_fuel_rate(), np.random.default_rng(0))


def test_every_channel_round_trips_within_pgn_resolution(observed):
    for s in observed[::7][:40]:
        decoded = list(decode_frames(iter(frames_for_sample(s, fuel_density_kg_per_l=DENSITY)),
                                     TIER))
        by_pgn: dict[int, list] = {}
        for d in decoded:
            by_pgn.setdefault(d.source_pgn, []).append(d)
        assert all(d.timestamp == s.t_epoch_s for d in decoded)
        assert by_pgn[129025][0].lat_deg == pytest.approx(s.lat_deg, abs=1e-6)
        assert by_pgn[129025][0].lon_deg == pytest.approx(s.lon_deg, abs=1e-6)
        assert by_pgn[129026][0].sog_kn == pytest.approx(s.sog_kn, abs=0.05)
        assert by_pgn[129026][0].cog_deg == pytest.approx(s.cog_deg, abs=0.05)
        # One 127488/127489 per running engine; fuel split evenly, in L/h.
        assert len(by_pgn[127488]) == len(by_pgn[127489]) == s.active_engines
        assert by_pgn[127488][0].engine_rpm == pytest.approx(s.engine_rpm, abs=0.25)
        total_lph = sum(d.engine_fuel_rate_l_per_h for d in by_pgn[127489])
        assert total_lph * DENSITY == pytest.approx(s.fuel_kg_per_h, abs=0.1 * s.active_engines)


def test_dropped_channel_is_silence_on_the_bus(observed):
    s = replace(observed[5], fuel_kg_per_h=None)
    pgns = {f.pgn for f in frames_for_sample(s)}
    assert 127489 not in pgns and 129025 in pgns


def test_fast_packet_fuel_pgn_spans_multiple_frames(observed):
    frames = list(voyage_frames(observed[:3]))
    assert sum(f.pgn == 127489 for f in frames) > sum(f.pgn == 127488 for f in frames)


def test_replay_into_capture_store(tmp_path, observed):
    conn = connect(str(tmp_path / "telemetry.sqlite3"))
    try:
        n = replay_into_store(observed[:20], conn, tier=TIER)
        stored = read_all(conn)
    finally:
        conn.close()
    assert n > 0
    assert {s.source_pgn for s in stored} == {129025, 129026, 127488, 127489}
    assert all(s.sensor_tier == TIER for s in stored)


def test_capture_store_collapses_multi_engine_rows_known_gap(tmp_path, observed):
    """SYN1 finding, pinned so a fix flips this test deliberately:
    `capture.store`'s primary key is (timestamp, source_pgn) and the
    engine instance isn't recorded, so a twin-engine vessel's two
    127489 fuel rates at one instant overwrite each other -- the store
    keeps one engine's fuel, not the vessel's."""
    twin = next(s for s in observed if s.active_engines == 2 and s.fuel_kg_per_h)
    conn = connect(str(tmp_path / "t.sqlite3"))
    try:
        assert replay_into_store([twin], conn, tier=TIER) == 6  # 2 + 2 engines x 2 PGNs
        fuel_rows = [s for s in read_all(conn) if s.source_pgn == 127489]
    finally:
        conn.close()
    assert len(fuel_rows) == 1
    assert fuel_rows[0].engine_fuel_rate_l_per_h * DENSITY == pytest.approx(
        twin.fuel_kg_per_h / 2, abs=0.1
    )
