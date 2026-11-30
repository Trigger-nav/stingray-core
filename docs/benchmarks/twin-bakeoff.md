# WP1 twin architecture bake-off: benchmark definition

Ticket SYN1, Part 4. This document fixes the bake-off *before any
candidate is built*, so the WP1 Technical Readiness Review decision is a
reading of results, not a debate about them. `synth/benchmark.py` is its
executable half: dataset suite, import path, metrics and decision rule
are code, and `tests/test_synth_benchmark.py` pins the decision rule's
behaviour.

The truth model, sensor model and voyage generator behind every dataset
are described in `synth/truth.py`, `synth/sensors.py` and
`synth/voyage.py`; the design is in `docs/plans/ticket-SYN1.md`.

## 1. Candidate slate (fixed; implemented in WP1)

| Rank | Candidate | What it is | Status |
|---|---|---|---|
| 1 | **(a) Parametric physics, static refit** | The incumbent `fit/` pipeline, unchanged | **Implemented** as `ParametricStaticRefit`, the harness reference |
| 2 | **(b) Parametric + recursive drift states** | Kalman/state-space tracking of slowly-varying parameters (fouling, calibration drift) as estimated states with their own confidence | WP1 |
| 3 | **(c) Grey-box: physics core + GP residual** | Native uncertainty on what physics misses. Optional variant: sparse symbolic regression as the residual (one experiment, not a fifth lane) | WP1 |
| 4 | **(d) Physics-informed neural network** | The flexibility ceiling; the Plymouth publication angle | WP1 |
| floor | **Gradient-boosted trees, pure data-driven** | Every candidate must beat it, or explain why it matters anyway | WP1 |

Rank is complexity, used only to break ties (Sec 5). Four lanes is the
deliberate maximum: any more turns the WP1 gate back into a research
programme.

A candidate plugs in through the `Candidate` protocol: `fit(train_segments)`
and `predict(segment) -> Prediction(mean, lower90, upper90)`. Every
candidate trains on the same `SteadyStateSegment`s, produced by the same
real import path (Sec 2), and is scored by the same code.

## 2. Datasets

**Suite**: {vessel class} × {richness level} × {sensor tier} ×
{campaign identifiability}, 3 × 3 × 3 × 2 = 54 datasets (`full_suite()`).

| Axis | Values |
|---|---|
| Vessel class | `displacement` (50m superyacht, Med itineraries), `semi_planing` (Green Storm-class CTV, Plymouth to offshore sites), `planing` (12m fast craft, Plymouth) |
| Richness | 0 = the parametric family (self-check); 1 = hull regime, fouling, loading/trim, hotel load; 2 = all seven knobs |
| Tier | `full_integration` (flowmeter, monitoring CSV), `nmea_engine_fuel_rate` (ECU fuel, e-logbook CSV, SOG only), `nmea_manual_fuel` (noon report) |
| Identifiability | `poor` (one site, service speed, all engines, every day: the realistic CTV failure mode) or `varied` (rotating sites, a speed and engine-config spread) |

Default volume is **8 weeks**: the length of a real feasibility campaign.

**Reproduction, not storage.** A dataset is regenerated from
`(DatasetSpec, generator version)`, which is deterministic for a seed.
The versioned artefact is the manifest (`write_manifest`), not the rows.
CI generates the four `ci_suite()` instances on every run.

**Import path.** Truth → `synth.sensors.observe` (the tier's sensor
preset) → one export file per passage in the tier's real format → the
real, unmodified `fit.import_adapters` adapter →
`fit.import_pipeline.rows_to_segments`. No candidate can tell the data
is synthetic.

**Noon-report tier: generated but not yet scoreable.** B7's
`daily_rows_to_segments` requires heading, engine config and sea state on
every daily row; a noon report carries none of them until the ERA5 row
join that B7 names as an open gap exists. `import_campaign` refuses this
tier with that reason rather than inventing the missing fields. Its 18
datasets join the scored suite once that join lands.

**Weather.** All weather comes from real fields: the committed UK pack
npz (one 48h NOMADS cycle, Hs 0.14–0.59m) and the committed ECMWF
western-Med npz. That is a calm-weather suite. Before the WP1 run, pass
an archive of real forecast cycles to `ForecastFieldWeather`, or annotate
the campaign tracks with ERA5 (`write_track_csv` → `ingest/fetch_era5_track.py`
→ `AnnotatedTrackWeather`). That gives the added-resistance components
real sea states to separate. Synthetic weather is out of scope by design.

## 3. Metrics (fixed now)

All metrics use a held-out set of **passages** (`passage_holdout_split`,
25% of passages, seeded), never segments. B7 found that a segment-level
holdout flatters autocorrelated data.

1. **Held-out passage fuel RMSE** (`passage_rmse_kg_per_h`): segment
   mean-fuel prediction against the noise-free truth over the same time
   window, across all held-out passages. This is the primary metric.
   Also reported: RMSE against the observed (noisy, biased) meter, and
   per-passage total-fuel RMSE over each passage's steady segments.
2. **Uncertainty calibration** (`coverage_90`, `calibration_error`):
   the fraction of held-out segments whose observed fuel falls inside
   the candidate's own stated 90% interval, and `|coverage − 0.90|`.
   This turns the no-invented-numbers principle into a scored metric.
3. **Data efficiency** (`data_efficiency_curve`): error against weeks
   of training data (2/4/6/8), on one fixed held-out passage set.
4. **Interpretability checklist** (recorded per candidate, qualitative):
   - Can a naval architect name the physical component that changed when the model updated?
   - Does each fitted quantity have units and a physical range?
   - Can a single prediction be decomposed into calm, added-resistance, SFOC and hotel parts?
   - Is the residual or black-box share of a prediction bounded and reported?

**Reported diagnostic, not gating: envelope error** (`envelope_error`).
This is the maximum and mean relative error against truth across the
whole operating envelope: every engine config at 45–100% of max speed.
It exists because metric 1 only measures error *where the campaign
operated* (see Sec 6). It is truth-model-specific, so it can't be
computed on real data. Whether the gate should use it is open for WP1
review (Sec 7).

## 4. Scored properties (recorded per candidate)

These decide product fit as much as accuracy does:

- **Edge-compute cost**: fit and inference wall-clock and memory on
  modest ARM hardware (design principle 1).
- **Online-update capability**: per-passage incremental learning vs a
  batch refit.
- **Transfer readiness**: how naturally the architecture extends to
  hierarchical or sister-ship priors and to a second hull. This is
  risk #1's named mitigation and the fleet-learning future, scored as a
  property of every candidate rather than run as a fifth lane.

## 5. WP1 gate decision rule (agreed here, before results exist)

Mechanised as `synth.benchmark.wp1_gate_decision`:

1. Consider only datasets at **richness ≥ 1**, at the 8-week volume.
2. A candidate is **eligible** only if, averaged over those datasets:
   - its held-out passage RMSE is **more than 5% lower** than the
     parametric baseline's, **and**
   - its calibration error is **no worse** than the baseline's.
3. Among eligible candidates, any whose RMSE is within 5% of the best
   one counts as **tied**. Ties resolve to the **simpler** architecture
   (lowest rank in Sec 1).
4. If no candidate is eligible, **the baseline stays**.

The 5% tie tolerance is this document's choice (`DEFAULT_TIE_TOLERANCE`),
fixed before results exist. Review it now, not after the run.

## 6. Reference results: candidate (a) on the CI instances

These come from `ParametricStaticRefit` on the CTV (`semi_planing`) with
seed 1, 8 weeks and the default sensor preset per tier. They are the
baseline numbers every WP1 candidate has to beat.

| Dataset | Segments | Passage RMSE (kg/h) | Relative | Coverage (nominal 0.90) | Envelope error max / mean |
|---|---|---|---|---|---|
| L0, full integration, poor | 187 | 2.77 | 1.0% | 0.82 | 4% / 1% |
| L0, full integration, varied | 219 | 2.26 | 1.3% | 0.80 | 1% / 1% |
| L1, full integration, poor | 187 | 5.13 | 2.1% | 0.88 | 44% / 21% |
| L1, full integration, varied | 229 | 10.07 | 5.7% | 0.83 | 8% / 4% |
| L2, full integration, poor | 187 | 4.28 | 1.6% | 0.84 | 54% / 26% |
| L2, full integration, varied | 231 | 12.52 | 6.1% | 0.88 | 8% / 4% |
| L1, engine fuel rate, poor | 207 | 14.21 | 5.8% | 0.81 | 40% / 18% |
| L1, engine fuel rate, varied | 272 | 16.83 | 9.9% | 0.88 | 19% / 7% |

Re-run after ticket T1 corrected the wave-encounter convention in both
`core.twin` and `synth.truth` (2026-11-29). Against the original SYN1
numbers, every change is within ±0.25 kg/h and ±0.02 coverage, with no
change in any conclusion below. The effect is small only because the
committed weather is calm (Sec 2). On real sea states, direction matters
far more.

What the table shows:

- **Never compare passage RMSE across campaigns.** On a poor campaign
  it looks *better* than on a varied one (2.1% against 5.7% at L1),
  because the held-out passages revisit the single operating point the
  fit was trained on. Envelope error shows the reality: 44% against 8%.
  The gate compares candidates *on the same dataset*, which is sound.
  But a headline "the twin is 2% accurate" from a poor campaign would be
  an invented number in all but name.
- **That gap is the evidence pack for asking Green Marine to schedule
  variation runs.** One speed on one engine config cannot identify
  power separately from SFOC (ticket 0.6's finding #1), nor the hull's
  regime shape. A varied 8-week campaign cuts the baseline's off-design
  error by roughly 5×. `tests/test_synth_benchmark.py::test_poor_campaign_passage_rmse_flatters_its_off_design_error`
  pins this result.
- **The baseline's stated intervals under-cover**: 0.80–0.88 against a
  nominal 0.90. Its interval is a single error band from its own
  internal holdout, which is too optimistic once the truth is richer
  than the family. This is the calibration bar candidates must not fall
  below, and an easy one to clear honestly.

## 7. Open for WP1 review

- Whether envelope error (or a truth-free proxy for it) should gate the
  decision alongside passage RMSE, given Sec 6's poor-campaign finding.
- The 5% tie tolerance.
- The weather archive or ERA5 annotation to use for the scored run
  (Sec 2): the committed fields are calm.
- The noon-report tier waits on B7's ERA5 row join.
