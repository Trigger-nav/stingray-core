# Ticket T1 — Fix the wave-encounter direction convention in `core/twin.py`

Status: **done (2026-11-29)**. Results, every changed expectation, and the new reference
numbers are in §7. Priority: **blocker for any real-data
fitting** (CMDC7 WP1, Phase-1 ticket 1.5) — fitting real telemetry against an
inverted convention would force physically-motivated priors
(`head_factor > following_factor`) to fight the data. This is the one known
cost-model defect under the optimiser freeze; it gets its own ticket precisely
because it touches the freeze's protected surface and every regression
expectation built on it.

## 1. The defect (verified against the code, SYN1 finding #1)

`encounter_angle_deg(heading_deg, from_deg)` returns **0 when the heading
equals the wave-FROM direction** — a vessel steaming *into* the oncoming waves,
i.e. physically **head seas** — and 180 when waves are from astern (following
seas). But every consumer treats large angles as head seas:

- `added_power_kw`: `angle_factor = following_factor + (head_factor −
  following_factor) · enc_norm^1.6` — applies `following_factor` at enc=0
  (physical head seas) and `head_factor` at enc=180 (physical following seas);
- `motion`: `head_bonus` fires for `enc > head_bonus_threshold_deg` (150°) —
  i.e. in physical following seas;
- `wear`: `slam_event` requires `enc > slamming_encounter_angle_deg` — slamming
  charged in following seas, never in head seas.

Net effect: the model systematically charges head-sea costs to following seas
and vice versa. Ported unchanged from the demo (its own docstring says so);
internally self-consistent, so nothing failed — the ingest side's wave-FROM
convention is empirically verified correct (tickets 0.5/B7) and unchanged; the
defect is entirely in how `core/twin.py` consumes it.

## 2. The fix — one definition changes, consumers stay put

Redefine `encounter_angle_deg` to the standard naval-architecture convention:
**180° = head seas, 0° = following seas** (the angle between the heading and
the direction waves travel *toward*):

```
return 180.0 - abs(((heading_deg - from_deg) % 360 + 540) % 360 - 180)
```

With that, every existing consumer — `angle_factor` rising toward 180,
`head_bonus` above 150°, slamming above its threshold — becomes physically
correct **unchanged**. One function body changes in `core/`; the docstring is
rewritten to state the convention explicitly with a worked example (heading
000°, waves from 000° → enc 180° → head seas). Do **not** fix it by editing
the three consumers instead: that spreads the convention decision across four
sites and inverts the meaning of the spec parameters' names.

`fit/added_resistance.py` consumes the same function — re-read it and confirm
no second compensation exists (none is expected; the fit was only ever run on
twin-generated synthetic data, which flips consistently with this change).
Wind: `added_power_kw` is wave-only; confirm by inventory that no other
`encounter_angle_deg` call site exists outside twin/fit (grep, recorded in the
ticket doc).

## 3. Lockstep changes (the convention is shared by construction)

- **`synth/truth.py`** deliberately reproduces the inverted convention so its
  Level-0 degeneracy check holds (SYN1 gotcha). Flip it in the same commit;
  `tests/test_synth_truth.py`'s 1e-12 equality check is the guard that both
  sides moved together. The truth model's own angle handling gets the same
  explicit-docstring treatment.
- **`fit/synthetic.py` / SYN1 datasets**: regenerate any committed fixture
  expectations derived from wave direction (inventory first; most fixtures are
  generated in-test, not committed).

## 4. Regression expectations — re-derive physically, don't just re-record

Inventory every test asserting on wave-direction-dependent behaviour (grep
`wave_from`, `mistral`, `lee`, `comfort`, `slam`): for each, decide from
physics what the expectation *should* be under the corrected convention, then
confirm the code produces it. The named high-risk cases:

- `test_optimiser_regression.py`'s mistral/comfort lee-side routing — under
  the old convention this may have passed for a symmetric or wrong reason;
  state the physically-expected side explicitly in the test's own comment.
- Slamming/overload constraint tests (`test_optimiser_constraints.py`,
  `test_legs.py`, `test_twin.py`) — thresholds now bind in head seas.
- The recorded acceptance numbers (S1/L1/L2/W1's Med 13555.35/15721.78/17026.16
  and UK 1.0412 etc.) **will change** — this ticket re-runs both acceptance
  passages and records new reference numbers in its own doc, with the old ones
  kept alongside for the audit trail. Downstream docs that quote the old
  numbers get a one-line "superseded by T1" note, not silent edits (the L2/W1
  precedent).

## 5. Acceptance criteria

1. Physical sanity test, new: at identical Hs/period/speed, head seas
   (heading into wave-from) cost strictly more fuel, more motion, and can slam;
   following seas cannot — asserted directly against `VesselTwin` for the
   shipped spec.
2. The corrected mistral/comfort routing test passes with its expectation
   stated from physics in-code.
3. SYN1 Level-0 degeneracy still at 1e-12 (both implementations flipped).
4. Full `pytest -m ""` green after the expectation re-derivation; every changed
   expectation individually justified in the ticket doc (no blanket
   re-recording).
5. Fresh Med + UK acceptance runs with new reference numbers recorded; demo
   spot-check (routes should now favour the physically sheltered side —
   a real-browser look, B2's verification precedent).
6. `CLAUDE.md` gotcha updated: SYN1's finding #1 marked fixed, with the new
   convention stated.

## 6. Out of scope

- Any other cost-model change (freeze otherwise intact; this is a correction,
  not a feature).
- Re-tuning `added_resistance`/comfort coefficient *values* — they remain the
  demo's synthetic constants pending real fitting; only the angle convention
  moves.
- Wind-drag modelling (absent in `core/twin.py` today; stays absent).

## 7. Implementation record (2026-11-29)

### The change

`core/twin.py`'s `encounter_angle_deg` body is now
`180.0 - abs(((heading_deg - from_deg) % 360 + 540) % 360 - 180)`, with its
docstring stating the convention (180 = head, 0 = following) and a worked
example. No consumer changed. `synth/truth.py`'s `_family_encounter_deg`
flipped identically in the same change, and its module docstring now
states the convention.

**Call-site inventory** (grep, `core fit synth api ingest capture
prototype tests`): `encounter_angle_deg` is defined once, in `core/twin.py`,
and called only by `added_power_kw`, `motion` and `wear` in the same
module. `fit/` reaches it only through `VesselTwin.fuel_rate`
(`fit/calm_resistance.py`, `fit/added_resistance.py`, `fit/validate.py`),
so there was no second compensation to remove. `synth/truth.py` had its
own deliberate mirror (now flipped). Nothing in `api/`, `ingest/` or the
demo HTML computes an encounter angle.

### What the first full run caught (`pytest -m ""` with only `core/twin.py` changed)

Exactly seven failures, the predicted set, nothing else:

| Failure | Cause | Resolution |
|---|---|---|
| `test_synth_truth.py::test_level0_is_the_parametric_family_for_every_vessel_class` ×3 | `synth.truth` not yet flipped. This is SYN1's 1e-12 guard catching a one-sided change, exactly its job | Flipped `_family_encounter_deg` in lockstep. Back to 1e-12 equality |
| `test_twin.py::test_encounter_angle_convention` | Asserted the old values | Re-derived: from 0 at heading 0 → 180 (head), from 180 → 0 (following); added a wrap-around case (heading 350, from 010 → 160) |
| `test_twin.py::test_wear_slam_event_triggers_above_policy_thresholds` | Used waves from 180 at heading 0, physically following seas, to mean "head seas" | Waves from 0 at heading 0 (physical head seas) |
| `test_fit_added_resistance.py::test_head_seas_predicted_to_cost_more_fuel_than_following_seas` | Its comment documented the inverted labels | Headings relabelled: heading 0 into waves from 0 is head, heading 180 is following. The assertion (head > following) is unchanged |
| `test_optimiser_regression.py::test_slamming_speed_is_pruned_outright_not_downranked` | `_ConstantRoughHeadSeas` used waves from 330 (NNW), following seas for these SE-bound corridors | Waves from 150 (SSE), physical head seas. 150 = 330 − 180, so every leg's encounter angle is identical to before and the test's geometry is unchanged, now for the right reason |

### Expectations re-derived although they passed

- **`test_mistral_high_comfort_routes_lee_side`** passed unchanged. I
  checked why rather than accepting it. The mistral sea is from 315 and
  both corridors steer roughly SE, so measured encounter angles are 2–54°
  (following to quartering) on *both* sides. Direction never discriminated
  the sides. Sea state does: mean Hs along the E route is 1.21m against
  2.47m along the W route, because of Corsica's lee. The test's docstring
  now states this. It passed before and after T1 for the same sea-state
  reason.
- **`fit/synthetic.py` / `tests/test_fit_acceptance.py`** (ticket 0.6's
  fixture: heading 180, waves from 0). Self-consistent, so it would have
  passed regardless. Under the old formula it sat at encounter 180, the
  `head_factor` end. Under the new one the same numbers would silently move
  it to encounter 0, the `following_factor` end, a ~4× weaker
  added-resistance signal. `DEFAULT_WAVE_FROM_DEG` and the acceptance
  test's evaluation weather moved to 180, so the fixture keeps probing head
  seas.
- **Left as-is, deliberately**: `tests/test_fit_calm_resistance.py` /
  `tests/test_fit_validate.py` hand-built segments (heading 180, waves from
  0) are calm-water tests where direction carries no intent, and they are
  self-consistent. `test_motion_beam_seas_worse_than_aligned_or_opposed`
  is symmetric about beam (sin²), so it's unaffected; its comment was
  updated to the new labels.

### Reference numbers: re-run, old ones kept

Same scenarios as S1/W1, pace = comfort = 50, real geography, committed
weather. The pre-T1 column was produced in the same process by
monkeypatching the old formula back into `core.twin`, and it reproduces
every previously recorded number exactly, which confirms the comparison is
like-for-like.

**Med, Antibes → Porto Cervo** (`ecmwf_western_med.npz`, speeds 12/14 kn):

| | pre-T1 (S1/L1/L2/W1 record) | post-T1 |
|---|---|---|
| 1st | Lattice route, W, 14kn, **13555.35**, comfort 0.47 | West via Bonifacio (corridor DP), W, 14kn, **13475.69**, comfort 0.35 |
| 2nd | Lattice route, E, 14kn, 15721.78 | West via Bonifacio, W, 12kn, 14572.79 |
| 3rd | East of Corsica, E, 12kn, 17026.16 | Lattice route, E, 14kn, 15753.36, comfort 0.63 |
| baseline fuel | 4285.1 kg | 4284.9 kg |

**UK, Plymouth → Falmouth** (`weather_uk_sw.npz`, 10 kn, t0 = 6h):

| | pre-T1 | post-T1 |
|---|---|---|
| Lattice route, 10kn | score **3378.85**, fuel 506.3, comfort 0.11, detour **1.0412** | score **3380.30**, fuel 507.2, comfort 0.15, detour **1.0412** |

What the shifts mean physically:

- **UK**: the committed sea is from the W (Hs-weighted mean 270°) and the
  passage heads roughly W, so it's physically **head seas**. The old code
  costed it as following seas (encounter ~15°, now ~165°). Fuel and
  comfort cost rise slightly. The magnitude is small only because mean Hs
  is 0.26m (added resistance ∝ Hs²). The route itself is unchanged.
- **Med**: the sea is from the WSW (237°), mean Hs 0.43m, near-beam to
  quartering on most legs of a SE-bound passage. The re-labelling shifts
  per-leg costs at second order. The top pick stays W at 14kn and gets
  0.6% cheaper. The W corridor-DP route now beats the W lattice route, and
  a second W speed displaces the E corridor candidate from the top 3.
  Recorded as measured, not over-explained.
- Both effects grow sharply on real sea states. These committed fields are
  calm (SYN1 finding 5).

**SYN1 bake-off reference table** (`docs/benchmarks/twin-bakeoff.md` §6):
re-run, since `synth.truth` flipped too. Every change is within
±0.25 kg/h and ±0.02 coverage, with no conclusion affected.

### Acceptance criteria

1. Physical sanity test: added as
   `tests/test_twin.py::test_head_seas_cost_more_than_following_seas_physically`.
   At identical Hs/period/speed, head seas cost strictly more fuel and
   motion and slam; following seas can't slam.
2. The mistral routing test passes with its expectation derived from
   physics in its docstring (above).
3. SYN1 Level-0 degeneracy is back to 1e-12 for all three vessel classes,
   with both implementations flipped.
4. Full `pytest -m ""` green, each changed expectation justified above.
5. Fresh Med and UK reference numbers are recorded above. **The demo
   real-browser spot-check was not done.** The hosted demo runs against
   the production API, whose deployed binary predates T1, so a meaningful
   look needs a redeploy (or a local API + demo session). It's left as an
   explicit follow-up step for the next deploy rather than claimed.
6. `CLAUDE.md`: SYN1 finding #1 is marked fixed, with the new convention
   stated.

"Superseded by T1" notes were added to the head of `docs/plans/ticket-S1.md`,
`ticket-L1.md`, `ticket-L2.md` and `ticket-W1.md`. The old numbers are
kept, not edited.
