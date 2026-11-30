"""Local telemetry store (ticket B1/B5 design 7-8): SQLite, append-only,
the natural single-PC-scale equivalent of the "local store" ticket 1.3
later builds out fully -- boring, zero-ceremony, matches this project's
existing "boring tech" bias.

Concurrent access (plan review addition #1): the same file is written by
`capture/service.py` (continuous, one OS process) and read by the planner
process's `GET /v1/telemetry/status` handler (`api/routes.py`, design 8) --
two independent OS processes. Every connection this module opens sets
`PRAGMA journal_mode=WAL` (readers don't block the writer, and vice versa)
and `PRAGMA busy_timeout=5000` (a writer momentarily contending with WAL's
checkpoint, or two near-simultaneous opens, retries for up to 5s instead of
raising `database is locked` immediately) -- via one shared helper
(`connect`), not duplicated per call site.

Per-engine rows (ticket E1): the primary key includes `engine_instance`,
so a twin-engine vessel's simultaneous 127488/127489 readings are two rows,
not one overwriting the other. Rows are per engine; **vessel** fuel rate is
the sum over instances, and `vessel_fuel_rate_rows` is the one place that
sum is defined -- consumers must not invent their own join.

Per-sender rows (ticket E1b): the key also includes the CAN
`source_address`, so two senders of one PGN (dual GPS on 129025/129026)
are two rows. The store records the bus truth. Choosing a primary
source is ticket 1.3's policy, not this module's.

Schema version lives in `PRAGMA user_version`; `connect` migrates any
older file in place, step by step, in one transaction.
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass

from capture.telemetry import MotionSample, SensorTier, TelemetrySample

SCHEMA_VERSION = 2

_COLUMNS = (
    "timestamp, source_pgn, sensor_tier, lat_deg, lon_deg, sog_kn, cog_deg, heading_deg, "
    "stw_kn, engine_fuel_rate_l_per_h, engine_rpm, motion_heave_m, motion_roll_deg, "
    "motion_pitch_deg, motion_accel_vertical_ms2"
)

# NOT NULL DEFAULT 0, not nullable: SQLite allows NULL in a non-INTEGER-
# PRIMARY-KEY key column, and NULLs compare unequal -- duplicate "no
# instance" rows would silently multiply instead of replacing.
_TABLE_DDL = """
CREATE TABLE {name} (
    timestamp REAL NOT NULL,
    source_pgn INTEGER NOT NULL,
    sensor_tier TEXT NOT NULL,
    lat_deg REAL,
    lon_deg REAL,
    sog_kn REAL,
    cog_deg REAL,
    heading_deg REAL,
    stw_kn REAL,
    engine_fuel_rate_l_per_h REAL,
    engine_rpm REAL,
    motion_heave_m REAL,
    motion_roll_deg REAL,
    motion_pitch_deg REAL,
    motion_accel_vertical_ms2 REAL,
    engine_instance INTEGER NOT NULL DEFAULT 0,
    source_address INTEGER NOT NULL DEFAULT 255,
    PRIMARY KEY (timestamp, source_pgn, engine_instance, source_address)
);
"""

# Each step's starting schema is the previous step's DDL; frozen copies of
# historical DDL live with the step that consumes them, so the current
# `_TABLE_DDL` can keep moving without rewriting history.
_V1_TABLE_DDL = """
CREATE TABLE {name} (
    timestamp REAL NOT NULL,
    source_pgn INTEGER NOT NULL,
    sensor_tier TEXT NOT NULL,
    lat_deg REAL,
    lon_deg REAL,
    sog_kn REAL,
    cog_deg REAL,
    heading_deg REAL,
    stw_kn REAL,
    engine_fuel_rate_l_per_h REAL,
    engine_rpm REAL,
    motion_heave_m REAL,
    motion_roll_deg REAL,
    motion_pitch_deg REAL,
    motion_accel_vertical_ms2 REAL,
    engine_instance INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (timestamp, source_pgn, engine_instance)
);
"""


def _rebuild(conn: sqlite3.Connection, ddl: str, copy_columns: str, select_exprs: str) -> None:
    """SQLite can't alter a primary key in place: build the new table,
    copy every row across, swap it in."""
    conn.execute(ddl.format(name="telemetry_new"))
    conn.execute(
        f"INSERT INTO telemetry_new ({copy_columns}) SELECT {select_exprs} FROM telemetry"
    )
    conn.execute("DROP TABLE telemetry")
    conn.execute("ALTER TABLE telemetry_new RENAME TO telemetry")


def _step_to_v1(conn: sqlite3.Connection) -> None:
    """v0 -> v1 (ticket E1): add `engine_instance` to the key; every
    existing row becomes instance 0. Lossless: pre-E1 rows were already
    collapsed to one engine per instant when written."""
    _rebuild(conn, _V1_TABLE_DDL, f"{_COLUMNS}, engine_instance", f"{_COLUMNS}, 0")


def _step_to_v2(conn: sqlite3.Connection) -> None:
    """v1 -> v2 (ticket E1b): add `source_address` to the key; every
    existing row gets 255, the J1939 null address ("sender unknown").
    Lossless for the same reason: two senders that collided pre-E1b were
    already collapsed when written."""
    _rebuild(
        conn,
        _TABLE_DDL,
        f"{_COLUMNS}, engine_instance, source_address",
        f"{_COLUMNS}, engine_instance, 255",
    )


_MIGRATION_STEPS = {1: _step_to_v1, 2: _step_to_v2}


def _migrate(conn: sqlite3.Connection) -> None:
    """Brings the file to `SCHEMA_VERSION` inside one write transaction.
    `BEGIN IMMEDIATE` takes the write lock up front (waiting out
    `busy_timeout` if another process holds it), and `user_version` is
    re-read *inside* the transaction, so two processes opening the same
    older file at once migrate it exactly once.

    Runs every step from the file's version up to `SCHEMA_VERSION` in
    order (a v0 file goes through v1 to v2), all in the one transaction.
    Either the whole chain lands or nothing does. A fresh file is created
    directly at the current schema."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"telemetry store schema version {version} is newer than this code "
                f"understands ({SCHEMA_VERSION}); refusing to open it"
            )
        if version < SCHEMA_VERSION:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='telemetry'"
            ).fetchone()
            if exists:
                for target in range(version + 1, SCHEMA_VERSION + 1):
                    _MIGRATION_STEPS[target](conn)
            else:
                conn.execute(_TABLE_DDL.format(name="telemetry"))
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def connect(db_path: str) -> sqlite3.Connection:
    """Shared connection-opening helper -- every caller (the continuous
    writer in `capture/service.py`, and `query_status`'s one-off reads
    below) goes through this, so the WAL/busy_timeout pragmas are never
    forgotten at a call site."""
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.execute("PRAGMA busy_timeout=5000")
    _enable_wal(conn)
    _migrate(conn)
    return conn


def _enable_wal(conn: sqlite3.Connection, budget_s: float = 5.0) -> None:
    """Switching a file into WAL needs an exclusive lock, and SQLite can
    return `database is locked` for that switch without consulting the
    busy handler. Several processes opening the same not-yet-WAL file at
    once (a first boot, with the capture service and the planner starting
    together) lose that race. Found in ticket E1: the pre-E1 `connect()`
    failed 27 of 80 opens in a 4-process race test. Retried here within
    the same 5s budget as `busy_timeout`. Once the file is WAL, the mode
    is persistent and this returns on the first try."""
    deadline = time.monotonic() + budget_s
    delay = 0.005
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.1)


def append(conn: sqlite3.Connection, sample: TelemetrySample) -> None:
    """Takes an already-open connection (not a path) -- `capture/
    service.py` holds one connection open for its whole run rather than
    reconnecting per sample; `query_status` below is the only caller that
    opens a short-lived connection per call, since it's infrequent
    (one poll per health check)."""
    motion = sample.motion
    conn.execute(
        """
        INSERT OR REPLACE INTO telemetry (
            timestamp, source_pgn, sensor_tier, lat_deg, lon_deg, sog_kn,
            cog_deg, heading_deg, stw_kn, engine_fuel_rate_l_per_h,
            engine_rpm, motion_heave_m, motion_roll_deg, motion_pitch_deg,
            motion_accel_vertical_ms2, engine_instance, source_address
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            sample.timestamp,
            sample.source_pgn or 0,
            sample.sensor_tier,
            sample.lat_deg,
            sample.lon_deg,
            sample.sog_kn,
            sample.cog_deg,
            sample.heading_deg,
            sample.stw_kn,
            sample.engine_fuel_rate_l_per_h,
            sample.engine_rpm,
            motion.heave_m if motion else None,
            motion.roll_deg if motion else None,
            motion.pitch_deg if motion else None,
            motion.accel_vertical_ms2 if motion else None,
            sample.engine_instance,
            sample.source_address,
        ),
    )
    conn.commit()


def read_all(conn: sqlite3.Connection) -> list[TelemetrySample]:
    """Test/debug convenience -- not used on the hot write path."""
    rows = conn.execute(
        """
        SELECT timestamp, source_pgn, sensor_tier, lat_deg, lon_deg, sog_kn,
               cog_deg, heading_deg, stw_kn, engine_fuel_rate_l_per_h,
               engine_rpm, motion_heave_m, motion_roll_deg, motion_pitch_deg,
               motion_accel_vertical_ms2, engine_instance, source_address
        FROM telemetry ORDER BY timestamp, source_pgn, engine_instance, source_address
        """
    ).fetchall()
    samples = []
    for row in rows:
        has_motion = any(v is not None for v in row[11:15])
        motion = (
            MotionSample(
                heave_m=row[11], roll_deg=row[12], pitch_deg=row[13], accel_vertical_ms2=row[14]
            )
            if has_motion
            else None
        )
        samples.append(
            TelemetrySample(
                timestamp=row[0],
                source_pgn=row[1],
                sensor_tier=row[2],
                lat_deg=row[3],
                lon_deg=row[4],
                sog_kn=row[5],
                cog_deg=row[6],
                heading_deg=row[7],
                stw_kn=row[8],
                engine_fuel_rate_l_per_h=row[9],
                engine_rpm=row[10],
                motion=motion,
                engine_instance=row[15],
                source_address=row[16],
            )
        )
    return samples


# PGN 127489's nominal transmit interval is 500ms. A gateway stamps each
# CAN frame with its own receipt time, so the per-engine frames of one
# cycle arrive milliseconds apart, never at an identical timestamp. Half
# the interval groups one cycle's readings without ever merging two cycles.
DEFAULT_PAIRING_WINDOW_S = 0.25
_FUEL_PGN = 127489


@dataclass(frozen=True)
class VesselFuelRow:
    timestamp: float  # the latest per-engine reading in the group
    fuel_rate_l_per_h: float  # sum over every expected engine instance
    per_engine_l_per_h: tuple[float, ...]  # in instance order


def vessel_fuel_rate_rows(
    conn: sqlite3.Connection,
    expected_instances: Iterable[int],
    *,
    pairing_window_s: float = DEFAULT_PAIRING_WINDOW_S,
    t_start: float | None = None,
    t_end: float | None = None,
) -> list[VesselFuelRow]:
    """The vessel's fuel rate: the sum of every engine's PGN 127489
    reading, one row per instant -- the single documented definition of
    "vessel fuel" over this store (ticket E1).

    Readings are grouped into instants in time order: a group grows while
    each next reading is within `pairing_window_s` of the group's first
    and comes from an instance the group doesn't have yet. A group emits a
    row only if it holds **exactly** `expected_instances`, each with a
    non-null fuel rate. A half-reported instant is a gap, not a
    half-rate vessel: the result never reports one engine's burn as the
    vessel's. Rows from an unexpected instance (e.g. a third ECU on a
    twin-engine boat) make their group incomplete-by-mismatch and are
    likewise skipped rather than added in.

    Engine identity is the `instance` field, never the CAN source
    address (ticket E1b): an ECU swap or bus re-address changes the
    address, not the engine. If two addresses report the *same* instance
    (a duplicate sender), the repeat closes the open group (now
    incomplete, so a gap) and starts a new one that can still pair with
    the other engines. An engine is never counted twice. Which duplicate's
    reading lands in a complete instant just follows arrival order;
    deduplicating senders is ticket 1.3's policy, not this helper's.

    `expected_instances` is a vessel fact (its engine count and
    numbering) the caller supplies. The store doesn't infer it, because
    "which instances appeared" can't tell an engine that is switched off
    from one whose ECU went quiet."""
    expected = tuple(sorted(set(expected_instances)))
    if not expected:
        raise ValueError("expected_instances must name at least one engine instance")
    query = (
        "SELECT timestamp, engine_instance, engine_fuel_rate_l_per_h FROM telemetry "
        "WHERE source_pgn = ?"
    )
    params: list[float] = [_FUEL_PGN]
    if t_start is not None:
        query += " AND timestamp >= ?"
        params.append(t_start)
    if t_end is not None:
        query += " AND timestamp <= ?"
        params.append(t_end)
    rows = conn.execute(query + " ORDER BY timestamp, engine_instance", params).fetchall()

    out: list[VesselFuelRow] = []
    group: dict[int, tuple[float, float | None]] = {}
    group_t0 = 0.0

    def flush() -> None:
        if tuple(sorted(group)) == expected and all(v is not None for _, v in group.values()):
            per_engine = tuple(group[i][1] for i in expected)
            out.append(
                VesselFuelRow(
                    timestamp=max(t for t, _ in group.values()),
                    fuel_rate_l_per_h=float(sum(per_engine)),
                    per_engine_l_per_h=per_engine,
                )
            )

    for ts, instance, fuel in rows:
        if group and (ts - group_t0 > pairing_window_s or instance in group):
            flush()
            group = {}
        if not group:
            group_t0 = ts
        group[instance] = (ts, fuel)
    if group:
        flush()
    return out


@dataclass(frozen=True)
class TelemetryStatus:
    last_sample_at: float | None
    sensor_tier: SensorTier | None
    sample_count: int
    gap_seconds: float | None


def query_status(db_path: str) -> TelemetryStatus:
    """Read-only summary for `GET /v1/telemetry/status` (api/routes.py) --
    opens a short-lived connection since this is called infrequently (one
    poll per health check), not the hot write path `append` serves."""
    if not os.path.exists(db_path):
        return TelemetryStatus(
            last_sample_at=None, sensor_tier=None, sample_count=0, gap_seconds=None
        )
    conn = connect(db_path)
    try:
        count = conn.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0]
        if count == 0:
            return TelemetryStatus(
                last_sample_at=None, sensor_tier=None, sample_count=0, gap_seconds=None
            )
        row = conn.execute(
            "SELECT timestamp, sensor_tier FROM telemetry ORDER BY timestamp DESC LIMIT 1"
        ).fetchone()
        last_sample_at, sensor_tier = row
        return TelemetryStatus(
            last_sample_at=last_sample_at,
            sensor_tier=sensor_tier,
            sample_count=count,
            gap_seconds=time.time() - last_sample_at,
        )
    finally:
        conn.close()
