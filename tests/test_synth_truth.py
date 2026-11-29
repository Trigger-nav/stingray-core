"""SYN1 Part 1 -- truth-model layer. The Level-0 degeneracy check is the
one place SYN1 tests import `core.twin`: from the outside, to confirm the
independent implementation lands on the same family, never as a
dependency of the truth model itself."""

from __future__ import annotations

import itertools
import math

import pytest

from core.twin import VesselTwin
from core.units import kn_to_ms
from core.weather import WeatherSample
from synth.truth import (
    VESSEL_CLASSES,
    OperatingPoint,
    PlaningTruthVessel,
    Richness,
    SemiPlaningTruthVessel,
)

KNOBS = (
    "hull_regime", "fouling_drift", "displacement_trim", "directional_seas",
    "engine_transients", "hotel_load", "sfoc_curvature",
)


def _weather(hs=0.5, tp=8.0, wave_from=200.0, wind_u=3.0, wind_v=-2.0):
    return WeatherSample(hs, tp, tp, wave_from, wind_u, wind_v, 0.0, 0.0)


@pytest.mark.parametrize("vessel_class", sorted(VESSEL_CLASSES))
def test_level0_is_the_parametric_family_for_every_vessel_class(vessel_class):
    vessel = VESSEL_CLASSES[vessel_class]()
    twin = VesselTwin(vessel.level0_spec())
    for kn, hs, tp, wave_from, heading, engines in itertools.product(
        (0, 3, 8, 14, 20, 27, 35), (0, 0.5, 2), (4, 8, 12), (0, 90, 200), (10, 180), (1, 2)
    ):
        w = _weather(hs, tp, wave_from)
        # Richness-state inputs set to non-nominal values on purpose: at
        # Level 0 they must have no effect at all.
        op = OperatingPoint(kn_to_ms(kn), heading, w, engines, accel_ms2=0.3,
                            days_since_clean=60, displacement_ratio=1.1, trim_m=0.4,
                            hour_of_day=3.0)
        truth = vessel.evaluate(op).fuel_kg_per_h
        family = twin.fuel_rate(v_ms=kn_to_ms(kn), weather=w, heading_deg=heading,
                                active_engines=engines).fuel_kg_per_h
        assert truth == pytest.approx(family, rel=1e-12)


@pytest.mark.parametrize("knob", KNOBS)
def test_each_knob_changes_fuel_and_only_when_switched_on(knob):
    base = SemiPlaningTruthVessel()
    on = base.with_richness(Richness(**{knob: True}))
    op = OperatingPoint(kn_to_ms(18.0), 30.0, _weather(), 2, accel_ms2=0.2,
                        days_since_clean=40, displacement_ratio=1.03, trim_m=0.3,
                        hour_of_day=20.0)
    assert on.evaluate(op).fuel_kg_per_h != pytest.approx(base.evaluate(op).fuel_kg_per_h,
                                                          rel=1e-4)


def test_levels_are_nested_presets():
    assert Richness.level(0) == Richness()
    assert not any(getattr(Richness.level(0), k) for k in KNOBS)
    assert all(getattr(Richness.level(2), k) for k in KNOBS)
    l1 = Richness.level(1)
    assert all(getattr(Richness.level(2), k) for k in KNOBS if getattr(l1, k))
    assert Richness.level(1).as_level() == 1
    assert Richness(fouling_drift=True).as_level() is None
    with pytest.raises(ValueError):
        Richness.level(3)


@pytest.mark.parametrize("make", [SemiPlaningTruthVessel, PlaningTruthVessel])
def test_hull_regime_is_a_shape_the_family_cannot_express(make):
    """Truth/family calm-power ratio rises through the hump then falls
    below 1 once planing: non-monotone in speed. The family's own
    steepening term only ever multiplies by a monotone-increasing factor,
    so no refit of it can follow this ratio."""
    family = make()
    regime = family.with_richness(Richness(hull_regime=True))
    p = family.params
    calm = _weather(hs=0.0)
    speeds = [p.max_speed_kn * f for f in (0.15, 0.3, 0.45, 0.6, 0.8, 1.0)]
    ratios = [
        regime.calm_power_kw(OperatingPoint(kn_to_ms(s), 0, calm, 2))
        / family.calm_power_kw(OperatingPoint(kn_to_ms(s), 0, calm, 2))
        for s in speeds
    ]
    peak = max(range(len(ratios)), key=ratios.__getitem__)
    assert 0 < peak < len(ratios) - 1
    assert ratios[peak] > 1.2
    assert ratios[-1] < 0.9


def test_fouling_resets_with_cleaning_and_hits_low_speed_harder():
    v = SemiPlaningTruthVessel(Richness(fouling_drift=True))
    calm = _weather(hs=0.0)

    def growth(kn):
        clean = v.calm_power_kw(OperatingPoint(kn_to_ms(kn), 0, calm, 2, days_since_clean=0))
        fouled = v.calm_power_kw(OperatingPoint(kn_to_ms(kn), 0, calm, 2, days_since_clean=60))
        return fouled / clean - 1

    assert growth(8.0) > growth(25.0) > 0


def test_service_speed_is_within_engine_rating_and_fuel_is_plausible():
    for make in VESSEL_CLASSES.values():
        for level in (0, 1, 2):
            v = make(Richness.level(level))
            p = v.params
            out = v.evaluate(OperatingPoint(kn_to_ms(p.service_speed_kn), 0, _weather(0.3), 2))
            assert 0.2 < out.per_engine_load_fraction[0] < 1.0
            assert p.idle_rpm < out.engine_rpm < p.rated_rpm
            assert out.hotel_fuel_kg_per_h > 0
            assert math.isfinite(out.fuel_kg_per_h) and out.fuel_kg_per_h > 0


def test_prior_spec_is_deliberately_off_truth():
    v = SemiPlaningTruthVessel()
    truth, prior = v.level0_spec(), v.prior_spec()
    assert prior.calm_resistance.linear_coefficient != truth.calm_resistance.linear_coefficient
    assert prior.engines[0].sfoc_base_g_per_kwh != truth.engines[0].sfoc_base_g_per_kwh
    assert prior.hull == truth.hull


def test_active_engines_out_of_range_raises():
    with pytest.raises(ValueError):
        SemiPlaningTruthVessel().evaluate(OperatingPoint(5.0, 0, _weather(), 3))
