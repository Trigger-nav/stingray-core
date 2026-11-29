"""Synthetic truth-model & voyage generator (ticket SYN1) -- the WP1
architecture bake-off's data foundation ("virtual Green Storm").

Dependency direction (`docs/plans/ticket-SYN1.md` Sec 2): `synth.truth`/
`synth.sensors`/`synth.voyage` depend one-way on `core/` only -- geometry,
weather sampling, `VesselSpec` shapes -- and **never on `core.twin`'s cost
physics** (the truth model is an independent implementation, or the
circularity this package exists to remove would be rebuilt one layer
down). The two consumer-side modules reach further, one way:
`synth.replay` drives `capture/`'s real B5-sim encoder, `synth.benchmark`
drives `fit/`'s real pipeline as the reference candidate. Nothing outside
`synth/` (and its tests) ever imports `synth` -- generated data reaches
`fit/`/`capture/` only through their real, unmodified file/frame
boundaries, so the pipelines under test can't know it's synthetic.
`tests/test_synth_layering.py` checks both directions mechanically.
"""
