"""SYN1 Part 3 -- voyage generator on real geography and real weather."""

from __future__ import annotations

import csv
import json
import math
from collections import Counter
from dataclasses import replace

import pytest

from core.geography import RealGeography
from core.regionpack import RegionPack
from core.track import TRACK_CSV_COLUMNS
from synth.truth import DisplacementTruthVessel, Richness, SemiPlaningTruthVessel
from synth.voyage import (
    MED_DESTINATIONS,
    MED_WEATHER_NPZ,
    UK_CTV_DESTINATIONS,
    UK_WEATHER_NPZ,
    AnnotatedTrackWeather,
    ctv_campaign_spec,
    generate_campaign,
    load_forecast_weather,
    med_campaign_spec,
    plan_track,
    write_track_csv,
)


def _ctv(**kw):
    spec = ctv_campaign_spec(SemiPlaningTruthVessel(kw.pop("richness", Richness.level(1))), **kw)
    return spec, load_forecast_weather([UK_WEATHER_NPZ], spec.start_epoch_s)


@pytest.fixture(scope="module")
def uk_geography():
    return RealGeography.from_pack(RegionPack.from_yaml("data/region_packs/uk_sw.yaml"))


def test_ctv_routes_are_navigable_on_real_uk_geography(uk_geography):
    for dest in UK_CTV_DESTINATIONS:
        spec, weather = _ctv(destinations=(dest,), weeks=1, round_trips_per_day=1,
                             working_days_per_week=1)
        campaign = generate_campaign(spec, weather, geography=uk_geography)  # raises if not
        assert campaign.passages


def test_med_routes_are_navigable_on_real_med_geography():
    geography = RealGeography.from_pack(RegionPack.from_yaml("data/region_packs/med.yaml"))
    for dest in MED_DESTINATIONS:
        spec = med_campaign_spec(DisplacementTruthVessel(), destinations=(dest,), weeks=1,
                                 working_days_per_week=1)
        weather = load_forecast_weather([MED_WEATHER_NPZ], spec.start_epoch_s)
        assert generate_campaign(spec, weather, geography=geography).passages


def test_campaign_is_deterministic_for_a_seed():
    spec, weather = _ctv(weeks=1, seed=7, identifiability="varied")
    a, b = generate_campaign(spec, weather), generate_campaign(spec, weather)
    assert a.samples == b.samples and a.passages == b.passages
    c = generate_campaign(replace(spec, seed=8), weather)
    assert c.passages != a.passages


def test_eight_week_ctv_campaign_shape():
    spec, weather = _ctv(weeks=8, seed=1)
    campaign = generate_campaign(spec, weather)
    assert len(campaign.passages) == 8 * 5 * 2
    phases = Counter(s.phase for s in campaign.samples)
    assert phases["transit"] > phases["accel"] > 0 and phases["on_station"] > 0
    times = [s.t_epoch_s for s in campaign.samples]
    assert times == sorted(times)
    assert all(math.isfinite(s.fuel_kg_per_h) and s.fuel_kg_per_h > 0 for s in campaign.samples)
    # Integrated passage fuel agrees with the per-sample stream.
    p = campaign.passages[0]
    rows = campaign.passage_samples(p.passage_id)
    assert p.true_fuel_kg == pytest.approx(sum(r.fuel_kg_per_h for r in rows) / 60.0, rel=1e-9)


def test_poor_vs_varied_identifiability_campaigns():
    poor = generate_campaign(*_ctv(weeks=2, seed=1, identifiability="poor"))
    varied = generate_campaign(*_ctv(weeks=2, seed=1, identifiability="varied"))
    assert {(p.speed_out_kn, p.active_engines, p.destination) for p in poor.passages} == {
        (25.0, 2, "site_south")
    }
    assert len({p.speed_out_kn for p in varied.passages}) >= 3
    assert {p.active_engines for p in varied.passages} == {1, 2}
    assert len({p.destination for p in varied.passages}) >= 2


def test_cleaning_event_resets_fouling_clock():
    campaign = generate_campaign(*_ctv(weeks=8, seed=1, cleaning_days=(35,)))
    days = {int(p.passage_id.split("-d")[1][:3]): p.days_since_clean for p in campaign.passages}
    assert days[0] == 20.0 and days[32] == 52.0
    assert days[35] == 0.0 and days[36] == 1.0


def test_ground_truth_written_separately(tmp_path):
    campaign = generate_campaign(*_ctv(weeks=1, seed=1))
    path = tmp_path / "truth.json"
    campaign.write_ground_truth(path)
    data = json.loads(path.read_text())
    assert data["richness_level"] == 1
    assert data["vessel_params"]["name"].startswith("Semi-planing")
    assert len(data["passages"]) == len(campaign.passages)


def test_track_export_and_annotated_weather_round_trip(tmp_path):
    """ERA5 path, minus the network: plan the track, export it in the
    annotator's input format, fake-annotate it, regenerate from it. The
    timestamps line up because kinematics don't depend on sea state."""
    spec, _ = _ctv(weeks=1, round_trips_per_day=1, working_days_per_week=1)
    planned = plan_track(spec)
    path = tmp_path / "track.csv"
    assert write_track_csv(path, planned) == len(planned.samples)
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    assert tuple(rows[0]) == TRACK_CSV_COLUMNS
    for r in rows:  # stand-in for ingest/fetch_era5_track.py's annotation
        r.update(hs_m="0.8", period_peak_s="6.0", period_mean_s="5.0", wave_from_deg="240",
                 wind_u_ms="2", wind_v_ms="-1")
    annotated = tmp_path / "annotated.csv"
    with open(annotated, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TRACK_CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    campaign = generate_campaign(spec, AnnotatedTrackWeather.from_csv(annotated))
    assert [s.t_epoch_s for s in campaign.samples] == [s.t_epoch_s for s in planned.samples]
    assert all(s.hs_m == 0.8 for s in campaign.samples)


def test_missing_weather_is_refused_not_invented():
    class Gap:
        def sample(self, lat, lon, t):
            from core.weather import WeatherSample

            return WeatherSample(float("nan"), 8.0, 8.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    spec, _ = _ctv(weeks=1, round_trips_per_day=1, working_days_per_week=1)
    with pytest.raises(ValueError, match="never invents"):
        generate_campaign(spec, Gap())


def test_single_engine_speed_is_capped_within_rating():
    campaign = generate_campaign(*_ctv(weeks=4, seed=3, identifiability="varied",
                                       richness=Richness.level(0)))
    singles = [s for s in campaign.samples if s.active_engines == 1 and s.phase == "transit"]
    assert singles
    mcr = campaign.spec.vessel.params.mcr_kw
    assert max(s.power_kw for s in singles) / mcr < 1.05  # sea state adds a little on top
