"""Voyage generator (ticket SYN1 Part 3) -- the "virtual Green Storm".

A `CampaignSpec` (home port, destination set, schedule, speed/engine
policy, identifiability knob) becomes a continuous true telemetry stream
(`TruthSample`s, one per `sample_interval_s` while underway) plus
per-passage ground truth, by stepping a `synth.truth` vessel along real
routes through **real** weather:

- `ForecastFieldWeather` samples real `GriddedWeatherField`s (UK/Med pack
  npz), cycling through them for a campaign longer than the fields span
  -- weather diversity is exactly the real data given, never invented;
  pass more forecast cycles for more of it (the committed UK npz is one
  48h cycle with Hs 0.14-0.59m, so a CI campaign on it is a calm-ish one).
- `AnnotatedTrackWeather` reads `ingest/fetch_era5_track.py`'s annotated
  CSV (reanalysis-shaped data): export the campaign's track with
  `write_track_csv`, annotate it with the real ERA5 tool, regenerate. The
  kinematics are STW-controlled, so the track is weather-independent
  whenever currents are zero (ERA5 carries none) and the timestamps line
  up exactly.

Geometry comes from `core.units` (rhumb-line distance/bearing, current
triangle). Routes are polylines through hand-checked open-water
waypoints; pass a `core.geography` instance to `generate_campaign` to
assert every logged position is navigable.

Passage = one round trip (out, on station, back): the unit
`passage_holdout_split` groups on, so a whole day-trip's shared
conditions never straddle train/holdout.
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

import numpy as np

from core.track import TRACK_CSV_COLUMNS
from core.units import (
    LatLon,
    bearing_deg,
    distance_m,
    kn_to_ms,
    ms_to_kn,
    resolve_course_to_steer_deg,
    resolve_ground_speed_ms,
)
from core.weather import GriddedWeatherField, WeatherSample
from synth.records import TruthSample
from synth.truth import OperatingPoint, ParametricTruthVessel

Identifiability = Literal["poor", "varied"]

# Monday 2027-05-03 00:00 UTC -- the May-2027 internship start, so a
# default campaign's dates read naturally against that calendar.
DEFAULT_START_EPOCH_S = datetime(2027, 5, 3, tzinfo=UTC).timestamp()


class WeatherSource(Protocol):
    def sample(self, lat_deg: float, lon_deg: float, t_epoch_s: float) -> WeatherSample: ...


@dataclass
class ForecastFieldWeather:
    """Maps campaign time onto real forecast fields. Day `d` uses
    `fields[d % len(fields)]`, read at `(hour-of-day + d * day_phase_h)`
    modulo the field's span -- each day is a contiguous real weather
    window (a passage sees the field evolve exactly as forecast), while
    successive days start at different offsets so even one 48h cycle is
    sampled across its whole span rather than replaying the same two
    morning windows. Nothing is synthesised: every value is a real
    `GriddedWeatherField.sample()`."""

    fields: list[GriddedWeatherField]
    start_epoch_s: float
    day_phase_h: float = 7.0

    def sample(self, lat_deg: float, lon_deg: float, t_epoch_s: float) -> WeatherSample:
        elapsed_h = (t_epoch_s - self.start_epoch_s) / 3600.0
        day = int(elapsed_h // 24)
        field_ = self.fields[day % len(self.fields)]
        hours = field_._hours
        span_h = float(hours[-1] - hours[0])
        offset_h = (elapsed_h - 24 * day + day * self.day_phase_h) % span_h
        return field_.sample(lat_deg, lon_deg, float(hours[0]) + offset_h)


@dataclass
class AnnotatedTrackWeather:
    """Nearest-time lookup into an ERA5-annotated track CSV. Refuses a
    query more than `max_gap_s` from any annotated row rather than
    extrapolating."""

    rows: list[dict]
    max_gap_s: float = 1800.0

    @classmethod
    def from_csv(cls, path: Path, max_gap_s: float = 1800.0) -> AnnotatedTrackWeather:
        with open(path, newline="") as f:
            rows = [{k: (float(v) if v not in ("", None) else None) for k, v in r.items()}
                    for r in csv.DictReader(f)]
        rows.sort(key=lambda r: r["t_epoch_s"])
        return cls(rows=rows, max_gap_s=max_gap_s)

    def sample(self, lat_deg: float, lon_deg: float, t_epoch_s: float) -> WeatherSample:
        times = [r["t_epoch_s"] for r in self.rows]
        i = int(np.searchsorted(times, t_epoch_s))
        best = min((j for j in (i - 1, i) if 0 <= j < len(self.rows)),
                   key=lambda j: abs(times[j] - t_epoch_s))
        r = self.rows[best]
        if abs(r["t_epoch_s"] - t_epoch_s) > self.max_gap_s:
            raise ValueError(f"no annotated track row within {self.max_gap_s}s of {t_epoch_s}")
        missing = [k for k in ("hs_m", "period_peak_s", "wave_from_deg") if r.get(k) is None]
        if missing:
            raise ValueError(f"annotated row at t={r['t_epoch_s']} lacks {missing}")
        return WeatherSample(
            hs_m=r["hs_m"],
            period_peak_s=r["period_peak_s"],
            period_mean_s=r.get("period_mean_s") or r["period_peak_s"],
            wave_from_deg=r["wave_from_deg"],
            wind_u_ms=r.get("wind_u_ms") or 0.0,
            wind_v_ms=r.get("wind_v_ms") or 0.0,
            current_u_ms=0.0,
            current_v_ms=0.0,
        )


class _CalmGeometryWeather:
    """Zero-everything stand-in used only by `plan_track` -- kinematics
    don't depend on sea state, only on current, which this holds at 0."""

    def sample(self, lat_deg: float, lon_deg: float, t_epoch_s: float) -> WeatherSample:
        return WeatherSample(0.0, 8.0, 8.0, 0.0, 0.0, 0.0, 0.0, 0.0)


@dataclass(frozen=True)
class Destination:
    name: str
    waypoints: tuple[tuple[float, float], ...]  # home -> ... -> site, home included


@dataclass(frozen=True)
class CampaignSpec:
    vessel: ParametricTruthVessel
    destinations: tuple[Destination, ...]
    identifiability: Identifiability = "poor"
    weeks: int = 8
    round_trips_per_day: int = 2
    working_days_per_week: int = 5
    first_departure_hour_utc: float = 6.5
    hours_between_departures: float = 5.0
    start_epoch_s: float = DEFAULT_START_EPOCH_S
    timezone: str = "Europe/London"
    vessel_id: str = "virtual-vessel"
    service_speed_kn: float | None = None  # None -> vessel's own
    varied_speed_fractions: tuple[float, ...] = (0.45, 0.6, 0.75, 0.9, 1.0)
    on_station_minutes: float = 40.0
    push_on_at_station: bool = False
    accel_ms2: float = 0.15
    sample_interval_s: float = 60.0
    cleaning_days: tuple[int, ...] = (35,)
    initial_days_since_clean: float = 20.0
    displacement_ratio_range: tuple[float, float] = (0.88, 1.04)
    trim_std_m: float = 0.15
    seed: int = 0


@dataclass(frozen=True)
class PassageTruth:
    passage_id: str
    destination: str
    t_start_epoch_s: float
    t_end_epoch_s: float
    speed_out_kn: float
    speed_back_kn: float
    active_engines: int
    days_since_clean: float
    displacement_ratio: float
    trim_m: float
    true_fuel_kg: float


@dataclass
class Campaign:
    spec: CampaignSpec
    samples: list[TruthSample]
    passages: list[PassageTruth]
    _by_passage: dict[str, list[TruthSample]] = field(default_factory=dict, repr=False)

    def passage_samples(self, passage_id: str) -> list[TruthSample]:
        if not self._by_passage:
            for s in self.samples:
                self._by_passage.setdefault(s.passage_id, []).append(s)
        return self._by_passage[passage_id]

    def true_mean_fuel(self, passage_id: str, t0_epoch_s: float, t1_epoch_s: float) -> float:
        """Noise-free mean fuel rate over a time window -- what a segment
        prediction is scored against."""
        rows = [s.fuel_kg_per_h for s in self.passage_samples(passage_id)
                if t0_epoch_s - 1e-6 <= s.t_epoch_s <= t1_epoch_s + 1e-6]
        if not rows:
            raise ValueError(f"no truth samples for {passage_id} in [{t0_epoch_s}, {t1_epoch_s}]")
        return float(np.mean(rows))

    def write_ground_truth(self, path: Path) -> None:
        """Ground truth, stored separately from any telemetry export --
        the bake-off scores against this; candidates never read it."""
        v = self.spec.vessel
        payload = {
            "vessel_params": asdict(v.params),
            "richness": asdict(v.richness),
            "richness_level": v.richness.as_level(),
            "identifiability": self.spec.identifiability,
            "vessel_id": self.spec.vessel_id,
            "seed": self.spec.seed,
            "passages": [asdict(p) for p in self.passages],
        }
        Path(path).write_text(json.dumps(payload, indent=2))


def _route(waypoints: tuple[tuple[float, float], ...], ref_lat: float):
    pts = [LatLon(*w) for w in waypoints]
    legs = [(a, b, distance_m(a, b, ref_lat), bearing_deg(a, b, ref_lat))
            for a, b in zip(pts, pts[1:])]
    return legs


def _position(legs, s_m: float) -> tuple[LatLon, float, int]:
    """Point at along-track distance `s_m`, its leg's bearing, leg index."""
    for i, (a, b, d, brg) in enumerate(legs):
        if s_m <= d or i == len(legs) - 1:
            f = min(1.0, max(0.0, s_m / d)) if d > 0 else 1.0
            return LatLon(a.lat_deg + (b.lat_deg - a.lat_deg) * f,
                          a.lon_deg + (b.lon_deg - a.lon_deg) * f), brg, i
        s_m -= d
    raise AssertionError("unreachable")


@dataclass
class _VoyageState:
    days_since_clean: float
    displacement_ratio: float
    trim_m: float
    active_engines: int


class _Stepper:
    def __init__(self, spec: CampaignSpec, weather: WeatherSource, geography=None) -> None:
        self.spec = spec
        self.vessel = spec.vessel
        self.weather = weather
        self.geography = geography
        self.dt = spec.sample_interval_s
        self.ref_lat = spec.destinations[0].waypoints[0][0]
        self.out: list[TruthSample] = []
        self.fuel_kg = 0.0
        self.tz = ZoneInfo(spec.timezone)

    def _emit(self, t, pid, phase, pos, heading, cog, stw_ms, sog_ms, accel, st, extra_kw=0.0):
        if self.geography is not None and not self.geography.is_navigable(pos.lat_deg,
                                                                           pos.lon_deg):
            raise ValueError(f"{pid}: logged position {pos} is not navigable")
        w = self.weather.sample(pos.lat_deg, pos.lon_deg, t)
        if any(math.isnan(x) for x in (w.hs_m, w.period_peak_s, w.wave_from_deg)):
            raise ValueError(
                f"{pid}: weather is missing at {pos} (t={t}) -- keep routes inside the "
                "fields' covered water; SYN1 never invents a sea state"
            )
        local = datetime.fromtimestamp(t, tz=self.tz)
        hour = local.hour + local.minute / 60.0
        res = self.vessel.evaluate(OperatingPoint(
            v_ms=stw_ms, heading_deg=heading, weather=w, active_engines=st.active_engines,
            accel_ms2=accel, days_since_clean=st.days_since_clean,
            displacement_ratio=st.displacement_ratio, trim_m=st.trim_m, hour_of_day=hour,
            extra_propulsion_kw=extra_kw,
        ))
        self.fuel_kg += res.fuel_kg_per_h * self.dt / 3600.0
        self.out.append(TruthSample(
            t_epoch_s=t, passage_id=pid, phase=phase, lat_deg=pos.lat_deg, lon_deg=pos.lon_deg,
            heading_deg=heading % 360.0, cog_deg=cog % 360.0, stw_kn=ms_to_kn(stw_ms),
            sog_kn=ms_to_kn(sog_ms), accel_ms2=accel, active_engines=st.active_engines,
            engine_rpm=res.engine_rpm, fuel_kg_per_h=res.fuel_kg_per_h,
            hotel_fuel_kg_per_h=res.hotel_fuel_kg_per_h, power_kw=res.power_kw, hs_m=w.hs_m,
            period_peak_s=w.period_peak_s, period_mean_s=w.period_mean_s,
            wave_from_deg=w.wave_from_deg, wind_u_ms=w.wind_u_ms, wind_v_ms=w.wind_v_ms,
            days_since_clean=st.days_since_clean, displacement_ratio=st.displacement_ratio,
            trim_m=st.trim_m,
        ))

    def leg(self, t: float, pid: str, waypoints, cruise_kn: float, st: _VoyageState) -> float:
        """Accelerate from rest, cruise, decelerate to rest along the
        polyline. Returns the time at arrival."""
        legs = _route(waypoints, self.ref_lat)
        total = sum(d for _, _, d, _ in legs)
        a = self.spec.accel_ms2
        cruise = kn_to_ms(cruise_kn)
        v, s = 0.0, 0.0
        prev_leg = 0
        while s < total - 1.0:
            remaining = total - s
            if v**2 / (2 * a) >= remaining:
                target, phase = max(0.3, v - a * self.dt), "decel"
            elif v < cruise:
                target, phase = min(cruise, v + a * self.dt), "accel"
            else:
                target, phase = cruise, "transit"
            accel = (target - v) / self.dt
            v = target
            pos, brg, leg_i = _position(legs, s)
            if leg_i != prev_leg:
                phase, prev_leg = "turn", leg_i
            w = self.weather.sample(pos.lat_deg, pos.lon_deg, t)
            try:
                heading = resolve_course_to_steer_deg(v, brg, w.current_u_ms, w.current_v_ms)
                sog = resolve_ground_speed_ms(v, brg, w.current_u_ms, w.current_v_ms)
            except ValueError:  # current exceeds STW at very low speed: crab, don't hold track
                heading, sog = brg, max(0.0, v)
            self._emit(t, pid, phase, pos, heading, brg, v, sog, accel, st)
            s += max(sog, 0.05) * self.dt
            t += self.dt
        return t

    def on_station(self, t: float, pid: str, pos: LatLon, st: _VoyageState,
                   rng: np.random.Generator) -> float:
        n = int(self.spec.on_station_minutes * 60 / self.dt)
        heading = float(rng.uniform(0, 360))
        p = self.vessel.params
        push = self.spec.push_on_at_station
        for _ in range(n):
            heading += float(rng.normal(0, 1.5 if push else 8.0))
            stw = 0.2 if push else 0.3
            extra = 0.12 * p.mcr_kw * st.active_engines if push else 0.0
            self._emit(t, pid, "on_station", pos, heading, heading, stw, stw, 0.0, st, extra)
            t += self.dt
        return t


def _speeds_for(spec: CampaignSpec, rng: np.random.Generator) -> tuple[float, float]:
    p = spec.vessel.params
    service = spec.service_speed_kn or p.service_speed_kn
    if spec.identifiability == "poor":
        return service, service
    fractions = spec.varied_speed_fractions
    return (float(p.max_speed_kn * rng.choice(fractions)),
            float(p.max_speed_kn * rng.choice(fractions)))


def generate_campaign(
    spec: CampaignSpec, weather: WeatherSource, *, geography=None
) -> Campaign:
    """Deterministic for a given `spec.seed` and weather."""
    rng = np.random.default_rng(spec.seed)
    stepper = _Stepper(spec, weather, geography)
    passages: list[PassageTruth] = []
    last_clean = -spec.initial_days_since_clean
    n_engines = spec.vessel.params.n_engines
    t_free = -math.inf  # a long passage pushes the next departure back, never overlaps it
    for day in range(spec.weeks * 7):
        if day in spec.cleaning_days:
            last_clean = day
        if day % 7 >= spec.working_days_per_week:
            continue
        for k in range(spec.round_trips_per_day):
            if spec.identifiability == "poor":
                dest = spec.destinations[0]
                engines = n_engines
            else:
                dest = spec.destinations[int(rng.integers(len(spec.destinations)))]
                engines = int(rng.integers(1, n_engines + 1))
            out_kn, back_kn = _speeds_for(spec, rng)
            st = _VoyageState(
                days_since_clean=float(day - last_clean),
                displacement_ratio=float(rng.uniform(*spec.displacement_ratio_range)),
                trim_m=float(rng.normal(0.0, spec.trim_std_m)),
                active_engines=engines,
            )
            if engines < n_engines:  # don't ask one engine for more than ~95% MCR
                out_kn, back_kn = (_cap_speed(spec, s, engines, st) for s in (out_kn, back_kn))
            pid = f"{spec.vessel_id}-d{day:03d}-r{k}"
            t0 = spec.start_epoch_s + day * 86400.0 + 3600.0 * (
                spec.first_departure_hour_utc + k * spec.hours_between_departures
            )
            if t0 < t_free:
                continue  # previous passage still underway: skip this slot
            stepper.fuel_kg = 0.0
            t = stepper.leg(t0, pid, dest.waypoints, out_kn, st)
            site = LatLon(*dest.waypoints[-1])
            t = stepper.on_station(t, pid, site, st, rng)
            t = stepper.leg(t, pid, tuple(reversed(dest.waypoints)), back_kn, st)
            t_free = t + 3600.0
            passages.append(PassageTruth(
                passage_id=pid, destination=dest.name, t_start_epoch_s=t0, t_end_epoch_s=t,
                speed_out_kn=out_kn, speed_back_kn=back_kn, active_engines=engines,
                days_since_clean=st.days_since_clean, displacement_ratio=st.displacement_ratio,
                trim_m=st.trim_m, true_fuel_kg=stepper.fuel_kg,
            ))
    return Campaign(spec=spec, samples=stepper.out, passages=passages)


def _cap_speed(spec: CampaignSpec, speed_kn: float, engines: int, st: _VoyageState) -> float:
    calm = WeatherSample(0.0, 8.0, 8.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    v = spec.vessel
    while speed_kn > 4.0:
        load = v.evaluate(OperatingPoint(
            kn_to_ms(speed_kn), 0.0, calm, engines, days_since_clean=st.days_since_clean,
            displacement_ratio=st.displacement_ratio, trim_m=st.trim_m,
        )).per_engine_load_fraction[0]
        if load <= 0.95:
            return speed_kn
        speed_kn -= 0.5
    return speed_kn


def plan_track(spec: CampaignSpec) -> Campaign:
    """The campaign's kinematics only (calm stand-in weather) -- what
    `write_track_csv` exports for ERA5 annotation."""
    return generate_campaign(spec, _CalmGeometryWeather())


def write_track_csv(path: Path, campaign: Campaign) -> int:
    """`core.track.TRACK_CSV_COLUMNS` with environment blank -- the input
    `ingest/fetch_era5_track.py` annotates."""
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(TRACK_CSV_COLUMNS)
        for s in campaign.samples:
            w.writerow([f"{s.t_epoch_s:.1f}", f"{s.lat_deg:.6f}", f"{s.lon_deg:.6f}"]
                       + [""] * (len(TRACK_CSV_COLUMNS) - 3))
    return len(campaign.samples)


# ---------------------------------------------------------------------------
# Campaign presets on real geography. Waypoints are open-water and were
# checked against the packs' RealGeography (tests/test_synth_voyage.py
# re-checks them).
# ---------------------------------------------------------------------------

PLYMOUTH_SOUND = (50.3467, -4.15)  # uk_sw pack default_origin
_SOUND_EXIT = (50.325, -4.16)

# Wind-farm-shaped offshore sites south of Plymouth (illustrative
# positions in real, deep, open water -- not real wind farms).
UK_CTV_DESTINATIONS = (
    Destination("site_south", (PLYMOUTH_SOUND, _SOUND_EXIT, (50.15, -4.15))),
    Destination("site_southwest", (PLYMOUTH_SOUND, _SOUND_EXIT, (50.12, -4.35))),
    Destination("site_southeast", (PLYMOUTH_SOUND, _SOUND_EXIT, (50.18, -3.95))),
    Destination("site_west", (PLYMOUTH_SOUND, _SOUND_EXIT, (50.10, -4.55))),
)

UK_WEATHER_NPZ = "data/region_packs/uk_sw/weather_uk_sw.npz"
MED_WEATHER_NPZ = "data/weather/ecmwf_western_med.npz"

# Open-water Ligurian-Sea hops out of Antibes (straight lines checked
# against the med pack's RealGeography; the Bonifacio approach is left
# out deliberately -- its scattered islets need the optimiser's lateral
# offsets, not a fixed polyline, see CLAUDE.md's Bonifacio gotcha).
_ANTIBES = (43.55, 7.17)
MED_DESTINATIONS = (
    Destination("corsica_west", (_ANTIBES, (42.50, 8.25))),
    Destination("ligurian_offshore", (_ANTIBES, (43.10, 8.50))),
    Destination("golfe_offshore", (_ANTIBES, (42.90, 7.60))),
)


def ctv_campaign_spec(vessel: ParametricTruthVessel, **overrides) -> CampaignSpec:
    """Green Storm-shaped: two Plymouth -> offshore-site round trips per
    working day."""
    defaults = dict(vessel=vessel, destinations=UK_CTV_DESTINATIONS,
                    vessel_id="virtual-green-storm")
    defaults.update(overrides)
    return CampaignSpec(**defaults)


def med_campaign_spec(vessel: ParametricTruthVessel, **overrides) -> CampaignSpec:
    """Superyacht-shaped: one passage every other day, longer hops."""
    defaults = dict(
        vessel=vessel, destinations=MED_DESTINATIONS, vessel_id="virtual-superyacht",
        round_trips_per_day=1, working_days_per_week=3, first_departure_hour_utc=5.0,
        on_station_minutes=60.0, timezone="Europe/Paris", accel_ms2=0.05,
        displacement_ratio_range=(0.92, 1.02), varied_speed_fractions=(0.4, 0.55, 0.7, 0.85),
    )
    defaults.update(overrides)
    return CampaignSpec(**defaults)


def load_forecast_weather(paths: list[str], start_epoch_s: float) -> ForecastFieldWeather:
    return ForecastFieldWeather([GriddedWeatherField.from_npz(p) for p in paths], start_epoch_s)

