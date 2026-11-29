"""Bake-off benchmark harness (ticket SYN1 Part 4) -- the executable half
of `docs/benchmarks/twin-bakeoff.md`: dataset suite, the import path every
candidate trains on, the fixed metrics, and the WP1 gate decision rule.

Only candidate (a), the incumbent parametric static refit, is implemented
here -- as the reference that proves the harness end-to-end. Candidates
(b)-(d) and the gradient-boosted floor are WP1 work; they plug in through
the `Candidate` protocol below and are scored by exactly the same code.

Import path (the point of the exercise): campaign -> `synth.sensors`
tier writer -> one file per passage -> the real, unmodified
`fit.import_adapters` adapter -> `fit.import_pipeline.rows_to_segments`.
Candidates see only the resulting `SteadyStateSegment`s; ground truth
stays in the `Campaign`.
"""

from __future__ import annotations

import json
import math
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, Protocol

import numpy as np

from core.twin import VesselTwin
from core.vessel_spec import VesselSpec
from core.weather import WeatherSample
from fit.import_adapters import ELogbookAdapter, MonitoringCsvAdapter
from fit.import_pipeline import rows_to_segments
from fit.pipeline import fit_twin_from_segments
from fit.priors import (
    AddedResistancePriors,
    CalmResistancePriors,
    Prior,
    SfocPriors,
)
from fit.segments import SteadyStateSegment
from fit.validate import passage_holdout_split
from synth.records import SensorTier
from synth.sensors import (
    SensorConfig,
    by_passage,
    observe,
    write_elogbook_csv,
    write_monitoring_csv,
)
from synth.truth import VESSEL_CLASSES, OperatingPoint, ParametricTruthVessel, Richness
from synth.voyage import (
    MED_WEATHER_NPZ,
    UK_WEATHER_NPZ,
    Campaign,
    Identifiability,
    ctv_campaign_spec,
    generate_campaign,
    load_forecast_weather,
    med_campaign_spec,
)

SYN1_GENERATOR_VERSION = "1.0.0"
NOMINAL_COVERAGE = 0.90

# ---------------------------------------------------------------------------
# Dataset suite
# ---------------------------------------------------------------------------

VesselClass = Literal["displacement", "semi_planing", "planing"]


@dataclass(frozen=True)
class DatasetSpec:
    vessel_class: VesselClass
    richness_level: int
    tier: SensorTier
    identifiability: Identifiability
    weeks: int = 8
    seed: int = 0

    @property
    def dataset_id(self) -> str:
        return (f"{self.vessel_class}-L{self.richness_level}-{self.tier}-"
                f"{self.identifiability}-{self.weeks}w-s{self.seed}")


def full_suite(seed: int = 0) -> list[DatasetSpec]:
    """{vessel} x {richness 0/1/2} x {tier} x {identifiability} -- 54
    datasets, regenerated deterministically from the manifest, never
    committed wholesale."""
    return [
        DatasetSpec(v, lvl, tier, ident, seed=seed)
        for v in ("displacement", "semi_planing", "planing")
        for lvl in (0, 1, 2)
        for tier in ("full_integration", "nmea_engine_fuel_rate", "nmea_manual_fuel")
        for ident in ("poor", "varied")
    ]


def ci_suite() -> list[DatasetSpec]:
    """The small instances CI generates: CTV, both identifiability
    campaigns, Level 0 (self-check) and Level 1 (richness)."""
    return [
        DatasetSpec("semi_planing", lvl, "full_integration", ident, weeks=8, seed=1)
        for lvl in (0, 1)
        for ident in ("poor", "varied")
    ]


def write_manifest(path: Path, specs: list[DatasetSpec]) -> None:
    """The versioned artefact: generator version + every dataset's
    parameters. A dataset is reproduced by regenerating from this, not
    by shipping its rows."""
    Path(path).write_text(json.dumps({
        "generator": "synth", "generator_version": SYN1_GENERATOR_VERSION,
        "datasets": [{"dataset_id": s.dataset_id, **asdict(s)} for s in specs],
    }, indent=2))


def read_manifest(path: Path) -> list[DatasetSpec]:
    data = json.loads(Path(path).read_text())
    return [DatasetSpec(**{k: v for k, v in d.items() if k != "dataset_id"})
            for d in data["datasets"]]


def build_campaign(spec: DatasetSpec) -> Campaign:
    """Vessel class picks the operating area: displacement -> Med
    itineraries; semi-planing/planing -> Plymouth CTV-shaped transits."""
    vessel = VESSEL_CLASSES[spec.vessel_class](Richness.level(spec.richness_level))
    if spec.vessel_class == "displacement":
        cspec = med_campaign_spec(vessel, identifiability=spec.identifiability,
                                  weeks=spec.weeks, seed=spec.seed)
        weather = load_forecast_weather([MED_WEATHER_NPZ], cspec.start_epoch_s)
    else:
        cspec = ctv_campaign_spec(vessel, identifiability=spec.identifiability,
                                  weeks=spec.weeks, seed=spec.seed,
                                  vessel_id=f"virtual-{spec.vessel_class}")
        weather = load_forecast_weather([UK_WEATHER_NPZ], cspec.start_epoch_s)
    return generate_campaign(cspec, weather)


SENSOR_PRESETS: dict[str, Callable[[], SensorConfig]] = {
    "full_integration": SensorConfig.flowmeter,
    "nmea_engine_fuel_rate": SensorConfig.engine_fuel_rate,
}


# ---------------------------------------------------------------------------
# Import through the real B7 path
# ---------------------------------------------------------------------------


@dataclass
class ImportedDataset:
    segments: list[SteadyStateSegment]
    # First imported row's epoch per passage file -- canonical_rows_to_
    # telemetry_samples measures segment t_h from it, so this maps a
    # segment back onto the truth timeline for scoring.
    passage_t0_epoch_s: dict[str, float]
    rows_written: int


def import_campaign(
    campaign: Campaign,
    tier: SensorTier,
    *,
    sensor_config: SensorConfig | None = None,
    workdir: Path | None = None,
    rng: np.random.Generator | None = None,
) -> ImportedDataset:
    """Writes each passage in `tier`'s real export format and parses it
    back with the matching unmodified B7 adapter.

    `nmea_manual_fuel` (noon reports) is refused here on purpose: B7's
    `daily_rows_to_segments` requires heading/engine config/sea state on
    every daily row, which a noon report doesn't carry -- the ERA5 row
    join B7 names as an open gap. Generate it with
    `synth.sensors.write_noon_report_csv` for adapter-level testing; it
    can't reach a fit until that join exists."""
    if tier == "nmea_manual_fuel":
        raise NotImplementedError(
            "noon-report tier can't reach a fit through unmodified B7 code: "
            "daily rows need ERA5 annotation joined first (B7's named gap)"
        )
    rng = rng or np.random.default_rng(campaign.spec.seed + 1000)
    config = sensor_config or SENSOR_PRESETS[tier]()
    observed = by_passage(observe(campaign.samples, config, rng))
    owned_tmp = workdir is None
    tmp = tempfile.TemporaryDirectory() if owned_tmp else None
    root = Path(tmp.name) if tmp else Path(workdir)
    try:
        rows, t0s, n_written = [], {}, 0
        vessel_id = campaign.spec.vessel_id
        for pid, samples in observed.items():
            path = root / f"{pid}.csv"
            if tier == "full_integration":
                n = write_monitoring_csv(path, samples)
                parsed = MonitoringCsvAdapter().parse(path, vessel_id=vessel_id, passage_id=pid)
            else:
                n = write_elogbook_csv(path, samples, tz=campaign.spec.timezone,
                                       fuel_density_kg_per_l=campaign.spec.vessel.params
                                       .fuel_density_kg_per_l)
                parsed = ELogbookAdapter().parse(path, vessel_id=vessel_id, passage_id=pid)
            n_written += n
            if parsed:
                t0s[pid] = parsed[0].t_epoch_s
                rows.extend(parsed)
        return ImportedDataset(rows_to_segments(rows), t0s, n_written)
    finally:
        if tmp:
            tmp.cleanup()


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Prediction:
    mean_kg_per_h: float
    lower90_kg_per_h: float
    upper90_kg_per_h: float


class Candidate(Protocol):
    name: str
    complexity_rank: int  # ties resolve to the lower rank (simpler)

    def fit(self, train: list[SteadyStateSegment]) -> None: ...

    def predict(self, segment: SteadyStateSegment) -> Prediction: ...


def priors_from_spec(spec: VesselSpec, rel_std: float = 0.35):
    """Priors centred on a (deliberately imperfect) prior spec, never on
    truth -- `ParametricTruthVessel.prior_spec()`. `hull_speed_froude` is
    fixed at the prior mean by `fit/`, so it gets a nominal std only."""
    src = "SYN1 benchmark prior: ParametricTruthVessel.prior_spec(), +-35% (1 sigma)"
    cr, ar, e = spec.calm_resistance, spec.added_resistance, spec.engines[0]

    def p(mean: float, frac: float = rel_std) -> Prior:
        return Prior(mean=mean, std=max(abs(mean) * frac, 1e-3), source=src)

    return (
        CalmResistancePriors(
            linear_coefficient=p(cr.linear_coefficient),
            cubic_coefficient=p(cr.cubic_coefficient),
            steepening_coefficient=p(cr.steepening_coefficient),
            steepening_exponent=p(cr.steepening_exponent, 0.25),
            hull_speed_froude=p(cr.hull_speed_froude, 0.1),
        ),
        SfocPriors(
            sfoc_base_g_per_kwh=p(e.sfoc_base_g_per_kwh, 0.1),
            sfoc_min_load_fraction=p(e.sfoc_min_load_fraction, 0.12),
            sfoc_curvature=p(e.sfoc_curvature),
        ),
        AddedResistancePriors(
            scale=p(ar.scale, 0.4),
            period_reference_s=p(ar.period_reference_s, 0.3),
            head_factor=p(ar.head_factor, 0.3),
            following_factor=p(ar.following_factor, 0.6),
        ),
    )


def _segment_weather(seg: SteadyStateSegment) -> WeatherSample:
    return WeatherSample(seg.mean_hs_m, seg.mean_period_peak_s, seg.mean_period_peak_s,
                         seg.mean_wave_from_deg, 0.0, 0.0, 0.0, 0.0)


@dataclass
class ParametricStaticRefit:
    """Candidate (a): the incumbent `fit/` pipeline, unchanged. Its
    stated 90% interval is the pipeline's own honest statement -- the
    passage-holdout error band from its internal validation, centred on
    the prediction plus that validation's measured bias."""

    base_spec: VesselSpec
    priors: tuple = ()
    name: str = "parametric_static_refit"
    complexity_rank: int = 1
    seed: int = 0
    fitted_spec: VesselSpec | None = None
    band_kg_per_h: float = math.nan
    bias_kg_per_h: float = 0.0

    def fit(self, train: list[SteadyStateSegment]) -> None:
        kwargs = {}
        if self.priors:
            calm, sfoc, added = self.priors
            kwargs = dict(calm_prior=calm, sfoc_prior=sfoc, added_prior=added)
        fitted = fit_twin_from_segments(
            train, self.base_spec, holdout_group_by="passage_id",
            rng=np.random.default_rng(self.seed), **kwargs,
        )
        self.fitted_spec = fitted.spec
        v = fitted.fit_report.validation
        self.band_kg_per_h = v.error_band_kg_per_h
        self.bias_kg_per_h = v.mean_bias_kg_per_h

    def predict(self, segment: SteadyStateSegment) -> Prediction:
        if self.fitted_spec is None:
            raise RuntimeError("fit() first")
        mean = VesselTwin(self.fitted_spec).fuel_rate(
            v_ms=segment.mean_stw_ms, weather=_segment_weather(segment),
            heading_deg=segment.mean_heading_deg, active_engines=segment.active_engines,
        ).fuel_kg_per_h
        centre = mean - self.bias_kg_per_h
        return Prediction(mean, centre - self.band_kg_per_h, centre + self.band_kg_per_h)


def parametric_candidate_for(vessel: ParametricTruthVessel, seed: int = 0) -> ParametricStaticRefit:
    prior = vessel.prior_spec()
    return ParametricStaticRefit(base_spec=prior, priors=priors_from_spec(prior), seed=seed)


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SegmentResidual:
    passage_id: str
    t_mid_epoch_s: float
    mean_stw_kn: float
    mean_hs_m: float
    active_engines: int
    predicted_kg_per_h: float
    true_kg_per_h: float
    observed_kg_per_h: float
    duration_h: float
    in_interval: bool


@dataclass(frozen=True)
class BenchmarkScore:
    candidate: str
    dataset_id: str
    n_train_passages: int
    n_holdout_passages: int
    n_holdout_segments: int
    passage_rmse_kg_per_h: float  # held-out passages, vs noise-free truth
    passage_rmse_vs_observed_kg_per_h: float
    passage_total_fuel_rmse_kg: float  # per held-out passage, over its steady segments
    mean_true_fuel_kg_per_h: float
    coverage_90: float
    calibration_error: float  # |coverage - 0.90|
    residuals: tuple[SegmentResidual, ...] = field(repr=False, default=())

    @property
    def relative_passage_rmse(self) -> float:
        return self.passage_rmse_kg_per_h / self.mean_true_fuel_kg_per_h


def _truth_for(seg: SteadyStateSegment, campaign: Campaign, t0s: dict[str, float]) -> float:
    t0 = t0s[seg.passage_id]
    return campaign.true_mean_fuel(seg.passage_id, t0 + seg.t_start_h * 3600.0,
                                   t0 + seg.t_end_h * 3600.0)


def split_by_passage(
    segments: list[SteadyStateSegment], holdout_fraction: float = 0.25, seed: int = 0
) -> tuple[list[SteadyStateSegment], list[SteadyStateSegment]]:
    return passage_holdout_split(segments, group_by="passage_id",
                                 holdout_fraction=holdout_fraction,
                                 rng=np.random.default_rng(seed))


def score_candidate(
    candidate: Candidate,
    campaign: Campaign,
    data: ImportedDataset,
    *,
    dataset_id: str = "",
    holdout_fraction: float = 0.25,
    seed: int = 0,
    train: list[SteadyStateSegment] | None = None,
    holdout: list[SteadyStateSegment] | None = None,
) -> BenchmarkScore:
    """Fits on train passages, scores on held-out **passages** (B7's
    lesson: segment-level holdout flatters autocorrelated data). Pass
    `train`/`holdout` to fix the split across candidates or across a
    data-efficiency sweep."""
    if train is None or holdout is None:
        train, holdout = split_by_passage(data.segments, holdout_fraction, seed)
    candidate.fit(train)
    residuals = []
    for seg in holdout:
        pred = candidate.predict(seg)
        truth = _truth_for(seg, campaign, data.passage_t0_epoch_s)
        t0 = data.passage_t0_epoch_s[seg.passage_id]
        residuals.append(SegmentResidual(
            passage_id=seg.passage_id,
            t_mid_epoch_s=t0 + 1800.0 * (seg.t_start_h + seg.t_end_h),
            mean_stw_kn=seg.mean_stw_ms / 0.514444,
            mean_hs_m=seg.mean_hs_m,
            active_engines=seg.active_engines,
            predicted_kg_per_h=pred.mean_kg_per_h,
            true_kg_per_h=truth,
            observed_kg_per_h=seg.mean_fuel_kg_per_h,
            duration_h=seg.duration_h,
            in_interval=pred.lower90_kg_per_h <= seg.mean_fuel_kg_per_h <= pred.upper90_kg_per_h,
        ))
    err = np.array([r.predicted_kg_per_h - r.true_kg_per_h for r in residuals])
    err_obs = np.array([r.predicted_kg_per_h - r.observed_kg_per_h for r in residuals])
    per_passage: dict[str, float] = {}
    for r in residuals:
        per_passage[r.passage_id] = per_passage.get(r.passage_id, 0.0) + (
            (r.predicted_kg_per_h - r.true_kg_per_h) * r.duration_h
        )
    coverage = float(np.mean([r.in_interval for r in residuals]))
    return BenchmarkScore(
        candidate=candidate.name,
        dataset_id=dataset_id,
        n_train_passages=len({s.passage_id for s in train}),
        n_holdout_passages=len(per_passage),
        n_holdout_segments=len(residuals),
        passage_rmse_kg_per_h=float(np.sqrt(np.mean(err**2))),
        passage_rmse_vs_observed_kg_per_h=float(np.sqrt(np.mean(err_obs**2))),
        passage_total_fuel_rmse_kg=float(np.sqrt(np.mean(np.square(list(per_passage.values()))))),
        mean_true_fuel_kg_per_h=float(np.mean([r.true_kg_per_h for r in residuals])),
        coverage_90=coverage,
        calibration_error=abs(coverage - NOMINAL_COVERAGE),
        residuals=tuple(residuals),
    )


def data_efficiency_curve(
    make_candidate: Callable[[], Candidate],
    campaign: Campaign,
    data: ImportedDataset,
    weeks: tuple[int, ...] = (2, 4, 6, 8),
    *,
    holdout_fraction: float = 0.25,
    seed: int = 0,
) -> list[tuple[int, BenchmarkScore]]:
    """Error vs weeks-of-data: one fixed held-out passage set, training
    on the non-held-out passages that started within the first `w`
    weeks."""
    train_all, holdout = split_by_passage(data.segments, holdout_fraction, seed)
    start = campaign.spec.start_epoch_s
    t_start = {p.passage_id: p.t_start_epoch_s for p in campaign.passages}
    curve = []
    for w in weeks:
        train = [s for s in train_all if t_start[s.passage_id] < start + w * 7 * 86400.0]
        if len({s.passage_id for s in train}) < 3:
            continue
        curve.append((w, score_candidate(make_candidate(), campaign, data, train=train,
                                         holdout=holdout, seed=seed)))
    return curve


def residual_correlation(score: BenchmarkScore, campaign: Campaign, driver: str) -> float:
    """Pearson r between held-out residual (pred - truth) and a ground-
    truth driver ("days_since_clean", "displacement_ratio", "speed_kn",
    "hs_m") -- the richness proof's "structured, not just bigger" check."""
    by_pid = {p.passage_id: p for p in campaign.passages}
    res = np.array([r.predicted_kg_per_h - r.true_kg_per_h for r in score.residuals])
    if driver == "speed_kn":
        x = np.array([r.mean_stw_kn for r in score.residuals])
    elif driver == "hs_m":
        x = np.array([r.mean_hs_m for r in score.residuals])
    else:
        x = np.array([getattr(by_pid[r.passage_id], driver) for r in score.residuals])
    if np.std(x) == 0 or np.std(res) == 0:
        return 0.0
    return float(np.corrcoef(x, res)[0, 1])


def residual_correlation_ratio(score: BenchmarkScore, bins: int = 6) -> float:
    """eta^2 of held-out residual on speed (quantile bins): the share of
    residual variance explained by *which speed band* a segment is in.
    Catches non-monotone structure -- a hull-regime hump the family
    can't bend around -- that a linear correlation reads as ~0."""
    x = np.array([r.mean_stw_kn for r in score.residuals])
    y = np.array([r.predicted_kg_per_h - r.true_kg_per_h for r in score.residuals])
    edges = np.quantile(x, np.linspace(0, 1, bins + 1))
    idx = np.clip(np.searchsorted(edges, x, side="right") - 1, 0, bins - 1)
    total = float(np.sum((y - y.mean()) ** 2))
    if total == 0:
        return 0.0
    between = sum(
        float((idx == b).sum() * (y[idx == b].mean() - y.mean()) ** 2)
        for b in range(bins) if (idx == b).any()
    )
    return between / total


def envelope_error(
    vessel: ParametricTruthVessel,
    fitted_spec: VesselSpec,
    *,
    speed_fractions: tuple[float, ...] = tuple(np.linspace(0.45, 1.0, 10)),
    hs_m: float = 0.25,
    period_s: float = 9.0,
    days_since_clean: float = 20.0,
    displacement_ratio: float = 0.96,
    max_load_fraction: float = 0.95,
) -> tuple[float, float]:
    """(max, mean) relative error of a fitted family spec against truth
    over the vessel's whole operating envelope -- every engine config
    across 45-100% of max speed (points above `max_load_fraction` MCR
    skipped), at a nominal sea state and vessel state. The identifiability
    evidence: held-out passage RMSE only measures error *where the
    campaign operated*; on a realistic-poor campaign that is one speed and
    one engine config, so it can look excellent while off-design
    predictions are badly wrong. This is the off-design number."""
    p = vessel.params
    twin = VesselTwin(fitted_spec)
    weather = WeatherSample(hs_m, period_s, period_s, 265.0, 0.0, 0.0, 0.0, 0.0)
    errs = []
    for frac in speed_fractions:
        v_ms = p.max_speed_kn * float(frac) * 0.514444
        for n in range(1, p.n_engines + 1):
            truth = vessel.evaluate(OperatingPoint(
                v_ms, 180.0, weather, n, days_since_clean=days_since_clean,
                displacement_ratio=displacement_ratio,
            ))
            if truth.per_engine_load_fraction[0] > max_load_fraction:
                continue
            pred = twin.fuel_rate(v_ms=v_ms, weather=weather, heading_deg=180.0,
                                  active_engines=n).fuel_kg_per_h
            errs.append(abs(pred - truth.fuel_kg_per_h) / truth.fuel_kg_per_h)
    return float(max(errs)), float(np.mean(errs))


# ---------------------------------------------------------------------------
# WP1 gate decision rule -- agreed before results exist
# ---------------------------------------------------------------------------

BASELINE = "parametric_static_refit"
DEFAULT_TIE_TOLERANCE = 0.05  # relative passage-RMSE difference treated as a tie


@dataclass(frozen=True)
class GateDecision:
    selected: str
    reason: str
    eligible: tuple[str, ...]


def wp1_gate_decision(
    scores: list[BenchmarkScore],
    complexity_rank: dict[str, int],
    *,
    min_richness_level: int = 1,
    richness_of: Callable[[str], int] | None = None,
    tie_tolerance: float = DEFAULT_TIE_TOLERANCE,
) -> GateDecision:
    """`docs/benchmarks/twin-bakeoff.md` Sec 5, mechanised. Over datasets
    at richness >= 1 (8-week volume): a candidate is eligible iff its
    mean held-out passage RMSE beats the baseline's by more than
    `tie_tolerance` (relative) **and** its mean calibration error is no
    worse than the baseline's. Among eligible candidates, any whose RMSE
    is within `tie_tolerance` of the best counts as tied, and ties go to
    the lowest `complexity_rank`. No eligible candidate -> the baseline
    stays."""
    richness_of = richness_of or (lambda dsid: int(dsid.split("-L")[1][0]))
    rel = [s for s in scores if richness_of(s.dataset_id) >= min_richness_level]
    by_cand: dict[str, list[BenchmarkScore]] = {}
    for s in rel:
        by_cand.setdefault(s.candidate, []).append(s)
    if BASELINE not in by_cand:
        raise ValueError("baseline candidate must be scored on the same datasets")

    def mean(c, attr):
        return float(np.mean([getattr(s, attr) for s in by_cand[c]]))

    base_rmse = mean(BASELINE, "passage_rmse_kg_per_h")
    base_cal = mean(BASELINE, "calibration_error")
    eligible = [
        c for c in by_cand if c != BASELINE
        and mean(c, "passage_rmse_kg_per_h") < base_rmse * (1 - tie_tolerance)
        and mean(c, "calibration_error") <= base_cal
    ]
    if not eligible:
        return GateDecision(BASELINE, "no candidate beat the baseline without "
                            "degrading calibration", ())
    best = min(mean(c, "passage_rmse_kg_per_h") for c in eligible)
    tied = [c for c in eligible if mean(c, "passage_rmse_kg_per_h") <= best * (1 + tie_tolerance)]
    selected = min(tied, key=lambda c: complexity_rank[c])
    return GateDecision(selected, f"best eligible RMSE {best:.2f} kg/h; tie set {sorted(tied)} "
                        "resolved to simplest", tuple(sorted(eligible)))
