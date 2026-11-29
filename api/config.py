"""Env-driven settings for the planner service (ticket B1). A plain
dataclass + `from_env()`, not a new dependency (pydantic-settings isn't in
pyproject.toml) -- matches this project's "boring tech" bias.

`role` is the one flag that makes the identical codebase behave correctly
on either deployment target (contract point 2, docs/plans/ticket-B1.md
design 5): `cloud` serves `GET /v1/weather/latest.npz` and expects an
external cron to keep the local npz fresh (`ingest.fetch_grib_*`, never
imported here); `vessel` runs the opportunistic pull task
(api/weather_sync.py) instead and never touches `ingest.*` at all -- which
is also what keeps the Windows/macOS PyInstaller build free of cfgrib's
eccodes system dependency.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

Role = Literal["cloud", "vessel"]


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw is not None else default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw is not None else default


_TRUE_TOKENS = frozenset({"1", "true", "yes", "on"})
_FALSE_TOKENS = frozenset({"0", "false", "no", "off"})


def _env_bool(name: str, default: bool) -> bool:
    """Ticket P1. The first bool setting in this module, so it sets the
    convention: unset -> the declared default, otherwise a documented
    token set, and a `ValueError` on anything else.

    Fail-fast (rather than treating an unrecognised value as `False`)
    matches `STINGRAY_ROLE`'s own validation in `from_env` below, and
    matters more here than it looks: `False` is the *permissive*
    direction for every flag of this shape, so a typo
    (`STINGRAY_FAVOURITES_READ_ONLY=tru`) would silently leave a public
    deployment writable with no signal anywhere."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    token = raw.strip().lower()
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    raise ValueError(f"{name} must be one of {sorted(_TRUE_TOKENS | _FALSE_TOKENS)}, got {raw!r}")


def _env_origins(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return tuple(origin.strip() for origin in raw.split(",") if origin.strip())


@dataclass(frozen=True)
class Settings:
    role: Role = "vessel"
    host: str = "127.0.0.1"
    port: int = 8000

    vessel_spec_path: str = "data/vessel_specs/mys_50m_default.yaml"
    weather_npz_path: str = "data/weather/ecmwf_western_med.npz"
    # capture/'s local SQLite store (design 4/8) -- the planner process
    # only ever reads this file (GET /v1/telemetry/status); capture/service.py
    # is the sole writer, in a separate OS process.
    telemetry_db_path: str = "data/telemetry/telemetry.sqlite3"
    # Ticket R1: a separate SQLite file from telemetry_db_path above --
    # different writer (api/favourites.py, the planner process itself, not
    # capture/service.py), different lifecycle (per-vessel saved
    # endpoints, not continuous sensor logging).
    favourites_db_path: str = "data/favourites/favourites.sqlite3"
    # Ticket P1: when True, POST/DELETE /v1/favourites return 403
    # (api/favourites.py's FavouritesReadOnlyError); GET is unaffected.
    # Deliberately its own flag rather than derived from `role` above:
    # `role` is a deployment-target flag (data path, network posture),
    # not a trust-posture one -- a future cloud deployment serving a real
    # tenant will want writes enabled, so tying the two would make that
    # deployment impossible without a code change. The public demo VM,
    # whose single shared Basic Auth credential is embedded in the hosted
    # demo page's own JavaScript, sets this in its .env.
    favourites_read_only: bool = False
    # None -> RealGeography()'s own committed-data defaults
    # (core.geography.DEFAULT_COASTLINE_PATH etc.).
    coastline_path: str | None = None
    bathymetry_path: str | None = None
    nogo_path: str | None = None
    tss_path: str | None = None

    # Ticket R1: None (default, every currently-deployed instance) ->
    # api/state.py's load_region_packs() synthesizes a single implicit
    # "med" pack from the flat coastline_path/etc. fields above, so no
    # existing deployment needs a new file to keep working unchanged. Set
    # to opt a deployment into multiple packs -- a YAML file listing every
    # pack manifest path this instance should load (data/region_packs.yaml
    # is the committed example: Med + UK South-West).
    region_packs_path: str | None = None

    pool_size: int | None = None  # None -> os.cpu_count()

    auth_user: str = ""
    auth_password: str = ""

    # vessel-role only (api/weather_sync.py).
    cloud_weather_url: str | None = None
    weather_sync_interval_s: float = 900.0  # 15 min, opportunistic

    # both roles (api/state.py's hot-swap watcher).
    weather_watch_interval_s: float = 30.0

    # job store eviction (api/jobs.py) -- bridge PCs run for weeks without
    # a restart, so the in-memory job dict needs bounded growth.
    job_ttl_s: float = 86_400.0  # 24h past finished_at
    job_max_size: int = 5_000
    job_eviction_interval_s: float = 300.0  # 5 min sweep cadence
    # Ticket B2 amendment: caps queued+running jobs (not the total stored
    # record count -- job_max_size above already bounds that) so a client
    # bug/retry loop or a burst of demo traffic can't unboundedly queue
    # work behind the ProcessPoolExecutor; JobStore.submit() raises
    # QueueFullError once this many jobs are queued or running, mapped to
    # HTTP 429 (api/errors.py). 20 is a generous multiple of a typical
    # pool_size (os.cpu_count()) -- deep enough that a legitimate burst of
    # a few users isn't rejected, shallow enough that a runaway client
    # can't build an hours-long backlog before anyone notices.
    max_queue_depth: int = 20

    # ticket B2: browser-origin allow-list for the demo UI (api/main.py's
    # CORSMiddleware). A tuple, not a list, so the frozen dataclass's
    # default doesn't need default_factory.
    cors_origins: tuple[str, ...] = ("http://localhost:8080",)

    @classmethod
    def from_env(cls) -> Settings:
        role = os.environ.get("STINGRAY_ROLE", "vessel")
        if role not in ("cloud", "vessel"):
            raise ValueError(f"STINGRAY_ROLE must be 'cloud' or 'vessel', got {role!r}")
        pool_size_raw = os.environ.get("STINGRAY_POOL_SIZE")
        return cls(
            role=role,  # type: ignore[arg-type]
            host=os.environ.get("STINGRAY_HOST", "127.0.0.1"),
            port=_env_int("STINGRAY_PORT", 8000),
            vessel_spec_path=os.environ.get(
                "STINGRAY_VESSEL_SPEC_PATH", "data/vessel_specs/mys_50m_default.yaml"
            ),
            weather_npz_path=os.environ.get(
                "STINGRAY_WEATHER_NPZ_PATH", "data/weather/ecmwf_western_med.npz"
            ),
            telemetry_db_path=os.environ.get(
                "STINGRAY_TELEMETRY_DB_PATH", "data/telemetry/telemetry.sqlite3"
            ),
            favourites_db_path=os.environ.get(
                "STINGRAY_FAVOURITES_DB_PATH", "data/favourites/favourites.sqlite3"
            ),
            favourites_read_only=_env_bool("STINGRAY_FAVOURITES_READ_ONLY", False),
            coastline_path=os.environ.get("STINGRAY_COASTLINE_PATH"),
            bathymetry_path=os.environ.get("STINGRAY_BATHYMETRY_PATH"),
            nogo_path=os.environ.get("STINGRAY_NOGO_PATH"),
            tss_path=os.environ.get("STINGRAY_TSS_PATH"),
            region_packs_path=os.environ.get("STINGRAY_REGION_PACKS_PATH"),
            pool_size=int(pool_size_raw) if pool_size_raw is not None else None,
            auth_user=os.environ.get("STINGRAY_API_USER", ""),
            auth_password=os.environ.get("STINGRAY_API_PASSWORD", ""),
            cloud_weather_url=os.environ.get("STINGRAY_CLOUD_WEATHER_URL"),
            weather_sync_interval_s=_env_float("STINGRAY_WEATHER_SYNC_INTERVAL_S", 900.0),
            weather_watch_interval_s=_env_float("STINGRAY_WEATHER_WATCH_INTERVAL_S", 30.0),
            job_ttl_s=_env_float("STINGRAY_JOB_TTL_S", 86_400.0),
            job_max_size=_env_int("STINGRAY_JOB_MAX_SIZE", 5_000),
            job_eviction_interval_s=_env_float("STINGRAY_JOB_EVICTION_INTERVAL_S", 300.0),
            max_queue_depth=_env_int("STINGRAY_MAX_QUEUE_DEPTH", 20),
            cors_origins=_env_origins("STINGRAY_CORS_ORIGINS", ("http://localhost:8080",)),
        )
