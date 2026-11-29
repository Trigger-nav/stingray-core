"""Sensor & fault layer (ticket SYN1 Part 2): truth -> what instruments
actually report, then tier projection through the **real** file formats
B7's adapters read (`fit/import_adapters.py`) -- the writers below
produce exactly the columns those adapters parse, so imported synthetic
data goes through unmodified adapter code.

Error model, per channel and independently switchable:
- white noise (defaults mirror `fit/synthetic.py`'s / B7's conventions);
- **correlated** error -- a static fuel-meter calibration bias plus a slow
  bias drift, and AR(1) fuel noise (a miscalibrated meter is biased, not
  noisy, and that bias doesn't average out over a segment);
- quantisation -- pulse-count fuel meters, coarse RPM reporting;
- dropouts (whole-row and fuel-channel-only), timestamp jitter, and
  sleep/reboot holes (B5's named data risk) generated on demand.

Tier projection (design principle 3, one writer per tier):
- `full_integration` -> `write_monitoring_csv` (`MonitoringCsvAdapter`:
  UTC, STW, kg/h);
- `nmea_engine_fuel_rate` -> `write_elogbook_csv` (`ELogbookAdapter`:
  ship's local time, SOG only, L/h) -- and the NMEA 2000 frame path in
  `synth.replay`;
- `nmea_manual_fuel` -> `write_noon_report_csv` (`NoonReportAdapter`:
  one row per day, tank-dip fuel in tonnes).
"""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from synth.records import ObservedSample, TruthSample


@dataclass(frozen=True)
class SensorConfig:
    stw_noise_kn: float = 0.1
    stw_bias_fraction: float = 0.0  # speed-log calibration error (correlated)
    sog_noise_kn: float = 0.05
    heading_noise_deg: float = 0.5
    fuel_noise_fraction: float = 0.03
    fuel_ar1_rho: float = 0.0  # 0 = white; ->1 = slowly-wandering error
    fuel_bias_fraction: float = 0.0  # static meter miscalibration
    fuel_bias_drift_per_day: float = 0.0
    fuel_quantum_kg_per_h: float = 0.0  # pulse-count resolution, 0 = none
    rpm_quantum: float = 0.0
    row_dropout_probability: float = 0.0
    fuel_dropout_probability: float = 0.0
    reboot_holes_per_day: float = 0.0
    reboot_hole_mean_min: float = 20.0
    timestamp_jitter_s: float = 0.0
    sea_state_hs_error_fraction: float = 0.0  # forecast/reanalysis annotation error
    wave_direction_error_deg: float = 0.0

    @classmethod
    def ideal(cls) -> SensorConfig:
        """No error at all -- isolates truth-model richness from sensor
        effects (the richness-proof datasets use this)."""
        return cls(stw_noise_kn=0.0, sog_noise_kn=0.0, heading_noise_deg=0.0,
                   fuel_noise_fraction=0.0)

    @classmethod
    def flowmeter(cls) -> SensorConfig:
        """Full-integration tier: a good Coriolis-class flowmeter, decent
        speed log, small annotation error."""
        return cls(fuel_ar1_rho=0.3, fuel_bias_fraction=0.01, timestamp_jitter_s=1.0,
                   row_dropout_probability=0.002, reboot_holes_per_day=0.1,
                   sea_state_hs_error_fraction=0.1, wave_direction_error_deg=10.0)

    @classmethod
    def engine_fuel_rate(cls) -> SensorConfig:
        """NMEA + ECU fuel-rate tier: ECU-estimated fuel (biased a few
        percent, injector-map-quantised), coarse RPM, GPS speed only,
        flakier logging."""
        return cls(fuel_noise_fraction=0.05, fuel_ar1_rho=0.6, fuel_bias_fraction=0.04,
                   fuel_bias_drift_per_day=0.0003, fuel_quantum_kg_per_h=0.5, rpm_quantum=25.0,
                   timestamp_jitter_s=2.0, row_dropout_probability=0.01,
                   fuel_dropout_probability=0.01, reboot_holes_per_day=0.5,
                   sea_state_hs_error_fraction=0.15, wave_direction_error_deg=15.0)


def _reboot_holes(
    t_min: float, t_max: float, config: SensorConfig, rng: np.random.Generator
) -> list[tuple[float, float]]:
    if config.reboot_holes_per_day <= 0:
        return []
    days = (t_max - t_min) / 86400.0
    n = int(rng.poisson(config.reboot_holes_per_day * max(days, 0.0)))
    starts = np.sort(rng.uniform(t_min, t_max, n))
    return [(float(s), float(s + rng.exponential(config.reboot_hole_mean_min * 60.0)))
            for s in starts]


def _quantise(value: float, quantum: float) -> float:
    return round(value / quantum) * quantum if quantum > 0 else value


def observe(
    truth: list[TruthSample], config: SensorConfig, rng: np.random.Generator
) -> list[ObservedSample]:
    """Applies `config`'s error model to a time-ordered truth stream.
    Correlated states (AR(1) fuel error, bias drift) run continuously
    across the whole campaign -- a meter's miscalibration doesn't reset
    between passages."""
    if not truth:
        return []
    t0 = truth[0].t_epoch_s
    holes = _reboot_holes(t0, truth[-1].t_epoch_s, config, rng)
    hole_i = 0
    ar_state = 0.0
    innovation_std = config.fuel_noise_fraction * math.sqrt(max(0.0, 1 - config.fuel_ar1_rho**2))
    out: list[ObservedSample] = []
    for s in truth:
        # Draw every random number for every row (even ones about to be
        # dropped) so changing one dropout setting doesn't reshuffle the
        # noise on every other row -- datasets stay comparable.
        ar_state = config.fuel_ar1_rho * ar_state + float(rng.normal(0.0, innovation_std))
        n_stw, n_sog, n_hdg, n_cog, n_hs, n_dir, jitter = (float(x) for x in rng.normal(size=7))
        drop_row = rng.random() < config.row_dropout_probability
        drop_fuel = rng.random() < config.fuel_dropout_probability

        while hole_i < len(holes) and holes[hole_i][1] < s.t_epoch_s:
            hole_i += 1
        in_hole = hole_i < len(holes) and holes[hole_i][0] <= s.t_epoch_s <= holes[hole_i][1]
        if drop_row or in_hole:
            continue

        days = (s.t_epoch_s - t0) / 86400.0
        bias = config.fuel_bias_fraction + config.fuel_bias_drift_per_day * days
        fuel = s.fuel_kg_per_h * (1 + bias + ar_state)
        fuel = None if drop_fuel else max(0.0, _quantise(fuel, config.fuel_quantum_kg_per_h))
        stw = max(0.0, s.stw_kn * (1 + config.stw_bias_fraction) + n_stw * config.stw_noise_kn)
        hs = max(0.0, s.hs_m * (1 + n_hs * config.sea_state_hs_error_fraction))
        out.append(
            ObservedSample(
                t_epoch_s=s.t_epoch_s + jitter * config.timestamp_jitter_s,
                passage_id=s.passage_id,
                lat_deg=s.lat_deg,
                lon_deg=s.lon_deg,
                heading_deg=(s.heading_deg + n_hdg * config.heading_noise_deg) % 360.0,
                cog_deg=(s.cog_deg + n_cog * config.heading_noise_deg) % 360.0,
                stw_kn=stw,
                sog_kn=max(0.0, s.sog_kn + n_sog * config.sog_noise_kn),
                active_engines=s.active_engines,
                engine_rpm=_quantise(s.engine_rpm, config.rpm_quantum),
                fuel_kg_per_h=fuel,
                hs_m=hs,
                period_peak_s=s.period_peak_s,
                wave_from_deg=(s.wave_from_deg + n_dir * config.wave_direction_error_deg) % 360.0,
            )
        )
    out.sort(key=lambda o: o.t_epoch_s)  # jitter can reorder neighbours
    return out


def by_passage(samples: list[ObservedSample]) -> dict[str, list[ObservedSample]]:
    groups: dict[str, list[ObservedSample]] = defaultdict(list)
    for s in samples:
        groups[s.passage_id].append(s)
    return dict(groups)


# ---------------------------------------------------------------------------
# Tier projection -- writers for the exact formats fit/import_adapters.py
# parses. A row missing a field its adapter requires is omitted, not
# written blank: that is how a real logger's dropout looks in these
# exports (a missing row), and the adapters would (correctly) refuse a
# blank required cell.
# ---------------------------------------------------------------------------

MONITORING_CSV_COLUMNS = (
    "timestamp_utc", "lat_deg", "lon_deg", "stw_kn", "heading_deg", "active_engines",
    "fuel_kg_per_h", "hs_m", "period_peak_s", "wave_from_deg",
)
ELOGBOOK_CSV_COLUMNS = (
    "local_datetime", "timezone", "lat_deg", "lon_deg", "sog_kn", "heading_deg",
    "active_engines", "fuel_l_per_h", "hs_m", "period_peak_s", "wave_from_deg",
)
NOON_REPORT_CSV_COLUMNS = (
    "report_date", "local_time", "timezone", "lat_deg", "lon_deg", "distance_run_nm",
    "hours_run", "fuel_consumed_mt", "active_engines",
)


def _iso_utc(t_epoch_s: float) -> str:
    return datetime.fromtimestamp(t_epoch_s, tz=UTC).isoformat()


def _local(t_epoch_s: float, tz: str) -> datetime:
    return datetime.fromtimestamp(t_epoch_s, tz=ZoneInfo(tz))


def write_monitoring_csv(path: Path, samples: list[ObservedSample]) -> int:
    """Full-integration tier. Returns rows written."""
    n = 0
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(MONITORING_CSV_COLUMNS)
        for s in samples:
            fields = (s.lat_deg, s.lon_deg, s.stw_kn, s.heading_deg, s.active_engines,
                      s.fuel_kg_per_h)
            if any(v is None for v in fields):
                continue
            w.writerow([
                _iso_utc(s.t_epoch_s), f"{s.lat_deg:.6f}", f"{s.lon_deg:.6f}", f"{s.stw_kn:.3f}",
                f"{s.heading_deg:.2f}", s.active_engines, f"{s.fuel_kg_per_h:.3f}",
                "" if s.hs_m is None else f"{s.hs_m:.3f}",
                "" if s.period_peak_s is None else f"{s.period_peak_s:.3f}",
                "" if s.wave_from_deg is None else f"{s.wave_from_deg:.2f}",
            ])
            n += 1
    return n


def write_elogbook_csv(
    path: Path, samples: list[ObservedSample], *, tz: str, fuel_density_kg_per_l: float = 0.85
) -> int:
    """NMEA + engine-fuel-rate tier: ship's local time (whole seconds,
    as the adapter's `%H:%M:%S` parse requires), SOG only, L/h.

    `fuel_density_kg_per_l` converts the truth's kg/h to the litres an
    ECU reports. `ELogbookAdapter` converts back with its own fixed
    `MARINE_DIESEL_KG_PER_L`; if the two differ, that mismatch *is* a
    realistic correlated error and is left in deliberately."""
    n = 0
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(ELOGBOOK_CSV_COLUMNS)
        last_second = None
        for s in samples:
            fields = (s.lat_deg, s.lon_deg, s.sog_kn, s.heading_deg, s.active_engines,
                      s.fuel_kg_per_h)
            if any(v is None for v in fields):
                continue
            local = _local(round(s.t_epoch_s), tz)
            stamp = local.strftime("%Y-%m-%d %H:%M:%S")
            if stamp == last_second:  # jitter collided two rows into one second
                continue
            last_second = stamp
            w.writerow([
                stamp, tz, f"{s.lat_deg:.6f}", f"{s.lon_deg:.6f}", f"{s.sog_kn:.3f}",
                f"{s.heading_deg:.2f}", s.active_engines,
                f"{s.fuel_kg_per_h / fuel_density_kg_per_l:.3f}",
                "" if s.hs_m is None else f"{s.hs_m:.3f}",
                "" if s.period_peak_s is None else f"{s.period_peak_s:.3f}",
                "" if s.wave_from_deg is None else f"{s.wave_from_deg:.2f}",
            ])
            n += 1
    return n


@dataclass(frozen=True)
class NoonReportConfig:
    tank_dip_resolution_mt: float = 0.05  # manual sounding, read to the nearest 50 kg
    noon_local_hour: int = 12


def write_noon_report_csv(
    path: Path,
    truth: list[TruthSample],
    *,
    tz: str,
    config: NoonReportConfig | None = None,
) -> int:
    """NMEA + manual-daily-fuel tier, aggregated from **truth** (a noon
    report's error is its coarse aggregation and tank-dip rounding, not
    instrument noise -- modelled here directly). One row per local
    noon-to-noon day with any underway time; `distance_run_nm` is over
    ground, `active_engines` the day's most-used configuration."""
    config = config or NoonReportConfig()
    days: dict[str, dict] = {}
    for prev, cur in zip(truth, truth[1:]):
        dt_s = cur.t_epoch_s - prev.t_epoch_s
        if dt_s <= 0 or dt_s > 600 or prev.passage_id != cur.passage_id:
            continue
        local = _local(prev.t_epoch_s, tz) - timedelta(hours=config.noon_local_hour)
        key = local.date().isoformat()
        d = days.setdefault(key, {"dist": 0.0, "hours": 0.0, "fuel": 0.0, "engines": {},
                                  "last": prev})
        d["dist"] += prev.sog_kn * dt_s / 3600.0
        d["hours"] += dt_s / 3600.0
        d["fuel"] += prev.fuel_kg_per_h * dt_s / 3600.0
        d["engines"][prev.active_engines] = d["engines"].get(prev.active_engines, 0) + dt_s
        d["last"] = cur
    n = 0
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(NOON_REPORT_CSV_COLUMNS)
        for key in sorted(days):
            d = days[key]
            if d["hours"] <= 0:
                continue
            report_day = datetime.fromisoformat(key) + timedelta(days=1)
            fuel_mt = _quantise(d["fuel"] / 1000.0, config.tank_dip_resolution_mt)
            w.writerow([
                report_day.date().isoformat(), f"{config.noon_local_hour:02d}:00:00", tz,
                f"{d['last'].lat_deg:.5f}", f"{d['last'].lon_deg:.5f}", f"{d['dist']:.2f}",
                f"{d['hours']:.3f}", f"{fuel_mt:.3f}", max(d["engines"], key=d["engines"].get),
            ])
            n += 1
    return n

