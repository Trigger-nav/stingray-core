"""SYN1 Part 2 -- sensor/fault layer and tier writers. The writer tests
parse every file back with the real, unmodified B7 adapter: that's the
contract (synthetic data must pass through adapter code untouched)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from fit.import_adapters import ELogbookAdapter, MonitoringCsvAdapter, NoonReportAdapter
from synth.records import TruthSample
from synth.sensors import (
    SensorConfig,
    observe,
    write_elogbook_csv,
    write_monitoring_csv,
    write_noon_report_csv,
)

T0 = 1809326400.0  # 2027-05-03 00:00 UTC


def _truth(n=600, dt=60.0, fuel=300.0, passage="p1", t0=T0):
    return [
        TruthSample(
            t_epoch_s=t0 + i * dt, passage_id=passage, phase="transit", lat_deg=50.2,
            lon_deg=-4.2, heading_deg=180.0, cog_deg=181.0, stw_kn=20.0, sog_kn=20.5,
            accel_ms2=0.0, active_engines=2, engine_rpm=1830.0, fuel_kg_per_h=fuel,
            hotel_fuel_kg_per_h=6.0, power_kw=1300.0, hs_m=0.4, period_peak_s=8.0,
            period_mean_s=8.0, wave_from_deg=250.0, wind_u_ms=1.0, wind_v_ms=2.0,
            days_since_clean=10.0, displacement_ratio=1.0, trim_m=0.0,
        )
        for i in range(n)
    ]


def test_ideal_sensors_report_truth_exactly():
    truth = _truth(50)
    obs = observe(truth, SensorConfig.ideal(), np.random.default_rng(0))
    assert len(obs) == 50
    for t, o in zip(truth, obs):
        assert o.t_epoch_s == t.t_epoch_s
        assert o.fuel_kg_per_h == pytest.approx(t.fuel_kg_per_h)
        assert o.stw_kn == pytest.approx(t.stw_kn)
        assert o.hs_m == pytest.approx(t.hs_m)


def test_fuel_bias_is_correlated_not_noise():
    """A miscalibrated meter is biased: averaging doesn't remove it."""
    config = replace(SensorConfig.ideal(), fuel_noise_fraction=0.03, fuel_bias_fraction=0.05)
    obs = observe(_truth(2000), config, np.random.default_rng(1))
    mean = np.mean([o.fuel_kg_per_h for o in obs])
    assert mean == pytest.approx(300.0 * 1.05, rel=0.005)


def test_ar1_noise_is_autocorrelated():
    config = replace(SensorConfig.ideal(), fuel_noise_fraction=0.03, fuel_ar1_rho=0.9)
    err = np.array([o.fuel_kg_per_h - 300.0
                    for o in observe(_truth(4000), config, np.random.default_rng(2))])
    lag1 = np.corrcoef(err[:-1], err[1:])[0, 1]
    assert lag1 > 0.8
    assert np.std(err) / 300.0 == pytest.approx(0.03, rel=0.15)


def test_quantisation_and_dropouts_and_holes():
    config = replace(SensorConfig.ideal(), fuel_quantum_kg_per_h=5.0, rpm_quantum=25.0,
                     row_dropout_probability=0.1, fuel_dropout_probability=0.1,
                     reboot_holes_per_day=20.0, reboot_hole_mean_min=15.0)
    truth = _truth(1440, fuel=301.7)  # one day
    obs = observe(truth, config, np.random.default_rng(3))
    assert len(obs) < 0.85 * len(truth)
    fuels = [o.fuel_kg_per_h for o in obs if o.fuel_kg_per_h is not None]
    assert all(f % 5.0 == pytest.approx(0.0, abs=1e-9) for f in fuels)
    assert any(o.fuel_kg_per_h is None for o in obs)
    assert all(o.engine_rpm % 25.0 == pytest.approx(0.0, abs=1e-9) for o in obs)
    gaps = np.diff([o.t_epoch_s for o in obs])
    assert gaps.max() > 10 * 60  # at least one reboot hole


def test_changing_one_setting_does_not_reshuffle_other_noise():
    truth = _truth(200)
    base = replace(SensorConfig.ideal(), fuel_noise_fraction=0.03)
    a = observe(truth, base, np.random.default_rng(4))
    b = observe(truth, replace(base, fuel_quantum_kg_per_h=0.001), np.random.default_rng(4))
    assert [o.fuel_kg_per_h for o in a] == pytest.approx([o.fuel_kg_per_h for o in b], abs=0.001)


def test_monitoring_csv_parses_through_unmodified_adapter(tmp_path):
    config = replace(SensorConfig.ideal(), fuel_dropout_probability=0.2)
    obs = observe(_truth(100), config, np.random.default_rng(5))
    path = tmp_path / "p1.csv"
    n = write_monitoring_csv(path, obs)
    rows = MonitoringCsvAdapter().parse(path, vessel_id="v", passage_id="p1")
    # Rows missing a required field are omitted, not written blank.
    assert len(rows) == n == sum(o.fuel_kg_per_h is not None for o in obs)
    assert rows[0].t_epoch_s == pytest.approx(obs[0].t_epoch_s, abs=1e-3)
    assert rows[0].stw_kn == pytest.approx(20.0, abs=1e-3)
    assert rows[0].hs_m == pytest.approx(0.4, abs=1e-3)


def test_elogbook_csv_round_trips_local_time_and_litres(tmp_path):
    obs = observe(_truth(30), SensorConfig.ideal(), np.random.default_rng(6))
    path = tmp_path / "p1.csv"
    write_elogbook_csv(path, obs, tz="Europe/London", fuel_density_kg_per_l=0.85)
    rows = ELogbookAdapter().parse(path, vessel_id="v", passage_id="p1")
    assert len(rows) == 30
    assert rows[0].t_epoch_s == pytest.approx(T0, abs=1.0)  # BST local -> UTC recovered
    assert rows[0].stw_kn is None and rows[0].sog_kn == pytest.approx(20.5, abs=1e-3)
    # The adapter's own fixed density converts back: equal densities -> exact.
    assert rows[0].fuel_kg_per_h == pytest.approx(300.0, rel=1e-4)


def test_noon_report_aggregates_days_and_rounds_tank_dips(tmp_path):
    # Two 10h underway blocks on consecutive days.
    truth = _truth(600, fuel=200.0, t0=T0 + 6 * 3600) + _truth(
        600, fuel=200.0, passage="p2", t0=T0 + 30 * 3600
    )
    path = tmp_path / "noon.csv"
    n = write_noon_report_csv(path, truth, tz="Europe/London")
    rows = NoonReportAdapter().parse(path, vessel_id="v", passage_id="campaign")
    assert n == len(rows) >= 2
    assert all(r.is_low_frequency for r in rows)
    for r in rows:
        assert r.sog_kn == pytest.approx(20.5, rel=0.02)
        assert r.fuel_kg_per_h == pytest.approx(200.0, rel=0.1)  # 50kg dip rounding
