"""SYN1 acceptance criteria 1-3 plus the identifiability evidence and the
benchmark harness's own mechanics. Every dataset here goes truth ->
sensor model -> real export file -> unmodified B7 adapter ->
`rows_to_segments` -> unmodified `fit/` pipeline."""

from __future__ import annotations

import time
from dataclasses import replace

import numpy as np
import pytest

from synth.benchmark import (
    BenchmarkScore,
    DatasetSpec,
    build_campaign,
    ci_suite,
    data_efficiency_curve,
    envelope_error,
    full_suite,
    import_campaign,
    parametric_candidate_for,
    read_manifest,
    residual_correlation,
    residual_correlation_ratio,
    score_candidate,
    wp1_gate_decision,
    write_manifest,
)
from synth.sensors import SensorConfig
from synth.truth import Richness, SemiPlaningTruthVessel
from synth.voyage import (
    UK_WEATHER_NPZ,
    ctv_campaign_spec,
    generate_campaign,
    load_forecast_weather,
)

# tests/test_fit_acceptance.py's tolerances (ticket 0.6), reused verbatim.
MAX_RELATIVE_PREDICTION_ERROR = 0.15
MAX_HOLDOUT_RMSE_FRACTION_OF_MEAN_FUEL = 0.3


def _ctv_run(richness, identifiability="varied", sensor=None, seed=1, weeks=8):
    vessel = SemiPlaningTruthVessel(richness)
    spec = ctv_campaign_spec(vessel, identifiability=identifiability, weeks=weeks, seed=seed)
    campaign = generate_campaign(spec, load_forecast_weather([UK_WEATHER_NPZ],
                                                             spec.start_epoch_s))
    data = import_campaign(campaign, "full_integration", sensor_config=sensor)
    candidate = parametric_candidate_for(vessel)
    return campaign, data, candidate, score_candidate(candidate, campaign, data)


# -- Acceptance 1: Level-0 self-check ---------------------------------------


@pytest.mark.parametrize("vessel_class", ["semi_planing", "displacement"])
def test_level0_self_check_recovers_within_0_6_tolerances(vessel_class):
    """Level 0 is the parametric family, so the incumbent fit must
    recover it to 0.6's own bar -- through the full SYN1 path (real
    weather, flowmeter-tier noise and faults, B7 import), on the
    off-design envelope, not just where the campaign sailed."""
    ds = DatasetSpec(vessel_class, 0, "full_integration", "varied", seed=1)
    campaign = build_campaign(ds)
    data = import_campaign(campaign, ds.tier)
    candidate = parametric_candidate_for(campaign.spec.vessel)
    score = score_candidate(candidate, campaign, data, dataset_id=ds.dataset_id)

    max_err, _ = envelope_error(campaign.spec.vessel, candidate.fitted_spec,
                                days_since_clean=0.0, displacement_ratio=1.0)
    assert max_err < MAX_RELATIVE_PREDICTION_ERROR, f"envelope max rel error {max_err:.3f}"
    mean_fuel = np.mean([s.mean_fuel_kg_per_h for s in data.segments])
    assert score.passage_rmse_vs_observed_kg_per_h < (
        MAX_HOLDOUT_RMSE_FRACTION_OF_MEAN_FUEL * mean_fuel
    )
    # And the fit used the data: it beats its own (deliberately off) prior.
    prior_err, _ = envelope_error(campaign.spec.vessel, campaign.spec.vessel.prior_spec(),
                                  days_since_clean=0.0, displacement_ratio=1.0)
    assert max_err < prior_err


# -- Acceptance 2: richness proof -------------------------------------------


def test_level1_leaves_measurable_residuals_level0_does_not():
    """Ideal sensors isolate truth-model richness: anything the fit
    can't explain is the family's limitation, not noise."""
    _, _, _, l0 = _ctv_run(Richness.level(0), sensor=SensorConfig.ideal())
    _, _, _, l1 = _ctv_run(Richness.level(1), sensor=SensorConfig.ideal())
    assert l0.relative_passage_rmse < 0.005
    assert l1.passage_rmse_kg_per_h > 10 * l0.passage_rmse_kg_per_h
    assert l1.relative_passage_rmse > 0.02


@pytest.mark.parametrize(
    ("knob", "driver"),
    [("fouling_drift", "days_since_clean"), ("displacement_trim", "displacement_ratio")],
)
def test_single_knob_residuals_are_structured_by_their_hidden_driver(knob, driver):
    """Structured, not just bigger: the residual tracks the state the
    family can't see. Negative r: a static refit averages over the
    campaign, so it over-predicts low-driver passages and under-predicts
    high ones."""
    campaign, _, _, score = _ctv_run(Richness(**{knob: True}), sensor=SensorConfig.ideal())
    # Observed r across seeds 1-5: fouling -0.55..-0.74, trim -0.49..-0.66.
    assert residual_correlation(score, campaign, driver) < -0.4


def test_hull_regime_residuals_are_structured_by_speed_band():
    """The hump is non-monotone -- invisible to linear r, plain in which
    speed band a segment falls into."""
    campaign, _, _, score = _ctv_run(Richness(hull_regime=True), sensor=SensorConfig.ideal())
    # Observed across seeds 1-5: |r| <= 0.26, eta^2 0.41..0.71.
    assert abs(residual_correlation(score, campaign, "speed_kn")) < 0.5
    assert residual_correlation_ratio(score) > 0.3


# -- Acceptance 3: full virtual campaign, end-to-end -------------------------


def test_eight_week_realistic_poor_ctv_campaign_end_to_end():
    start = time.monotonic()
    ds = DatasetSpec("semi_planing", 1, "full_integration", "poor", weeks=8, seed=1)
    campaign = build_campaign(ds)
    data = import_campaign(campaign, ds.tier)
    candidate = parametric_candidate_for(campaign.spec.vessel)
    score = score_candidate(candidate, campaign, data, dataset_id=ds.dataset_id)
    elapsed = time.monotonic() - start

    assert len(campaign.passages) == 80
    assert score.n_holdout_passages == 20 and score.n_train_passages == 60
    assert {s.vessel_id for s in data.segments} == {campaign.spec.vessel_id}
    assert np.isfinite(score.passage_rmse_kg_per_h) and 0 <= score.coverage_90 <= 1
    assert elapsed < 30.0, f"CI-feasibility budget blown: {elapsed:.1f}s"


def test_engine_fuel_rate_tier_imports_through_elogbook_adapter():
    ds = DatasetSpec("semi_planing", 1, "nmea_engine_fuel_rate", "varied", weeks=2, seed=1)
    campaign = build_campaign(ds)
    data = import_campaign(campaign, ds.tier)
    assert data.segments
    # SOG-only source -> B7 widens the noise band for every segment.
    assert all(s.fuel_noise_multiplier > 1.0 for s in data.segments)
    score = score_candidate(parametric_candidate_for(campaign.spec.vessel), campaign, data,
                            holdout_fraction=0.3)
    assert np.isfinite(score.passage_rmse_kg_per_h)


def test_noon_report_tier_is_refused_with_the_named_b7_gap():
    campaign = build_campaign(DatasetSpec("semi_planing", 0, "full_integration", "poor",
                                          weeks=1, seed=1))
    with pytest.raises(NotImplementedError, match="B7"):
        import_campaign(campaign, "nmea_manual_fuel")


# -- Identifiability evidence pack ------------------------------------------


def test_poor_campaign_passage_rmse_flatters_its_off_design_error():
    """The measured version of the ask to schedule variation runs. A
    realistic-poor campaign (one speed, one engine config) scores well on
    held-out passages -- which only ever revisit that one operating point
    -- while its off-design envelope error is several times a varied
    campaign's."""
    rich = Richness(hull_regime=True)
    poor_c, _, poor_cand, poor = _ctv_run(rich, "poor")
    var_c, _, var_cand, varied = _ctv_run(rich, "varied")
    poor_env_max, poor_env_mean = envelope_error(poor_c.spec.vessel, poor_cand.fitted_spec)
    var_env_max, var_env_mean = envelope_error(var_c.spec.vessel, var_cand.fitted_spec)
    assert poor.relative_passage_rmse < 0.03  # looks excellent...
    assert poor_env_mean > 3 * var_env_mean  # ...isn't
    assert poor_env_max > 0.25 > var_env_max


# -- Harness mechanics --------------------------------------------------------


def test_data_efficiency_curve_uses_a_fixed_holdout():
    campaign, data, _, _ = _ctv_run(Richness.level(0))
    curve = data_efficiency_curve(lambda: parametric_candidate_for(campaign.spec.vessel),
                                  campaign, data, weeks=(2, 8))
    assert [w for w, _ in curve] == [2, 8]
    (_, s2), (_, s8) = curve
    assert s2.n_holdout_segments == s8.n_holdout_segments
    assert s2.n_train_passages < s8.n_train_passages


def test_manifest_round_trips(tmp_path):
    suite = full_suite()
    assert len(suite) == 54 and len({s.dataset_id for s in suite}) == 54
    path = tmp_path / "manifest.json"
    write_manifest(path, suite + ci_suite())
    assert read_manifest(path) == suite + ci_suite()


def _score(candidate, dataset_id, rmse, cal):
    return BenchmarkScore(candidate=candidate, dataset_id=dataset_id, n_train_passages=60,
                          n_holdout_passages=20, n_holdout_segments=40,
                          passage_rmse_kg_per_h=rmse, passage_rmse_vs_observed_kg_per_h=rmse,
                          passage_total_fuel_rmse_kg=0.0, mean_true_fuel_kg_per_h=200.0,
                          coverage_90=0.9 - cal, calibration_error=cal)


RANKS = {"parametric_static_refit": 1, "drift_states": 2, "grey_box_gp": 3, "pinn": 4}
L1 = "semi_planing-L1-full_integration-varied-8w-s0"
L0 = "semi_planing-L0-full_integration-varied-8w-s0"


def test_gate_keeps_baseline_when_nothing_beats_it():
    scores = [_score("parametric_static_refit", L1, 10.0, 0.05),
              _score("pinn", L1, 9.8, 0.02)]  # within tie tolerance -> not a real win
    assert wp1_gate_decision(scores, RANKS).selected == "parametric_static_refit"


def test_gate_rejects_a_winner_that_degrades_calibration():
    scores = [_score("parametric_static_refit", L1, 10.0, 0.05),
              _score("pinn", L1, 6.0, 0.20)]
    assert wp1_gate_decision(scores, RANKS).selected == "parametric_static_refit"


def test_gate_resolves_ties_to_the_simpler_architecture():
    scores = [_score("parametric_static_refit", L1, 10.0, 0.05),
              _score("grey_box_gp", L1, 7.0, 0.04),
              _score("pinn", L1, 6.8, 0.03),
              _score("drift_states", L1, 8.5, 0.05)]
    decision = wp1_gate_decision(scores, RANKS)
    assert decision.selected == "grey_box_gp"
    assert set(decision.eligible) == {"grey_box_gp", "pinn", "drift_states"}


def test_gate_ignores_level0_datasets():
    scores = [_score("parametric_static_refit", L1, 10.0, 0.05),
              _score("pinn", L1, 10.0, 0.05),
              _score("parametric_static_refit", L0, 10.0, 0.05),
              _score("pinn", L0, 1.0, 0.0)]
    assert wp1_gate_decision(scores, RANKS).selected == "parametric_static_refit"


def test_gate_requires_baseline_scores():
    with pytest.raises(ValueError):
        wp1_gate_decision([_score("pinn", L1, 1.0, 0.0)], RANKS)


def test_ci_suite_is_small_and_ctv():
    suite = ci_suite()
    assert all(s.vessel_class == "semi_planing" and s.weeks == 8 for s in suite)
    assert {s.richness_level for s in suite} == {0, 1}
    assert replace(suite[0], seed=2).dataset_id != suite[0].dataset_id
