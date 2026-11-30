"""Truth-model layer (ticket SYN1 Part 1) -- the "real vessel" every
bake-off candidate is scored against, deliberately richer than every
candidate's assumed form.

**Never calls `core.twin`.** Everything below is an independent
implementation (`docs/plans/ticket-SYN1.md` Sec 2's critical design
rule). At `Richness.level(0)` it degenerates to the *same functional
family* `core.twin`/`fit/` assume -- and `tests/test_synth_truth.py`
checks that numerically against `core.twin` from the outside -- but it
gets there by its own arithmetic, so a later edit to `core.twin` can't
silently change what "truth" means.

Richness knobs (each independently switchable so datasets can isolate
one effect at a time; `Richness.level(n)` gives the three graded
presets the benchmark uses):

- `hull_regime` -- a Froude-dependent hump/planing-relief factor on calm
  power. Not one of the plan's six named knobs: gated as a seventh so
  that Level 0 really is "the parametric family" for *every* vessel
  class, the semi-planing/planing ones included (the plan's Level-0
  claim would otherwise only hold for the displacement hull).
- `fouling_drift` -- slow growth with days since last cleaning, hitting
  the frictional share of resistance (larger at low Froude number), so
  the residual it leaves is speed-structured, not a flat scale.
- `displacement_trim` -- `(displacement ratio)^(2/3)` wetted-surface
  scaling and a quadratic penalty around a speed-dependent optimum trim.
- `directional_seas` -- wind-sea and swell treated as separate
  components with their own directions, angular kernels and a
  ship-length (lambda/L) period response, plus apparent-wind drag. The
  family has one relative-angle kernel, a fixed period response and no
  wind term at all.
- `engine_transients` -- acceleration power (kinetic-energy rate incl.
  added mass) and a transient combustion-efficiency penalty.
- `hotel_load` -- diurnal hotel demand, quantised to genset staging.
- `sfoc_curvature` -- cubic + low-load SFOC rise and per-engine idle burn
  beyond the family's symmetric quadratic.

**Wave-direction convention: 180 = head seas, 0 = following seas.** The
encounter angle is measured between the heading and the direction the
waves travel *toward*. Heading 000 into waves from 000 gives 180 (head
seas); waves from astern give 0. Every angular kernel below rises toward
180, including the `directional_seas` ones, so head seas are always the
high-resistance case. This matches `core.twin.encounter_angle_deg` as
fixed by ticket T1. SYN1 originally reproduced the inverted demo
convention so Level 0 would still equal the family. T1 flipped both
together, and `tests/test_synth_truth.py`'s 1e-12 Level-0 equality is
the guard that the two stay in lockstep.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Protocol

from core.vessel_spec import (
    AddedResistanceCoefficients,
    CalmResistanceCurve,
    ComfortCoefficients,
    EngineSpec,
    HullParticulars,
    VesselSpec,
    WearPolicy,
)
from core.weather import WeatherSample

G = 9.81
RHO_SEAWATER_KG_M3 = 1025.0
RHO_AIR_KG_M3 = 1.225


@dataclass(frozen=True)
class Richness:
    hull_regime: bool = False
    fouling_drift: bool = False
    displacement_trim: bool = False
    directional_seas: bool = False
    engine_transients: bool = False
    hotel_load: bool = False
    sfoc_curvature: bool = False

    @classmethod
    def level(cls, n: int) -> Richness:
        """0: the parametric family (self-check). 1: the effects every
        real hull has on any campaign -- regime, fouling, loading, hotel.
        2: everything."""
        if n == 0:
            return cls()
        if n == 1:
            return cls(
                hull_regime=True, fouling_drift=True, displacement_trim=True, hotel_load=True
            )
        if n == 2:
            return cls(
                hull_regime=True,
                fouling_drift=True,
                displacement_trim=True,
                directional_seas=True,
                engine_transients=True,
                hotel_load=True,
                sfoc_curvature=True,
            )
        raise ValueError(f"richness level must be 0, 1 or 2, got {n}")

    def as_level(self) -> int | None:
        for n in (0, 1, 2):
            if self == Richness.level(n):
                return n
        return None


@dataclass(frozen=True)
class TruthParams:
    """Ground-truth parameters. The first block is the parametric
    family's own parameter set (names mirror `core.vessel_spec` so
    `level0_spec` is a field copy); everything after it only matters
    with the matching richness knob on."""

    name: str
    length_wl_m: float
    beam_wl_m: float
    draft_m: float
    block_coefficient: float
    # -- parametric family (Level 0) --
    linear_coefficient: float
    cubic_coefficient: float
    steepening_coefficient: float
    steepening_exponent: float
    hull_speed_froude: float
    aw_scale: float
    aw_period_reference_s: float
    aw_head_factor: float
    aw_following_factor: float
    n_engines: int
    mcr_kw: float
    sfoc_base_g_per_kwh: float
    sfoc_min_load_fraction: float
    sfoc_curvature: float
    hotel_load_fuel_kg_per_h: float
    fuel_density_kg_per_l: float
    idle_rpm: float
    rated_rpm: float
    service_speed_kn: float
    max_speed_kn: float
    # -- hull_regime --
    hump_froude: float = 0.5
    hump_amplitude: float = 0.0
    hump_width: float = 0.1
    planing_froude: float = 1.0
    planing_relief: float = 0.0
    planing_width: float = 0.1
    # -- fouling_drift -- (fractional frictional-resistance growth per day)
    fouling_rate_per_day: float = 0.004
    # -- displacement_trim --
    trim_penalty_per_m2: float = 0.08
    optimal_trim_per_froude_m: float = 0.6
    # -- directional_seas --
    swell_kernel_exponent: float = 2.6
    wind_sea_kernel_exponent: float = 0.9
    resonance_lambda_over_l: float = 1.1
    windage_area_m2: float = 100.0
    wind_drag_coefficient: float = 0.8
    # -- engine_transients --
    added_mass_fraction: float = 0.1
    transient_sfoc_penalty_per_ms2: float = 0.6
    # -- hotel_load --
    hotel_diurnal_amplitude: float = 0.35
    genset_step_kg_per_h: float = 0.0  # 0 => derive as hotel/3
    # -- sfoc_curvature --
    sfoc_cubic: float = 3.0
    sfoc_low_load_rise_g_per_kwh: float = 6.0
    idle_fuel_kg_per_h_per_engine: float = 0.0  # 0 => derive as 0.5% MCR at base SFOC

    @property
    def displacement_t(self) -> float:
        return (
            RHO_SEAWATER_KG_M3
            * self.block_coefficient
            * self.length_wl_m
            * self.beam_wl_m
            * self.draft_m
            / 1000.0
        )


@dataclass(frozen=True)
class OperatingPoint:
    """Everything the truth model's fuel depends on at one instant.
    `days_since_clean`/`displacement_ratio`/`trim_m`/`hour_of_day` are
    voyage-generator state -- invisible to a Level-0 truth and to the
    fit, which is exactly what makes them richness."""

    v_ms: float
    heading_deg: float
    weather: WeatherSample
    active_engines: int
    accel_ms2: float = 0.0
    days_since_clean: float = 0.0
    displacement_ratio: float = 1.0
    trim_m: float = 0.0
    hour_of_day: float = 12.0
    extra_propulsion_kw: float = 0.0  # e.g. CTV pushing on a turbine at ~zero STW


@dataclass(frozen=True)
class TruthOutput:
    fuel_kg_per_h: float
    propulsion_fuel_kg_per_h: float
    hotel_fuel_kg_per_h: float
    power_kw: float
    calm_power_kw: float
    added_power_kw: float
    per_engine_load_fraction: tuple[float, ...]
    engine_rpm: float


class TruthVessel(Protocol):
    params: TruthParams
    richness: Richness

    def evaluate(self, op: OperatingPoint) -> TruthOutput: ...

    def level0_spec(self) -> VesselSpec: ...


# ---------------------------------------------------------------------------
# Own implementation of the parametric family's shapes. Deliberately not
# imported from core.twin -- see module docstring.
# ---------------------------------------------------------------------------


def _family_encounter_deg(heading_deg: float, from_deg: float) -> float:
    """180 = head seas, 0 = following (see module docstring)."""
    return 180.0 - abs(((heading_deg - from_deg) % 360 + 540) % 360 - 180)


def _period_resonance(period_s: float, reference_s: float) -> float:
    r2 = (period_s / reference_s) ** 2
    return r2 / (1 + (r2 - 1) ** 2)


def _froude(v_ms: float, length_m: float) -> float:
    return v_ms / math.sqrt(G * length_m)


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-60.0, min(60.0, x))))


@dataclass(frozen=True)
class ParametricTruthVessel:
    """The one concrete implementation; the three vessel classes below
    are parameter presets of it (the hull regime is data, not code)."""

    params: TruthParams
    richness: Richness = field(default_factory=Richness)

    def with_richness(self, richness: Richness) -> ParametricTruthVessel:
        return replace(self, richness=richness)

    def with_params(self, **changes: float) -> ParametricTruthVessel:
        return replace(self, params=replace(self.params, **changes))

    # -- calm water --------------------------------------------------------

    def _family_calm_kw(self, v_ms: float) -> float:
        p = self.params
        if v_ms <= 0:
            return 0.0
        base = p.linear_coefficient * v_ms**2 + p.cubic_coefficient * v_ms**3
        ratio = _froude(v_ms, p.length_wl_m) / p.hull_speed_froude
        return base * (1.0 + p.steepening_coefficient * ratio**p.steepening_exponent)

    def calm_power_kw(self, op: OperatingPoint) -> float:
        p, r = self.params, self.richness
        power = self._family_calm_kw(op.v_ms)
        if power == 0.0:
            return 0.0
        fn = _froude(op.v_ms, p.length_wl_m)
        if r.hull_regime:
            hump = p.hump_amplitude * math.exp(-(((fn - p.hump_froude) / p.hump_width) ** 2))
            relief = p.planing_relief * _sigmoid((fn - p.planing_froude) / p.planing_width)
            power *= (1.0 + hump) * (1.0 - relief)
        if r.fouling_drift:
            frictional_share = 0.35 + 0.45 * math.exp(-2.5 * fn)
            power *= 1.0 + p.fouling_rate_per_day * max(0.0, op.days_since_clean) * frictional_share
        if r.displacement_trim:
            optimal_trim = p.optimal_trim_per_froude_m * fn
            power *= max(0.05, op.displacement_ratio) ** (2.0 / 3.0)
            power *= 1.0 + p.trim_penalty_per_m2 * (op.trim_m - optimal_trim) ** 2
        return power

    # -- environment ---------------------------------------------------------

    def _family_aw_kw(
        self, v_ms: float, hs_m: float, period_s: float, from_deg: float, heading_deg: float,
        kernel_exponent: float = 1.6, period_factor: float | None = None,
    ) -> float:
        p = self.params
        if hs_m <= 0 or v_ms <= 0:
            return 0.0
        enc_norm = _family_encounter_deg(heading_deg, from_deg) / 180.0
        angle = p.aw_following_factor + (p.aw_head_factor - p.aw_following_factor) * (
            enc_norm**kernel_exponent
        )
        if period_factor is None:
            period_factor = _period_resonance(period_s, p.aw_period_reference_s)
        r_aw_n = (
            p.aw_scale
            * RHO_SEAWATER_KG_M3
            * G
            * hs_m**2
            * (p.beam_wl_m**2 / p.length_wl_m)
            * period_factor
            * angle
        )
        return r_aw_n * v_ms / 1000.0

    def _lambda_resonance(self, period_s: float) -> float:
        """Ship-length resonance: wavelength (deep water, g T^2 / 2pi)
        relative to `resonance_lambda_over_l * L`, same resonance shape
        as the family's but length- rather than period-anchored -- so it
        moves with the hull, which a fixed `period_reference_s` can't."""
        p = self.params
        if period_s <= 0:
            return 0.0
        wavelength = G * period_s**2 / (2 * math.pi)
        x = wavelength / (p.resonance_lambda_over_l * p.length_wl_m)
        return x / (1 + (x - 1) ** 2)

    def added_power_kw(self, op: OperatingPoint) -> float:
        p, w = self.params, op.weather
        if not self.richness.directional_seas:
            return self._family_aw_kw(
                op.v_ms, w.hs_m, w.period_peak_s, w.wave_from_deg, op.heading_deg
            )
        swell_hs, wind_sea_hs = _partition_sea_state(w)
        wind_speed = math.hypot(w.wind_u_ms, w.wind_v_ms)
        wind_from = (
            (math.degrees(math.atan2(w.wind_u_ms, w.wind_v_ms)) + 180.0) % 360.0
            if wind_speed > 0.1
            else w.wave_from_deg
        )
        # Wind-sea period from a fully-developed-sea relation (Tp ~ 3.86
        # sqrt(Hs), Pierson-Moskowitz): a deterministic function of the
        # real partitioned height, not an invented number.
        wind_sea_period = 3.86 * math.sqrt(max(wind_sea_hs, 1e-6))
        power = self._family_aw_kw(
            op.v_ms, swell_hs, w.period_peak_s, w.wave_from_deg, op.heading_deg,
            kernel_exponent=p.swell_kernel_exponent,
            period_factor=self._lambda_resonance(w.period_peak_s),
        )
        power += self._family_aw_kw(
            op.v_ms, wind_sea_hs, wind_sea_period, wind_from, op.heading_deg,
            kernel_exponent=p.wind_sea_kernel_exponent,
            period_factor=self._lambda_resonance(wind_sea_period),
        )
        # Apparent-wind drag along the ship's axis (tailwind can push).
        h = math.radians(op.heading_deg)
        ship_u, ship_v = op.v_ms * math.sin(h), op.v_ms * math.cos(h)
        app_u, app_v = w.wind_u_ms - ship_u, w.wind_v_ms - ship_v
        along = -(app_u * math.sin(h) + app_v * math.cos(h))  # +ve = headwind component
        drag_n = 0.5 * RHO_AIR_KG_M3 * p.wind_drag_coefficient * p.windage_area_m2 * along * abs(
            along
        )
        power += drag_n * op.v_ms / 1000.0
        return power

    # -- engines ------------------------------------------------------------

    def _sfoc(self, load_fraction: float, accel_ms2: float) -> float:
        p, r = self.params, self.richness
        d = load_fraction - p.sfoc_min_load_fraction
        sfoc = p.sfoc_base_g_per_kwh * (1 + p.sfoc_curvature * d**2)
        if r.sfoc_curvature:
            # Asymmetric: SFOC climbs faster below the optimum than above.
            sfoc += p.sfoc_base_g_per_kwh * p.sfoc_cubic * max(0.0, -d) ** 3
            sfoc += p.sfoc_low_load_rise_g_per_kwh / (max(0.0, load_fraction) + 0.08)
        if r.engine_transients and accel_ms2 != 0.0:
            sfoc *= 1 + p.transient_sfoc_penalty_per_ms2 * abs(accel_ms2)
        return sfoc

    def _hotel_kg_per_h(self, op: OperatingPoint) -> float:
        p = self.params
        if not self.richness.hotel_load:
            return p.hotel_load_fuel_kg_per_h
        demand = p.hotel_load_fuel_kg_per_h * (
            1 + p.hotel_diurnal_amplitude * math.cos(2 * math.pi * (op.hour_of_day - 19.0) / 24.0)
        )
        step = p.genset_step_kg_per_h or p.hotel_load_fuel_kg_per_h / 3.0
        # Genset staging: capacity comes online in whole steps, and a
        # lightly-loaded genset burns proportionally more than its share.
        staged = math.ceil(demand / step) * step
        return demand + 0.25 * (staged - demand)

    def evaluate(self, op: OperatingPoint) -> TruthOutput:
        p, r = self.params, self.richness
        if not 1 <= op.active_engines <= p.n_engines:
            raise ValueError(f"active_engines must be between 1 and {p.n_engines}")
        calm = self.calm_power_kw(op)
        added = self.added_power_kw(op)
        power = max(0.0, calm + added) + max(0.0, op.extra_propulsion_kw)
        if r.engine_transients and op.accel_ms2 > 0 and op.v_ms > 0:
            mass_kg = p.displacement_t * 1000.0 * (1 + p.added_mass_fraction)
            power += mass_kg * op.v_ms * op.accel_ms2 / 1000.0
        per_engine = power / op.active_engines
        load = per_engine / p.mcr_kw
        sfoc = self._sfoc(load, op.accel_ms2)
        propulsion = op.active_engines * per_engine * sfoc / 1000.0
        if r.sfoc_curvature:
            idle = (
                p.idle_fuel_kg_per_h_per_engine
                or 0.005 * p.mcr_kw * p.sfoc_base_g_per_kwh / 1000.0
            )
            propulsion += op.active_engines * idle
        hotel = self._hotel_kg_per_h(op)
        rpm = p.idle_rpm + (p.rated_rpm - p.idle_rpm) * min(1.1, max(0.0, load)) ** (1.0 / 3.0)
        return TruthOutput(
            fuel_kg_per_h=propulsion + hotel,
            propulsion_fuel_kg_per_h=propulsion,
            hotel_fuel_kg_per_h=hotel,
            power_kw=power,
            calm_power_kw=calm,
            added_power_kw=added,
            per_engine_load_fraction=tuple([load] * op.active_engines),
            engine_rpm=rpm,
        )

    def level0_spec(self, params: TruthParams | None = None) -> VesselSpec:
        """The parametric family's own `VesselSpec` for these params --
        what `fit/` would recover if the truth were Level 0. Comfort and
        wear are placeholders (`fit/` never reads them); every fuel-
        relevant field is a field copy from `TruthParams`."""
        p = params or self.params
        engine = EngineSpec(
            name="main",
            mcr_kw=p.mcr_kw,
            sfoc_base_g_per_kwh=p.sfoc_base_g_per_kwh,
            sfoc_min_load_fraction=p.sfoc_min_load_fraction,
            sfoc_curvature=p.sfoc_curvature,
        )
        return VesselSpec(
            name=f"{p.name} (SYN1 level-0 equivalent)",
            hull=HullParticulars(
                length_wl_m=p.length_wl_m,
                beam_wl_m=p.beam_wl_m,
                block_coefficient=p.block_coefficient,
                draft_m=p.draft_m,
            ),
            calm_resistance=CalmResistanceCurve(
                linear_coefficient=p.linear_coefficient,
                cubic_coefficient=p.cubic_coefficient,
                steepening_coefficient=p.steepening_coefficient,
                steepening_exponent=p.steepening_exponent,
                hull_speed_froude=p.hull_speed_froude,
            ),
            added_resistance=AddedResistanceCoefficients(
                scale=p.aw_scale,
                period_reference_s=p.aw_period_reference_s,
                head_factor=p.aw_head_factor,
                following_factor=p.aw_following_factor,
            ),
            engines=tuple(replace(engine, name=f"engine_{i}") for i in range(p.n_engines)),
            hotel_load_fuel_kg_per_h=p.hotel_load_fuel_kg_per_h,
            fuel_density_kg_per_l=p.fuel_density_kg_per_l,
            co2_per_kg_fuel=3.15,
            comfort=_PLACEHOLDER_COMFORT,
            wear_policy=_PLACEHOLDER_WEAR,
            min_under_keel_clearance_m=1.0,
            provisional=True,
        )

    def prior_spec(self) -> VesselSpec:
        """A "naval architect's prior" for this hull: the Level-0 spec
        nudged 10-20% off truth in mixed directions (the same discipline
        `tests/test_fit_acceptance.py` applies -- a prior equal to truth
        would make recovery trivially pass). `synth.benchmark` centres
        the fit's priors here, never on truth."""
        p = self.params
        return self.level0_spec(
            replace(
                p,
                linear_coefficient=p.linear_coefficient * 0.87,
                cubic_coefficient=p.cubic_coefficient * 1.15,
                steepening_coefficient=p.steepening_coefficient * 0.85,
                steepening_exponent=p.steepening_exponent * 0.92,
                aw_scale=p.aw_scale * 0.8,
                aw_period_reference_s=p.aw_period_reference_s * 1.1,
                sfoc_base_g_per_kwh=p.sfoc_base_g_per_kwh * 0.94,
                sfoc_min_load_fraction=p.sfoc_min_load_fraction * 1.05,
                sfoc_curvature=p.sfoc_curvature * 0.85,
            )
        )


def _partition_sea_state(w: WeatherSample) -> tuple[float, float]:
    """(swell_hs, wind_sea_hs). Uses the field's own partition when it
    carries one; otherwise splits the real total by peak period (long
    period => swell-dominated), conserving energy (hs^2 adds) so no wave
    height is invented."""
    swell = getattr(w, "swell_hs_m", None)
    wind_sea = getattr(w, "wind_sea_hs_m", None)
    if swell is not None and wind_sea is not None:
        return float(swell), float(wind_sea)
    swell_share = _sigmoid((w.period_peak_s - 8.0) / 1.2)
    return w.hs_m * math.sqrt(swell_share), w.hs_m * math.sqrt(1.0 - swell_share)


_PLACEHOLDER_COMFORT = ComfortCoefficients(
    scale=1.0,
    hs_exponent=1.7,
    beam_base=0.35,
    beam_amplitude=0.91,
    head_bonus=0.25,
    head_bonus_threshold_deg=150.0,
    period_reference_s=6.5,
    speed_base=0.5,
    speed_scale_kn=22.0,
)
_PLACEHOLDER_WEAR = WearPolicy(
    weight_eur_equivalent=9.0,
    max_continuous_load_fraction=1.0,
    slamming_hs_threshold_m=1.8,
    slamming_min_speed_ms=6.69,
    slamming_encounter_angle_deg=140.0,
    load_wear_scale=1.2,
    slam_wear_scale=3.0,
    single_engine_wear_bonus=0.15,
)


# ---------------------------------------------------------------------------
# The three vessel classes (regime ladder: displacement -> semi-planing ->
# planing). Magnitudes are order-of-magnitude, chosen for plausible fuel
# at service speed -- truth for a benchmark, not a claim about any real
# hull.
# ---------------------------------------------------------------------------

DISPLACEMENT_PARAMS = TruthParams(
    # Anchored to data/vessel_specs/mys_50m_default.yaml: every family
    # parameter equals the shipped spec's, so Level 0 *is* that spec.
    name="Displacement superyacht (50m-class)",
    length_wl_m=45.0,
    beam_wl_m=9.0,
    draft_m=2.5,
    block_coefficient=0.52,
    linear_coefficient=5.0,
    cubic_coefficient=1.0,
    steepening_coefficient=1.5,
    steepening_exponent=4.0,
    hull_speed_froude=0.40,
    aw_scale=0.4,
    aw_period_reference_s=7.5,
    aw_head_factor=1.0,
    aw_following_factor=0.25,
    n_engines=2,
    mcr_kw=1350.0,
    sfoc_base_g_per_kwh=195.0,
    sfoc_min_load_fraction=0.75,
    sfoc_curvature=2.0,
    hotel_load_fuel_kg_per_h=36.0,
    fuel_density_kg_per_l=0.85,
    idle_rpm=600.0,
    rated_rpm=2100.0,
    service_speed_kn=12.0,
    max_speed_kn=18.0,
    # Mild second-hump region just past the family's steepening onset.
    hump_froude=0.47,
    hump_amplitude=0.12,
    hump_width=0.05,
    windage_area_m2=120.0,
)

SEMI_PLANING_PARAMS = TruthParams(
    # Green Storm-shaped CTV: ~23m LOA (~21m waterline), twin ~1.1MW
    # high-speed diesels, ~25kn service.
    name="Semi-planing CTV (Green Storm-class)",
    length_wl_m=21.0,
    beam_wl_m=7.5,
    draft_m=1.4,
    block_coefficient=0.45,
    linear_coefficient=1.75,
    cubic_coefficient=0.33,
    steepening_coefficient=0.5,
    steepening_exponent=3.0,
    hull_speed_froude=0.9,
    aw_scale=0.35,
    aw_period_reference_s=5.0,
    aw_head_factor=1.0,
    aw_following_factor=0.25,
    n_engines=2,
    mcr_kw=1100.0,
    sfoc_base_g_per_kwh=210.0,
    sfoc_min_load_fraction=0.8,
    sfoc_curvature=2.5,
    hotel_load_fuel_kg_per_h=6.0,
    fuel_density_kg_per_l=0.85,
    idle_rpm=650.0,
    rated_rpm=2300.0,
    service_speed_kn=25.0,
    max_speed_kn=27.0,
    # Pre-planing hump (~13kn) then planing relief past Fn~0.75 -- the
    # shape the family's monotone steepening term cannot express.
    hump_froude=0.48,
    hump_amplitude=0.6,
    hump_width=0.12,
    planing_froude=0.75,
    planing_relief=0.35,
    planing_width=0.08,
    fouling_rate_per_day=0.005,
    trim_penalty_per_m2=0.25,
    optimal_trim_per_froude_m=0.5,
    windage_area_m2=45.0,
    transient_sfoc_penalty_per_ms2=0.8,
)

PLANING_PARAMS = TruthParams(
    # Chase-boat/patrol-craft-shaped: ~12m, twin ~450kW, ~32kn service.
    name="Planing fast craft (12m-class)",
    length_wl_m=11.0,
    beam_wl_m=3.4,
    draft_m=0.7,
    block_coefficient=0.40,
    linear_coefficient=0.4,
    cubic_coefficient=0.05,
    steepening_coefficient=0.4,
    steepening_exponent=3.0,
    hull_speed_froude=1.7,
    aw_scale=0.5,
    aw_period_reference_s=3.5,
    aw_head_factor=1.0,
    aw_following_factor=0.25,
    n_engines=2,
    mcr_kw=450.0,
    sfoc_base_g_per_kwh=225.0,
    sfoc_min_load_fraction=0.75,
    sfoc_curvature=2.5,
    hotel_load_fuel_kg_per_h=2.0,
    fuel_density_kg_per_l=0.85,
    idle_rpm=700.0,
    rated_rpm=2800.0,
    service_speed_kn=32.0,
    max_speed_kn=38.0,
    hump_froude=0.5,
    hump_amplitude=0.9,
    hump_width=0.15,
    planing_froude=0.95,
    planing_relief=0.45,
    planing_width=0.12,
    fouling_rate_per_day=0.006,
    trim_penalty_per_m2=0.6,
    optimal_trim_per_froude_m=0.25,
    windage_area_m2=8.0,
    transient_sfoc_penalty_per_ms2=1.0,
)


def DisplacementTruthVessel(richness: Richness | None = None) -> ParametricTruthVessel:  # noqa: N802
    return ParametricTruthVessel(DISPLACEMENT_PARAMS, richness or Richness())


def SemiPlaningTruthVessel(richness: Richness | None = None) -> ParametricTruthVessel:  # noqa: N802
    return ParametricTruthVessel(SEMI_PLANING_PARAMS, richness or Richness())


def PlaningTruthVessel(richness: Richness | None = None) -> ParametricTruthVessel:  # noqa: N802
    return ParametricTruthVessel(PLANING_PARAMS, richness or Richness())


VESSEL_CLASSES = {
    "displacement": DisplacementTruthVessel,
    "semi_planing": SemiPlaningTruthVessel,
    "planing": PlaningTruthVessel,
}
