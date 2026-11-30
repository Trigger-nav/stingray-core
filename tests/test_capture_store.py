"""Local telemetry store tests (ticket B1/B5, plan review addition #1):
basic append/read round-trip, plus a genuine cross-*process* concurrent
read/write test -- exercising the real WAL/busy_timeout behaviour design
addition #1 asked for, not just cross-thread (a subprocess writer is the
same shape `capture/service.py` and the planner process's `GET /v1/
telemetry/status` handler actually have in production, design 8).
"""

from __future__ import annotations

import multiprocessing
import sqlite3
import time

from capture.store import append, connect, query_status, read_all
from capture.telemetry import MotionSample, TelemetrySample


def test_append_and_read_all_round_trip(tmp_path):
    db_path = str(tmp_path / "telemetry.sqlite3")
    conn = connect(db_path)
    sample = TelemetrySample(
        timestamp=1000.0,
        sensor_tier="full_integration",
        lat_deg=42.5,
        lon_deg=8.1,
        sog_kn=10.2,
        engine_rpm=1500.0,
        motion=MotionSample(heave_m=0.1, roll_deg=1.0, pitch_deg=-0.5, accel_vertical_ms2=9.81),
        source_pgn=129025,
    )
    append(conn, sample)
    got = read_all(conn)
    conn.close()
    assert got == [sample]


def test_append_multiple_pgns_at_the_same_timestamp(tmp_path):
    # PRIMARY KEY (timestamp, source_pgn) -- two different PGNs at the
    # same instant are two distinct rows, not a collision.
    db_path = str(tmp_path / "telemetry.sqlite3")
    conn = connect(db_path)
    append(conn, TelemetrySample(timestamp=1.0, sensor_tier="nmea_manual_fuel", source_pgn=129025))
    append(conn, TelemetrySample(timestamp=1.0, sensor_tier="nmea_manual_fuel", source_pgn=129026))
    got = read_all(conn)
    conn.close()
    assert len(got) == 2


def test_query_status_on_missing_file_returns_empty_status(tmp_path):
    status = query_status(str(tmp_path / "does_not_exist.sqlite3"))
    assert status.sample_count == 0
    assert status.last_sample_at is None
    assert status.gap_seconds is None


def test_query_status_reflects_the_most_recent_sample(tmp_path):
    db_path = str(tmp_path / "telemetry.sqlite3")
    conn = connect(db_path)
    append(conn, TelemetrySample(timestamp=100.0, sensor_tier="nmea_manual_fuel", source_pgn=1))
    append(conn, TelemetrySample(timestamp=200.0, sensor_tier="full_integration", source_pgn=2))
    conn.close()

    status = query_status(db_path)
    assert status.sample_count == 2
    assert status.last_sample_at == 200.0
    assert status.sensor_tier == "full_integration"
    assert status.gap_seconds > 0  # 200.0 is long in the past relative to time.time()


def _writer_process(db_path: str, n_rows: int) -> None:
    conn = connect(db_path)
    try:
        for i in range(n_rows):
            append(
                conn,
                TelemetrySample(
                    timestamp=float(i),
                    sensor_tier="nmea_manual_fuel",
                    source_pgn=127488,
                    engine_rpm=float(i),
                ),
            )
    finally:
        conn.close()


def test_concurrent_read_write_across_processes_no_locked_errors(tmp_path):
    db_path = str(tmp_path / "telemetry.sqlite3")
    n_rows = 300
    writer = multiprocessing.Process(target=_writer_process, args=(db_path, n_rows))
    writer.start()

    locked_errors = []
    deadline = time.time() + 20.0
    while (writer.is_alive() or not locked_errors) and time.time() < deadline:
        try:
            query_status(db_path)
        except sqlite3.OperationalError as exc:
            locked_errors.append(str(exc))
        if not writer.is_alive():
            break
        time.sleep(0.005)
    writer.join(timeout=10)

    assert not writer.is_alive(), "writer process did not finish in time"
    assert not locked_errors, f"WAL/busy_timeout did not prevent locked errors: {locked_errors}"

    final_status = query_status(db_path)
    assert final_status.sample_count == n_rows


# -- Ticket E1: per-engine rows, schema migration, vessel fuel aggregation --


def _fuel(ts: float, instance: int, lph: float | None) -> TelemetrySample:
    return TelemetrySample(
        timestamp=ts,
        sensor_tier="nmea_engine_fuel_rate",
        engine_fuel_rate_l_per_h=lph,
        source_pgn=127489,
        engine_instance=instance,
    )


def test_two_engines_at_one_instant_are_two_rows_and_sum_to_vessel_fuel(tmp_path):
    from capture.store import vessel_fuel_rate_rows

    conn = connect(str(tmp_path / "t.sqlite3"))
    append(conn, _fuel(10.0, 0, 120.0))
    append(conn, _fuel(10.0, 1, 130.0))
    rows = [s for s in read_all(conn) if s.source_pgn == 127489]
    vessel = vessel_fuel_rate_rows(conn, expected_instances=(0, 1))
    conn.close()
    assert sorted((s.engine_instance, s.engine_fuel_rate_l_per_h) for s in rows) == [
        (0, 120.0),
        (1, 130.0),
    ]
    assert len(vessel) == 1
    assert vessel[0].fuel_rate_l_per_h == 250.0
    assert vessel[0].per_engine_l_per_h == (120.0, 130.0)


def test_same_engine_same_instant_still_replaces(tmp_path):
    conn = connect(str(tmp_path / "t.sqlite3"))
    append(conn, _fuel(10.0, 1, 130.0))
    append(conn, _fuel(10.0, 1, 131.0))
    rows = read_all(conn)
    conn.close()
    assert [(r.engine_instance, r.engine_fuel_rate_l_per_h) for r in rows] == [(1, 131.0)]


def test_vessel_fuel_pairs_real_gateway_offsets_and_refuses_half_reported_instants(tmp_path):
    """A real gateway stamps each frame at receipt, so one cycle's two
    engine frames are milliseconds apart. Those pair. An instant where
    only one engine reported (or reported a null) is a gap, never a
    half-rate vessel."""
    from capture.store import vessel_fuel_rate_rows

    conn = connect(str(tmp_path / "t.sqlite3"))
    for ts, inst, lph in [
        (100.000, 0, 100.0), (100.012, 1, 110.0),  # complete, 12ms apart
        (100.500, 0, 101.0),                        # engine 1 silent -> gap
        (101.000, 1, 111.0), (101.004, 0, 102.0),  # complete, reverse order
        (101.500, 0, 103.0), (101.503, 1, None),    # null reading -> gap
        (102.000, 0, 104.0), (102.400, 1, 112.0),  # 400ms apart: two cycles -> gap
    ]:
        append(conn, _fuel(ts, inst, lph))
    vessel = vessel_fuel_rate_rows(conn, expected_instances=(0, 1))
    windowed = vessel_fuel_rate_rows(conn, expected_instances=(0, 1), t_start=101.0)
    conn.close()
    assert [(round(r.timestamp, 3), r.fuel_rate_l_per_h) for r in vessel] == [
        (100.012, 210.0),
        (101.004, 213.0),
    ]
    assert [r.fuel_rate_l_per_h for r in windowed] == [213.0]


def test_vessel_fuel_skips_instants_with_an_unexpected_engine(tmp_path):
    from capture.store import vessel_fuel_rate_rows

    conn = connect(str(tmp_path / "t.sqlite3"))
    for inst in (0, 1, 2):
        append(conn, _fuel(5.0, inst, 50.0))
    assert vessel_fuel_rate_rows(conn, expected_instances=(0, 1)) == []
    assert vessel_fuel_rate_rows(conn, expected_instances=(0, 1, 2))[0].fuel_rate_l_per_h == 150.0
    conn.close()


def _make_v0_store(db_path: str) -> None:
    """A pre-E1 file, built with the exact pre-E1 DDL and no user_version."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE telemetry (
            timestamp REAL NOT NULL, source_pgn INTEGER NOT NULL,
            sensor_tier TEXT NOT NULL, lat_deg REAL, lon_deg REAL, sog_kn REAL,
            cog_deg REAL, heading_deg REAL, stw_kn REAL,
            engine_fuel_rate_l_per_h REAL, engine_rpm REAL, motion_heave_m REAL,
            motion_roll_deg REAL, motion_pitch_deg REAL,
            motion_accel_vertical_ms2 REAL,
            PRIMARY KEY (timestamp, source_pgn)
        )
        """
    )
    conn.executemany(
        "INSERT INTO telemetry (timestamp, source_pgn, sensor_tier, lat_deg, "
        "engine_fuel_rate_l_per_h) VALUES (?, ?, ?, ?, ?)",
        [(1.0, 129025, "full_integration", 50.1, None),
         (1.0, 127489, "full_integration", None, 99.5)],
    )
    conn.commit()
    conn.close()


def test_v0_store_migrates_losslessly_and_idempotently(tmp_path):
    from capture.store import SCHEMA_VERSION

    db_path = str(tmp_path / "old.sqlite3")
    _make_v0_store(db_path)

    conn = connect(db_path)
    # v0 migrates all the way to the current schema (v2 since ticket E1b).
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 2
    rows = read_all(conn)
    assert [(r.source_pgn, r.engine_instance) for r in rows] == [(127489, 0), (129025, 0)]
    assert next(r for r in rows if r.source_pgn == 127489).engine_fuel_rate_l_per_h == 99.5
    # The rebuilt table really carries the new key: a second engine now coexists.
    append(conn, _fuel(1.0, 1, 88.0))
    conn.close()

    conn = connect(db_path)  # reopen: no second migration, data intact
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert len(read_all(conn)) == 3
    pk = _pk(conn)
    conn.close()
    assert pk == ["timestamp", "source_pgn", "engine_instance", "source_address"]


def test_store_newer_than_code_is_refused(tmp_path):
    import pytest

    db_path = str(tmp_path / "future.sqlite3")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(RuntimeError, match="newer"):
        connect(db_path)


def _open_and_close(db_path: str) -> None:
    connect(db_path).close()


def test_concurrent_first_opens_migrate_exactly_once(tmp_path):
    """Four processes race to open one pre-E1 file, five times over.
    Every open must succeed (the WAL-switch race, see
    `capture.store._enable_wal`), and the migration must run once: rows
    intact, not duplicated, version 1."""
    for trial in range(5):
        db_path = str(tmp_path / f"old{trial}.sqlite3")
        _make_v0_store(db_path)
        procs = [
            multiprocessing.Process(target=_open_and_close, args=(db_path,)) for _ in range(4)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=20)
        assert [p.exitcode for p in procs] == [0, 0, 0, 0], f"trial {trial}"
        conn = connect(db_path)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert len(read_all(conn)) == 2
        conn.close()


# -- Ticket E1b: CAN source address on every row --------------------------------


def test_two_senders_same_pgn_same_instant_are_two_rows(tmp_path):
    """Flipped by ticket E1b from the pinned
    `..._collapse_known_gap` (which asserted only the second GPS's fix
    survived): two senders of 129025 at one timestamp, told apart only by
    CAN source address, are two rows."""
    conn = connect(str(tmp_path / "t.sqlite3"))
    for lat, addr in ((50.1, 0x17), (50.2, 0x18)):
        append(conn, TelemetrySample(timestamp=7.0, sensor_tier="full_integration",
                                     lat_deg=lat, lon_deg=-4.1, source_pgn=129025,
                                     source_address=addr))
    rows = read_all(conn)
    conn.close()
    assert sorted((r.source_address, r.lat_deg) for r in rows) == [(0x17, 50.1), (0x18, 50.2)]


def test_same_sender_same_instant_still_replaces(tmp_path):
    conn = connect(str(tmp_path / "t.sqlite3"))
    for lat in (50.1, 50.2):
        append(conn, TelemetrySample(timestamp=7.0, sensor_tier="full_integration",
                                     lat_deg=lat, source_pgn=129025, source_address=0x17))
    rows = read_all(conn)
    conn.close()
    assert [r.lat_deg for r in rows] == [50.2]


def test_vessel_fuel_keys_on_instance_and_never_double_counts_a_duplicate_sender(tmp_path):
    """Engine identity is the instance: a different address per engine
    (the normal case) pairs fine. A second address reporting the *same*
    instance (a duplicate sender) never doubles that engine: the repeat
    closes the first group as a gap and its reading pairs afresh."""
    from capture.store import vessel_fuel_rate_rows

    conn = connect(str(tmp_path / "t.sqlite3"))
    for ts, inst, addr, lph in [
        (1.000, 0, 0x2A, 100.0), (1.010, 1, 0x2B, 110.0),   # normal: pairs
        (2.000, 0, 0x2A, 100.0), (2.002, 0, 0x3C, 105.0),   # duplicate sender of 0
        (2.010, 1, 0x2B, 110.0),
    ]:
        append(conn, TelemetrySample(timestamp=ts, sensor_tier="nmea_engine_fuel_rate",
                                     engine_fuel_rate_l_per_h=lph, source_pgn=127489,
                                     engine_instance=inst, source_address=addr))
    vessel = vessel_fuel_rate_rows(conn, expected_instances=(0, 1))
    conn.close()
    # Instant 2: 105 + 110, never 100 + 105 + 110.
    assert [(round(r.timestamp, 3), r.fuel_rate_l_per_h) for r in vessel] == [
        (1.01, 210.0),
        (2.01, 215.0),
    ]


def _make_v1_store(db_path: str) -> None:
    """A version-1 (post-E1, pre-E1b) file with the exact E1 DDL."""
    from capture.store import _V1_TABLE_DDL

    conn = sqlite3.connect(db_path)
    conn.execute(_V1_TABLE_DDL.format(name="telemetry"))
    conn.executemany(
        "INSERT INTO telemetry (timestamp, source_pgn, sensor_tier, lat_deg, "
        "engine_fuel_rate_l_per_h, engine_instance) VALUES (?, ?, ?, ?, ?, ?)",
        [(1.0, 129025, "full_integration", 50.1, None, 0),
         (1.0, 127489, "full_integration", None, 99.5, 0),
         (1.0, 127489, "full_integration", None, 88.0, 1)],
    )
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()


def _pk(conn) -> list[str]:
    cols = [(r[5], r[1]) for r in conn.execute("PRAGMA table_info(telemetry)") if r[5]]
    return [name for _, name in sorted(cols)]


def test_v1_store_migrates_to_v2_losslessly_and_idempotently(tmp_path):
    db_path = str(tmp_path / "v1.sqlite3")
    _make_v1_store(db_path)
    conn = connect(db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    rows = read_all(conn)
    assert [(r.source_pgn, r.engine_instance, r.source_address) for r in rows] == [
        (127489, 0, 255), (127489, 1, 255), (129025, 0, 255),
    ]
    assert _pk(conn) == ["timestamp", "source_pgn", "engine_instance", "source_address"]
    conn.close()
    conn = connect(db_path)  # reopen: no re-migration
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2 and len(read_all(conn)) == 3
    conn.close()


def test_v0_store_migrates_through_v1_to_v2(tmp_path):
    db_path = str(tmp_path / "v0.sqlite3")
    _make_v0_store(db_path)
    conn = connect(db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    rows = read_all(conn)
    assert [(r.source_pgn, r.engine_instance, r.source_address) for r in rows] == [
        (127489, 0, 255), (129025, 0, 255),
    ]
    assert next(r for r in rows if r.source_pgn == 127489).engine_fuel_rate_l_per_h == 99.5
    assert _pk(conn) == ["timestamp", "source_pgn", "engine_instance", "source_address"]
    conn.close()


def test_failed_migration_step_rolls_back_the_whole_chain(tmp_path, monkeypatch):
    """v0 -> v2 is one transaction: if the second step dies, the file is
    left exactly at v0, not stranded at v1."""
    import pytest

    import capture.store as store

    db_path = str(tmp_path / "v0.sqlite3")
    _make_v0_store(db_path)

    def boom(conn):
        raise RuntimeError("simulated failure in step 2")

    monkeypatch.setitem(store._MIGRATION_STEPS, 2, boom)
    with pytest.raises(RuntimeError, match="step 2"):
        connect(db_path)
    raw = sqlite3.connect(db_path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
    assert _pk(raw) == ["timestamp", "source_pgn"]
    assert raw.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0] == 2
    raw.close()
