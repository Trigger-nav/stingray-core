"""SYN1 dependency rules (docs/plans/ticket-SYN1.md Sec 2), checked
mechanically by parsing imports rather than trusting convention:

1. Nothing outside `synth/` imports `synth`.
2. The generator modules (truth/records/sensors/voyage) import only
   `core/` among first-party packages -- and the truth model never
   touches `core.twin`'s cost physics, directly or via the voyage
   generator that drives it.
3. Only the consumer-side modules reach further: `synth.replay` ->
   `capture`, `synth.benchmark` -> `fit` (and `core.twin`, as candidate
   (a)'s prediction physics).
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FIRST_PARTY = {"core", "fit", "ingest", "capture", "api", "synth", "deploy"}
GENERATOR_MODULES = ("truth", "records", "sensors", "voyage")


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def test_nothing_outside_synth_imports_synth():
    offenders = []
    for pkg in ("core", "fit", "ingest", "capture", "api", "deploy"):
        for path in (REPO / pkg).rglob("*.py"):
            if any(n == "synth" or n.startswith("synth.") for n in _imports(path)):
                offenders.append(str(path.relative_to(REPO)))
    assert offenders == []


def test_generator_modules_depend_on_core_only_and_never_on_core_twin():
    for mod in GENERATOR_MODULES:
        imports = _imports(REPO / "synth" / f"{mod}.py")
        first_party = {n.split(".")[0] for n in imports} & FIRST_PARTY
        assert first_party <= {"core", "synth"}, (mod, first_party)
        assert not any(n == "core.twin" or n.startswith("core.twin.") for n in imports), mod
        assert not any(n in {"core.legs", "core.optimiser"} for n in imports), mod


def test_consumer_modules_reach_only_their_one_package():
    replay = {n.split(".")[0] for n in _imports(REPO / "synth" / "replay.py")} & FIRST_PARTY
    bench = {n.split(".")[0] for n in _imports(REPO / "synth" / "benchmark.py")} & FIRST_PARTY
    assert replay <= {"capture", "synth"}
    assert bench <= {"core", "fit", "synth"}
