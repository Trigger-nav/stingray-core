# Ticket SYN1 — Synthetic truth-model & voyage generator (bake-off foundation)

Status: **built (2026-11-29)** -- implementation notes, deviations and
findings in Sec 7. Plan drafted 2026-11-28. Target: built and green **before CMDC7
project start** — see the IP note in §6, the deadline is structural, not
preference. Zero `core/` changes; a new additive package with one-way
dependencies. Scope deliberately bounded to what the WP1 architecture bake-off
and the May-2027 internship datasets need — explicitly *not* a hydrodynamics
research simulator (that rung of the validation ladder is the University of
Plymouth's simulator).

## 1. Why

Three motivations, in priority order:

1. **The existing synthetic generator is circular for the architecture
   bake-off.** `fit/synthetic.py` generates telemetry *from the same parametric
   physics family the fit assumes* — correct for ticket 0.6's
   parameter-recovery acceptance test, structurally rigged for comparing model
   architectures: data containing nothing the parametric form can't express
   makes the parametric fit win by construction, and the grey-box / PINN
   candidates exist precisely to capture what that form misses. A fair bake-off
   needs a **truth model deliberately richer than every candidate**.
2. **The WP1 gate decision needs to be decidable, not debatable.** The bake-off
   (parametric fit vs grey-box physics+ML-residual vs physics-informed NN)
   needs shared datasets, pre-agreed metrics, and a difficulty ladder — defined
   once, here, so the decision at the WP1 Technical Readiness Review is a
   reading of results.
3. **A "virtual Green Storm" de-risks the whole validation chain** months
   before real telemetry exists: continuous, realistic CTV telemetry exercises
   the B7 import pipeline, the capture replay path, and the fit end-to-end —
   and gives May interns productive datasets on day one.

## 2. Package layout and dependency rules

New top-level package **`synth/`** (own extras group if it grows dependencies;
expected to need none beyond `core`'s own numpy).

- `synth/` depends one-way on `core/` (geometry, weather sampling, `VesselSpec`
  dataclass shapes, `core.track`) and may *write* the file formats `fit/` and
  `capture/` read (B7's canonical import CSV via `TRACK_CSV_COLUMNS`-style
  contracts, `capture/`'s telemetry schema). It is **never imported by**
  `core/`, `fit/`, `ingest/`, `capture/`, or `api/` — the same one-way
  discipline `ingest/` and `fit/` already follow. Generated data flows into
  those packages through their real, unmodified file/API boundaries — that's
  the point: the pipelines under test must not know the data is synthetic.
- `fit/synthetic.py` is untouched (0.6's acceptance tests keep their exact
  fixture). SYN1 is additive.

**Critical design rule — the truth model never uses `core`'s cost physics.**
The truth model computes fuel/motion/engine behaviour from (speed, heading,
weather, vessel state) with its *own* implementation, richer than and
independent of `core/twin`-family forms. `core/` is used only for geometry
(tracks, navigability, distances) and weather-field sampling. If the truth
model called `evaluate_leg` for costs, the circularity this ticket exists to
remove would be rebuilt one layer down.

## 3. Parts

### Part 1 — Truth-model layer (`synth/truth.py`)

A `TruthVessel` protocol + two concrete implementations:

- **`DisplacementTruthVessel`** — superyacht-like, anchored to the shipped 50 m
  spec's general magnitudes.
- **`SemiPlaningTruthVessel`** — CTV-like (Green Storm-shaped: ~23 m, ~25 kn
  service speed), with a resistance curve exhibiting hump/transition/planing
  regimes the current parametric family cannot express. This doubles as the
  first concrete thinking about WP1's hull-regime extension.
- **`PlaningTruthVessel`** — full-planing fast craft (~30–40 kn,
  chase-boat/patrol-craft-shaped). Completes the regime ladder (displacement →
  semi-planing → planing) as test data for the "any hull" claim; near-free
  once the semi-planing variant exists; also the truth model nearest the
  uncrewed-systems vertical's craft.

**Named, not built (optional Level-2 extension, only if WP scope pulls it
in):** a hybrid/diesel-electric powertrain variant (genset dispatch, battery
state-of-charge, electric propulsion) — a different *energy-system* axis
rather than a hull axis, and the one variant that would test whether a
candidate architecture can represent a structurally different powertrain.
Deliberately out of initial scope; recorded so its omission is a decision.
Sailing vessels: excluded outright (not the product).

Both expose graded **richness knobs**, each independently switchable so
datasets can isolate effects:

- `fouling_drift` — slow multiplicative resistance growth over weeks, with
  step-change cleaning events;
- `displacement_trim` — fuel dependence on draught/trim state (per-voyage
  loading variation);
- `directional_seas` — added-resistance directionality beyond the current
  form's relative-angle treatment (short-crested vs swell, period dependence);
- `engine_transients` — excess fuel during acceleration/manoeuvring (so
  steady-state segment extraction has something real to reject);
- `hotel_load` — generator fuel independent of propulsion (at-anchor /
  in-port burn);
- `sfoc_curvature` — SFOC load-dependence richer than the fitted form.

**Level 0** = all knobs off = the truth model degenerates to the current
parametric family (within tolerance). This is the self-check: the existing fit
must recover Level 0 within ticket 0.6's acceptance tolerances, tying SYN1's
generator to the already-trusted baseline before any richer level is used.

### Part 2 — Sensor & fault layer (`synth/sensors.py`)

Transforms truth-model output into what instruments would actually report, per
the graceful-degradation tiers (design principle 3):

- per-channel noise (reusing B7's per-source noise conventions and defaults);
- **correlated** error (a miscalibrated fuel-flow meter is biased, not noisy);
- quantisation (pulse-count fuel meters, coarse RPM reporting);
- dropouts, gaps, timestamp jitter, sleep/reboot holes (B5's own named data
  risk, now generatable on demand);
- tier projection: full integration → NMEA + engine fuel rate → NMEA + manual
  daily fuel → noon report. Each tier emits through the **real** existing
  format: capture telemetry rows, B7 canonical import CSV, noon-report-shaped
  daily rows.

### Part 3 — Voyage generator (`synth/voyage.py`) — the "virtual Green Storm"

- A campaign spec: home port, destination set (Plymouth-area wind-farm-shaped
  transits for the CTV; Med itineraries for the displacement vessel), schedule
  (e.g. 2 transits/day × 5 days/week × N weeks), speed/engine-config policy.
- Weather along each voyage from **real** fields via the existing machinery:
  UK/Med pack `GriddedWeatherField`s for forecast-shaped data, the B7 ERA5
  track annotator path for reanalysis-shaped data. No synthetic weather
  invented.
- Output: continuous time-series telemetry per Part 2, plus per-voyage ground
  truth (true parameters, true fuel) stored separately for scoring.
- **Campaign-design knob, first-class:** `identifiability` —
  an *operationally realistic poor* campaign (same transit, same speed, same
  single engine config every day — the realistic CTV failure mode ticket 0.6's
  findings predict) vs a *deliberately varied* campaign (speed/config variation
  runs). Comparing fit quality across the two is the evidence pack for asking
  Green Marine to schedule variation runs — turning a planning argument into a
  measured one.
- **Replay export**: emit voyages as NMEA 2000 frame streams via the B5-sim
  encoder path, so the full stack (gateway → decode → store → import → fit)
  can be rehearsed wire-to-twin with zero hardware.

### Part 4 — Bake-off benchmark definition (`docs/benchmarks/twin-bakeoff.md` + `synth/benchmark.py`)

- **Candidate slate (fixed here; implemented in WP1, not this ticket)** — four
  candidates plus a floor:
  (a) **parametric physics, static refit** (the incumbent `fit/` pipeline);
  (b) **parametric physics + recursive drift states** (Kalman/state-space
  tracking of slowly-varying parameters — fouling and calibration drift as
  *estimated states* with their own confidence; the only candidate with cheap
  per-passage online updating at the edge, and the architecture doc's own
  stated Phase-2 intent, tested now instead of assumed);
  (c) **grey-box: physics core + GP residual** (native uncertainty on what
  physics misses; optional variant: sparse symbolic regression as an
  interpretable residual alternative — one experiment, not a fifth lane);
  (d) **physics-informed neural network** (the flexibility ceiling and the
  Plymouth publication angle);
  floor: **gradient-boosted trees, pure data-driven** — every candidate must
  beat it or explain why it matters anyway. Four lanes is also the deliberate
  maximum: more turns the WP1 gate back into a research programme.
- **Dataset suite**: {vessel type} × {richness level 0/1/2} × {sensor tier} ×
  {campaign identifiability}, generated deterministically from seeds, versioned
  by manifest (not committed wholesale — a generator script + seed manifest is
  the artefact; CI generates small instances).
- **Metrics**, fixed now: held-out **passage**-level fuel RMSE
  (`passage_holdout_split`, B7's own lesson — segment-level holdout flatters
  autocorrelated data); **uncertainty calibration** (empirical coverage of
  stated confidence intervals — the no-invented-numbers principle, made a
  scored metric); data efficiency (error vs weeks-of-data curves); and an
  interpretability checklist (can a naval architect inspect what changed when
  the model updated?).
- **Scored properties, alongside the metrics** (qualitative but recorded per
  candidate, since they decide product fit as much as accuracy does):
  edge-compute cost (fit and inference on modest hardware); **online-update
  capability** (per-passage incremental learning vs batch refit); and
  **transfer readiness** — how naturally the architecture extends to
  hierarchical/sister-ship priors and a second hull (risk #1's named
  mitigation and the fleet-learning future, scored as a property of every
  candidate rather than run as a fifth architecture).
- **Decision rule for the WP1 gate**, agreed here not after results exist: the
  selected architecture must beat the parametric baseline on held-out passage
  RMSE at richness ≥1 *without* degrading calibration below the baseline, at
  the data volume a real 8-week campaign produces. Ties resolve to the simpler
  architecture.
- Explicitly **not in scope**: implementing the grey-box/PINN candidates
  themselves — that is WP1 work, inside the funded project, on this ticket's
  datasets.

## 4. Acceptance criteria

1. Level-0 self-check: existing `fit_twin` pipeline recovers Level-0 datasets
   within 0.6's acceptance tolerances (regression-tied, not re-judged).
2. Richness proof: at Level 1+, the parametric fit shows *measurable,
   structured* residuals (the generator is demonstrably richer than the
   candidate family — otherwise the circularity problem is not solved).
3. A full virtual campaign (≥8 weeks, CTV vessel, realistic-poor
   identifiability) generates, imports through B7 adapters **unmodified**, fits,
   and scores end-to-end in CI-feasible time for a small instance.
4. Replay export round-trips through the B5-sim/capture decode path unchanged.
5. `pytest -m ""` green; `ruff` clean; **zero diff** under `core/`, `fit/`,
   `ingest/`, `capture/`, `api/` (mechanically confirmed) — `synth/` and docs
   only.

## 5. Out of scope (named, not silently dropped)

- Hydrodynamic research fidelity (CFD-grade anything) — Plymouth's rung.
- Plymouth simulator format adapter — remains B7's named follow-up, blocked on
  their format.
- Synthetic weather generation — real fields only, by design.
- The bake-off candidates (grey-box, PINN) and any RL/control work.
- Optimiser/search changes of any kind.

## 6. IP and timing note

Built before CMDC7 project start, this package and the benchmark definitions
are unambiguously **Stingray Background IP** under the collaboration
agreement's Background/Results split (and improvements non-severable from
Background IP remain Stingray's). The same work done after project start is
arguably foreground. Record completion date in this file on merge.

**Implementation completed 2026-11-29** (working tree; merge date to be
recorded on merge).

## 7. Implementation notes, deviations and findings

### What was built

| Part | Module | Notes |
|---|---|---|
| 1 | `synth/truth.py` | One independent implementation (`ParametricTruthVessel`) with three parameter presets: `DisplacementTruthVessel` (the shipped 50m spec's values exactly), `SemiPlaningTruthVessel` (Green Storm-class CTV, 21m waterline, 2x1.1MW, 25kn), `PlaningTruthVessel` (12m, 2x450kW, 32kn). Seven richness knobs; `Richness.level(0/1/2)` presets. Never imports `core.twin`. |
| 2 | `synth/sensors.py`, `synth/records.py` | `SensorConfig` (white/AR(1)/biased/drifting fuel error, quantisation, row and channel dropouts, reboot holes, timestamp jitter, annotation error), presets `ideal`/`flowmeter`/`engine_fuel_rate`. Writers for the exact `MonitoringCsvAdapter`/`ELogbookAdapter`/`NoonReportAdapter` formats. |
| 3 | `synth/voyage.py`, `synth/replay.py` | `CampaignSpec` -> `generate_campaign` over real weather (`ForecastFieldWeather`, `AnnotatedTrackWeather`), optional `RealGeography` navigability assertion; presets `ctv_campaign_spec` (Plymouth Sound -> four offshore sites) and `med_campaign_spec` (Antibes -> three Ligurian hops). Ground truth JSON separate from telemetry. `plan_track`/`write_track_csv` feed the ERA5 annotator. Replay: B5-sim builders -> `RawFrame`s -> real capture decode -> `capture.store`. |
| 4 | `synth/benchmark.py`, `docs/benchmarks/twin-bakeoff.md` | Suite/manifest, the B7 import path, the `Candidate` protocol + candidate (a), metrics (passage RMSE vs truth and vs observed, total-fuel RMSE, coverage/calibration, data-efficiency curve, residual correlation and correlation ratio, envelope error), `wp1_gate_decision`. |

Tests: `tests/test_synth_{truth,sensors,voyage,benchmark,replay,layering}.py`,
61 tests, ~9s, all in the default fast suite (no `slow` marker needed).

### Acceptance criteria, as met

1. **Level-0 self-check**, two halves. (i) Degeneracy: at Level 0, all
   three vessel classes equal `core.twin` to `rel=1e-12` over a 756-point-per-class
   grid (speed, sea state, period, wave direction, heading, engine
   config), with every richness-state input deliberately non-nominal.
   (ii) Recovery: the unmodified fit, run through the full SYN1 path (real
   weather, flowmeter-tier noise/faults, B7 adapters), recovers Level 0
   within 0.6's own bars (max relative prediction error < 15%, holdout
   RMSE < 0.3 mean fuel). It's checked on the *off-design envelope*, not
   just where the campaign sailed. Measured: CTV 1.1%, displacement 7.5%
   max envelope error (seed 1); seeds 2-3: 1.1% / 1.9-3.7%.
2. **Richness proof**, with ideal sensors so nothing but truth-model
   richness is in play. Level 1's held-out RMSE is 38-58x Level 0's
   (seeds 1-5). The residuals are *structured*: fouling-only residuals
   correlate with the hidden days-since-clean at r = -0.55..-0.74, and
   trim/loading-only with displacement at r = -0.49..-0.66. The hull
   regime is non-monotone (linear |r| <= 0.26) but speed band explains
   41-71% of residual variance (eta^2).
3. **8-week realistic-poor CTV campaign** (80 passages): generate, write
   per-passage monitoring CSVs, import through the unmodified B7 adapters,
   fit, score. About 0.5s; the test budget is 30s.
4. **Replay round trip**: every channel round-trips through the B5-sim
   encoder and the real `capture.pgn`/`capture.service` decode within PGN
   resolution, including fast-packet 127489 per engine instance.
5. `ruff` clean. **Zero diff under `core/`, `fit/`, `ingest/`, `capture/`,
   `api/` from this ticket.** The working tree's pre-existing,
   uncommitted ticket-P1 `api/` changes are unrelated and were left
   untouched. `tests/test_synth_layering.py` checks the dependency
   direction mechanically. `pyproject.toml`'s wheel package list gained
   `synth`.

### Deviations from the plan (each deliberate)

- **`hull_regime` is a seventh knob**, not a fixed vessel-class
  property. Otherwise "Level 0 = the parametric family" would only hold
  for the displacement hull: a semi-planing curve is, by construction,
  outside the family. Gating it keeps the self-check meaningful for
  every class.
- **Layering is refined, not loosened.** The generator modules (`truth`,
  `records`, `sensors`, `voyage`) are core-only, as planned. The two
  *consumer-side* modules necessarily reach one package further:
  `replay` -> `capture` (the B5-sim encoder the plan names) and
  `benchmark` -> `fit` (candidate (a) *is* the fit pipeline). Nothing
  outside `synth/` imports `synth`.
- **Wind drag lives under `directional_seas`.** It's the family's other
  environmental blind spot (no wind term at all). It was folded into
  the nearest knob rather than adding an eighth.
- **The CTV's push-on at a turbine** (high thrust at ~zero speed, a
  steady-looking segment the family can't explain) is implemented but
  **off by default** (`CampaignSpec.push_on_at_station`). It's a
  real-data hazard that needs an operating-mode filter, which is WP1
  work, and it would otherwise contaminate the Level-0 self-check.
- **The Med preset avoids Bonifacio.** Fixed polylines can't thread the
  Lavezzi islets (they need the optimiser's lateral offsets; CLAUDE.md's
  Bonifacio gotcha). The Med destinations are three open-water Ligurian
  hops, all checked against the med pack's `RealGeography`.
- **The noon-report tier is generated but not scoreable.** It can't
  reach a fit through unmodified B7 code until B7's named ERA5 row join
  exists. `import_campaign` refuses it with that reason.
- **Hybrid/diesel-electric powertrain**: not built, as planned (named,
  optional Level-2 extension).

### Findings (real, surfaced by building this; none fixed here)

1. **[FIXED by ticket T1, 2026-11-29] `core.twin`'s wave-direction convention labels head seas as the
   low-resistance case.** `encounter_angle_deg` returns 0 when heading
   equals the wave-*from* direction. Physically that's waves on the bow,
   i.e. head seas. Yet `added_power_kw`'s angle factor scales from
   `following_factor` at 0 up to `head_factor` at 180, and `motion`'s
   `head_bonus` fires above 150. So the model's "head" is physically
   following seas. The docstring says it was ported unchanged from the
   demo, including this convention, and nothing in the repo discusses it
   further. `fit/` can partly absorb it (head/following factors are free
   parameters, bounds 0-5), but the shipped default spec and the
   optimiser's heading-vs-waves costs inherit it. **Recommend its own
   ticket before Phase 1 fitting.** It touches `core.twin` (cost model,
   optimiser freeze) and every regression expectation built on it. The
   truth model reproduces the convention, so the Level-0 self-check holds
   and `directional_seas` isolates directional richness rather than
   mixing in a convention flip.
2. **[FIXED by ticket E1, 2026-11-29] `capture.store` loses all but one engine's fuel rate on a
   multi-engine vessel.** The table key is `(timestamp, source_pgn)` and
   the engine instance isn't recorded, so two PGN 127489 frames at one
   instant `INSERT OR REPLACE` each other. Green Storm is twin-engine.
   Pinned by `tests/test_synth_replay.py::test_capture_store_collapses_multi_engine_rows_known_gap`,
   so a fix flips that test deliberately. **Needs a capture ticket before
   the CTV installation.**
3. **On a realistic-poor campaign, held-out passage RMSE badly
   flatters.** At Level 1 the CTV's poor campaign scores 2.1% relative
   RMSE (better than the varied campaign's 5.7%), while its off-design
   envelope error is 44% max / 21% mean against varied's 8% / 4% (seeds
   1-5 consistent). Held-out passages revisit the one trained operating
   point. This is the measured case for variation runs, and a warning
   against quoting a poor campaign's RMSE as twin accuracy.
   `docs/benchmarks/twin-bakeoff.md` Sec 6-7 carry it into the bake-off
   (envelope error reported; whether it gates is open for review).
4. **The baseline's stated 90% intervals under-cover**: 0.80-0.88
   empirical coverage on the CI instances. Its single error band from an
   internal holdout is optimistic once truth is richer than the family.
5. **The committed weather is calm**: UK pack npz Hs 0.14-0.59m, one 48h
   cycle. The suite needs a real cycle archive or ERA5 annotation before
   the scored WP1 run, or added-resistance richness barely shows
   (`docs/benchmarks/twin-bakeoff.md` Sec 2).
6. **Nothing in `fit/` reads `capture.store`.** B7's adapters are
   file-based, so the wire-to-twin rehearsal currently stops at the
   store. Named in `synth/replay.py`, not built (it would be new `fit/`
   code).
