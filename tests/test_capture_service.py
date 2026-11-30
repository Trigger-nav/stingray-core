"""capture/service.py's PGN-to-TelemetrySample mapping (ticket B1/B5).

Regression coverage for a real bug found empirically while writing these
tests (not theorised in advance): the `nmea2000` library reports PGN
129026's `cog` field in **radians** and `sog` in **m/s** -- the first
mapping written here passed them straight through as `cog_deg`/`sog_kn`
unconverted. Caught by cross-checking `unit_of_measurement` on a real
decoded field, not assumed from the field names alone.
"""

from __future__ import annotations

import math

import pytest

from capture.pgn import DecodedField, DecodedPgn
from capture.service import (
    _COG_SOG_PGN,
    _ENGINE_DYNAMIC_PGN,
    _ENGINE_RAPID_PGN,
    _POSITION_PGN,
    sample_from_decoded_pgn,
)


def test_position_pgn_maps_lat_lon_directly():
    decoded = DecodedPgn(
        pgn=_POSITION_PGN,
        name="positionRapidUpdate",
        fields=(
            DecodedField("latitude", 42.5, "deg"),
            DecodedField("longitude", 8.1, "deg"),
        ),
    )
    sample = sample_from_decoded_pgn(decoded, timestamp=100.0, sensor_tier="nmea_manual_fuel")
    assert sample.lat_deg == 42.5
    assert sample.lon_deg == 8.1


def test_cog_sog_pgn_converts_radians_to_degrees_and_ms_to_knots():
    decoded = DecodedPgn(
        pgn=_COG_SOG_PGN,
        name="cogSogRapidUpdate",
        fields=(
            DecodedField("cog", math.pi, "rad"),  # 180 degrees
            DecodedField("sog", 1.0, "m/s"),  # ~1.94384 kn
        ),
    )
    sample = sample_from_decoded_pgn(decoded, timestamp=100.0, sensor_tier="nmea_manual_fuel")
    assert sample.cog_deg == pytest.approx(180.0)
    assert sample.sog_kn == pytest.approx(1.94384, abs=1e-4)


def test_cog_sog_pgn_handles_missing_fields_gracefully():
    decoded = DecodedPgn(pgn=_COG_SOG_PGN, name="cogSogRapidUpdate", fields=())
    sample = sample_from_decoded_pgn(decoded, timestamp=100.0, sensor_tier="nmea_manual_fuel")
    assert sample.cog_deg is None
    assert sample.sog_kn is None


def test_engine_rapid_pgn_maps_rpm_directly():
    decoded = DecodedPgn(
        pgn=_ENGINE_RAPID_PGN,
        name="engineParametersRapidUpdate",
        fields=(DecodedField("speed", 1800.0, "rpm"),),
    )
    sample = sample_from_decoded_pgn(decoded, timestamp=100.0, sensor_tier="nmea_manual_fuel")
    assert sample.engine_rpm == 1800.0


def test_engine_dynamic_pgn_maps_fuel_rate_directly():
    # fuelRate's own unit is already L/h (checked against a real decoded
    # field during implementation) -- no conversion needed here, unlike
    # cog/sog above.
    decoded = DecodedPgn(
        pgn=_ENGINE_DYNAMIC_PGN,
        name="engineParametersDynamic",
        fields=(DecodedField("fuelRate", 12.5, "L/h"),),
    )
    sample = sample_from_decoded_pgn(decoded, timestamp=100.0, sensor_tier="nmea_manual_fuel")
    assert sample.engine_fuel_rate_l_per_h == 12.5


def test_unmapped_pgn_returns_none():
    decoded = DecodedPgn(pgn=999999, name="unknown", fields=())
    assert sample_from_decoded_pgn(decoded, timestamp=100.0, sensor_tier="nmea_manual_fuel") is None


# -- Ticket E1: engine instance threaded through decode -> sample --------------


@pytest.mark.parametrize("instance", [0, 1, 2, 3])
def test_engine_pgns_carry_their_real_instance_end_to_end(instance):
    """Through the real nmea2000 encoder/decoder, not a hand-built
    DecodedPgn: the library decodes `instance` to a label for 0/1 and to
    None for 2+, so this proves the raw value is what's read."""
    from capture.n2k_sim import build_engine_dynamic, build_engine_rapid, message_to_raw_frames
    from capture.pgn import decode_frame

    for message, pgn in ((build_engine_rapid(1500.0, instance), _ENGINE_RAPID_PGN),
                         (build_engine_dynamic(80.0, instance), _ENGINE_DYNAMIC_PGN)):
        samples = [
            sample_from_decoded_pgn(d, f.timestamp, "nmea_engine_fuel_rate")
            for f in message_to_raw_frames(message, 1.0)
            if (d := decode_frame(f)) is not None
        ]
        (sample,) = [s for s in samples if s is not None]
        assert sample.source_pgn == pgn
        assert sample.engine_instance == instance


def test_missing_instance_falls_back_to_zero_and_warns_once(caplog, monkeypatch):
    import capture.service as service

    monkeypatch.setattr(service, "_warned_missing_instance", False)
    decoded = DecodedPgn(
        pgn=_ENGINE_DYNAMIC_PGN,
        name="engineParametersDynamic",
        fields=(DecodedField("fuelRate", 50.0, "L/h"),),  # no instance field at all
    )
    with caplog.at_level("WARNING", logger="capture.service"):
        first = sample_from_decoded_pgn(decoded, 1.0, "nmea_engine_fuel_rate")
        second = sample_from_decoded_pgn(decoded, 2.0, "nmea_engine_fuel_rate")
    assert first.engine_instance == second.engine_instance == 0
    assert first.engine_fuel_rate_l_per_h == 50.0  # kept, not dropped
    assert sum("engine instance" in r.message for r in caplog.records) == 1


def test_non_engine_pgns_are_always_instance_zero():
    decoded = DecodedPgn(
        pgn=_POSITION_PGN,
        name="positionRapidUpdate",
        fields=(DecodedField("latitude", 50.0, "deg", raw_value=1),),
    )
    assert sample_from_decoded_pgn(decoded, 1.0, "full_integration").engine_instance == 0


def test_every_mapped_pgn_carries_the_frames_source_address():
    """Ticket E1b: decode_frame copies the frame's CAN source address onto
    the DecodedPgn, and every mapped sample carries it."""
    from capture.gateway import RawFrame
    from capture.n2k_sim import build_cog_sog, build_position, message_to_raw_frames
    from capture.pgn import decode_frame

    for message in (build_position(50.1, -4.1), build_cog_sog(90.0, 10.0)):
        (frame,) = message_to_raw_frames(message, 1.0)
        readdressed = RawFrame(pgn=frame.pgn, priority=frame.priority, source_address=0x42,
                               destination_address=frame.destination_address,
                               data=frame.data, timestamp=frame.timestamp)
        decoded = decode_frame(readdressed)
        assert decoded.source_address == 0x42
        assert sample_from_decoded_pgn(decoded, 1.0, "full_integration").source_address == 0x42


def test_hand_built_decoded_pgn_defaults_to_the_null_address():
    decoded = DecodedPgn(pgn=_POSITION_PGN, name="positionRapidUpdate",
                         fields=(DecodedField("latitude", 50.0, "deg"),))
    assert sample_from_decoded_pgn(decoded, 1.0, "full_integration").source_address == 255
