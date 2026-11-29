"""Row types shared by `synth.voyage` (which produces true state) and
`synth.sensors` (which turns it into what instruments report) -- kept in
their own module so neither of those depends on the other.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

# Same names as `capture.telemetry.SensorTier` (not imported: synth.sensors
# stays core-only), plus the noon-report tier B7 imports separately.
SensorTier = Literal["full_integration", "nmea_engine_fuel_rate", "nmea_manual_fuel"]

Phase = Literal["accel", "transit", "decel", "turn", "on_station"]


@dataclass(frozen=True)
class TruthSample:
    """One instant of the true voyage. Everything here is ground truth --
    scoring reads it, the pipelines under test never see it directly."""

    t_epoch_s: float
    passage_id: str
    phase: Phase
    lat_deg: float
    lon_deg: float
    heading_deg: float
    cog_deg: float
    stw_kn: float
    sog_kn: float
    accel_ms2: float
    active_engines: int
    engine_rpm: float
    fuel_kg_per_h: float
    hotel_fuel_kg_per_h: float
    power_kw: float
    hs_m: float
    period_peak_s: float
    period_mean_s: float
    wave_from_deg: float
    wind_u_ms: float
    wind_v_ms: float
    days_since_clean: float
    displacement_ratio: float
    trim_m: float


@dataclass(frozen=True)
class ObservedSample:
    """What the instruments (and the weather annotation) report for one
    `TruthSample`. `None` = that channel didn't report this instant. Sea
    state is never *measured* on these vessels -- it's the weather
    annotation (forecast/reanalysis at the logged position), carried with
    its own optional error."""

    t_epoch_s: float
    passage_id: str
    lat_deg: float | None
    lon_deg: float | None
    heading_deg: float | None
    cog_deg: float | None
    stw_kn: float | None
    sog_kn: float | None
    active_engines: int | None
    engine_rpm: float | None
    fuel_kg_per_h: float | None
    hs_m: float | None
    period_peak_s: float | None
    wave_from_deg: float | None
