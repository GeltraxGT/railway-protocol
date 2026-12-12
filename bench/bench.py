#!/usr/bin/env python3
"""Railway Protocol benchmark: all policies x scenarios x >=5 seeds.

Simulation only. Writes bench/results.json with per-seed metrics from the
core simulation plus per-(policy, scenario) means computed from those
runs. If the core simulation (Slice A: railway/core.py, railway/sim.py)
is absent, this refuses: exit 2 and no results file is created or
modified. No numbers are ever fabricated.

Usage:
    python3 bench/bench.py [--seeds 42,43,44,45,46] [--ticks N]
                           [--out PATH]

Exit codes: 0 = results written, 2 = refused (core absent / invalid
configuration), 1 = runtime error while simulating.
"""
import argparse
import importlib
import inspect
import json
import statistics
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "bench" / "results.json"
POLICIES = ["fifo", "priority", "railway"]
# Fallback scenario names from CONTRACT.md; the core's SCENARIOS wins
# when present so the bench tracks the merged core exactly.
FALLBACK_SCENARIOS = [
    "light",
    "rush_hour",
    "single_track_bottleneck",
    "disruption",
    "freight_surge",
]
DEFAULT_SEEDS = [42, 43, 44, 45, 46]
MIN_SEEDS = 5


class CoreAbsent(Exception):
    """The core simulation is not importable; bench must refuse."""


def load_core():
    """Return (simulate, scenario_names) from the core, or raise CoreAbsent.

    Slice A owns railway/core.py, railway/sim.py and railway/__init__.py;
    the contract fixes simulate(...) and SCENARIOS but not which module
    re-exports them, so probe sim, then core, then the package.
    """
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    simulate = None
    scenarios = None
    errors = []
    for name in ("railway.sim", "railway.core", "railway"):
        try:
            module = importlib.import_module(name)
        except Exception as exc:  # absent or broken: record, keep probing
            errors.append(f"{name}: {exc.__class__.__name__}: {exc}")
            continue
        if simulate is None and callable(getattr(module, "simulate", None)):
            simulate = module.simulate
        if scenarios is None and getattr(module, "SCENARIOS", None) is not None:
            scenarios = module.SCENARIOS
        if simulate is not None and scenarios is not None:
            break
    if simulate is None:
        raise CoreAbsent(
            "core simulation not found (looked for simulate() in "
            "railway.sim, railway.core, railway). Slice A core must be "
            "merged before benchmarking; refusing to fabricate results. "
            + ("; ".join(errors) if errors else "")
        )
    if scenarios is None:
        scenario_names = list(FALLBACK_SCENARIOS)
    elif isinstance(scenarios, dict):
        scenario_names = list(scenarios.keys())
    else:
        scenario_names = list(scenarios)
    if not scenario_names:
        raise CoreAbsent("core SCENARIOS is empty; refusing to benchmark")
    return simulate, scenario_names


def call_simulate(simulate, policy, scenario, seed, ticks=None):
    """Call simulate honouring its signature (ticks is optional)."""
    kwargs = {"seed": seed}
    if ticks is not None:
        try:
            params = inspect.signature(simulate).parameters
        except (TypeError, ValueError):
            params = {}
        if "ticks" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            kwargs["ticks"] = ticks
    result = simulate(policy, scenario, **kwargs)
    if not isinstance(result, dict):
        raise TypeError(
            f"simulate({policy!r}, {scenario!r}) returned "
            f"{type(result).__name__}, expected dict of metrics"
        )
    return result


def aggregate(runs):
    """Mean of every numeric metric across per-seed runs."""
    keys = []
    for run in runs:
        for key in run["metrics"]:
            if key not in keys:
                keys.append(key)
    means = {}
    for key in keys:
        values = [
            run["metrics"][key]
            for run in runs
            if isinstance(run["metrics"].get(key), (int, float))
            and not isinstance(run["metrics"].get(key), bool)
        ]
        if values:
            means[key] = statistics.fmean(values)
    return means


def run_bench(simulate, scenario_names, seeds, ticks=None, policies=None):
    """Run policies x scenarios x seeds; return the results document."""
    if len(seeds) < MIN_SEEDS:
        raise ValueError(
            f"bench requires >= {MIN_SEEDS} seeds, got {len(seeds)}"
        )
    results = {}
    for policy in policies or POLICIES:
        results[policy] = {}
        for scenario in scenario_names:
            runs = []
            for seed in seeds:
                metrics = call_simulate(simulate, policy, scenario, seed, ticks)
                runs.append({"seed": seed, "metrics": metrics})
            results[policy][scenario] = {
                "runs": runs,
                "mean": aggregate(runs),
            }
    return {
        "simulation_only": True,
        "policies": list(policies or POLICIES),
        "scenarios": list(scenario_names),
        "seeds": list(seeds),
        "ticks": ticks,
        "results": results,
    }


def parse_seeds(text):
    try:
        seeds = [int(part) for part in text.split(",") if part.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"seeds must be comma-separated integers, got {text!r}"
        )
    if len(seeds) < MIN_SEEDS:
        raise argparse.ArgumentTypeError(
            f"bench requires >= {MIN_SEEDS} seeds, got {len(seeds)}"
        )
    if len(set(seeds)) != len(seeds):
        raise argparse.ArgumentTypeError("seeds must be distinct")
    return seeds


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Railway Protocol benchmark (simulation only): "
        "all policies x scenarios x >=5 seeds -> bench/results.json. "
        "Refuses (exit 2, no file) if the core simulation is absent."
    )
    parser.add_argument(
        "--seeds",
        type=parse_seeds,
        default=list(DEFAULT_SEEDS),
        help="comma-separated seeds, at least 5 (default: %(default)s)",
    )
    parser.add_argument(
        "--ticks",
        type=int,
        default=None,
        help="tick cap passed to simulate() if it accepts one",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help="results path (default: bench/results.json)",
    )
    args = parser.parse_args(argv)

    try:
        simulate, scenario_names = load_core()
    except CoreAbsent as exc:
        print(f"bench: refusing: {exc}", file=sys.stderr)
        return 2

    try:
        document = run_bench(simulate, scenario_names, args.seeds, args.ticks)
    except Exception as exc:
        print(f"bench: simulation failed: {exc.__class__.__name__}: {exc}",
              file=sys.stderr)
        return 1

    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"bench: cannot write {args.out}: {exc}", file=sys.stderr)
        return 1

    print(
        f"bench: wrote {args.out} "
        f"({len(document['policies'])} policies x "
        f"{len(document['scenarios'])} scenarios x "
        f"{len(document['seeds'])} seeds, simulation only)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
