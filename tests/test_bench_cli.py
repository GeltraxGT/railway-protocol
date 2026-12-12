"""Slice B tests: SPEC presence, bench/CLI refusal without core,
aggregation logic with an injected fake simulate, and (once Slice A
core is merged) live sim/demo smoke tests.

Run from repo root: python -m unittest discover -s tests -v
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BENCH_PY = REPO_ROOT / "bench" / "bench.py"
CLI = REPO_ROOT / "bin" / "railway"
RESULTS = REPO_ROOT / "bench" / "results.json"


def load_bench_module():
    spec = importlib.util.spec_from_file_location("railway_bench", BENCH_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BENCH = load_bench_module()


def core_present():
    try:
        BENCH.load_core()
    except BENCH.CoreAbsent:
        return False
    return True


CORE_PRESENT = core_present()


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True, text=True, cwd=REPO_ROOT, timeout=120,
    )


def run_bench_script(*args):
    return subprocess.run(
        [sys.executable, str(BENCH_PY), *args],
        capture_output=True, text=True, cwd=REPO_ROOT, timeout=300,
    )


class Spec(unittest.TestCase):
    def test_spec_exists_and_is_honestly_labelled(self):
        text = (REPO_ROOT / "SPEC.md").read_text(encoding="utf-8")
        self.assertIn("NOT an", text)
        self.assertIn("IETF", text)
        for topic in (
            "block section", "route locking", "timetable slot",
            "aging", "deadlock", "priority inflation",
            "timetable gaming", "Honest limits", "simulation",
        ):
            self.assertIn(topic.lower(), text.lower(), topic)
        # Mapping to request scheduling is required by CONTRACT.md.
        for term in ("exclusive lock", "latency-critical", "resource shard"):
            self.assertIn(term, text)


class BenchLogic(unittest.TestCase):
    def test_run_bench_covers_policies_scenarios_seeds_and_averages(self):
        calls = []

        def fake_simulate(policy, scenario, seed=42, ticks=None):
            calls.append((policy, scenario, seed))
            # Deterministic fixture values, test-only: mean over seeds
            # 1..5 of `completed` must be 3.0.
            return {"completed": seed, "mean_delay": 2.0, "deadlocks": 0}

        doc = BENCH.run_bench(
            fake_simulate, ["light", "rush_hour"], seeds=[1, 2, 3, 4, 5]
        )
        self.assertEqual(doc["policies"], ["fifo", "priority", "railway"])
        self.assertEqual(doc["scenarios"], ["light", "rush_hour"])
        self.assertEqual(len(calls), 3 * 2 * 5)
        cell = doc["results"]["railway"]["light"]
        self.assertEqual(len(cell["runs"]), 5)
        self.assertEqual(cell["mean"]["completed"], 3.0)
        self.assertEqual(cell["mean"]["mean_delay"], 2.0)
        self.assertTrue(doc["simulation_only"])

    def test_run_bench_rejects_fewer_than_five_seeds(self):
        with self.assertRaises(ValueError):
            BENCH.run_bench(lambda *a, **k: {}, ["light"], seeds=[1, 2, 3])

    def test_parse_seeds(self):
        self.assertEqual(BENCH.parse_seeds("1,2,3,4,5"), [1, 2, 3, 4, 5])
        with self.assertRaises(Exception):
            BENCH.parse_seeds("1,2,3")
        with self.assertRaises(Exception):
            BENCH.parse_seeds("1,1,2,3,4")
        with self.assertRaises(Exception):
            BENCH.parse_seeds("a,b,c,d,e")


@unittest.skipIf(CORE_PRESENT, "core merged: refusal path no longer applies")
class RefusalWithoutCore(unittest.TestCase):
    """Slice B lands before/without Slice A core: refuse, never fabricate."""

    def test_bench_script_refuses_exit2_and_writes_no_file(self):
        before = RESULTS.read_bytes() if RESULTS.exists() else None
        proc = run_bench_script()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("refusing", proc.stderr.lower())
        after = RESULTS.read_bytes() if RESULTS.exists() else None
        self.assertEqual(before, after, "bench must not create/modify results")

    def test_cli_demo_sim_bench_refuse_gracefully_exit2(self):
        for args in (["demo"], ["sim"], ["bench"],
                     ["sim", "--policy", "fifo", "--scenario", "light"]):
            proc = run_cli(*args)
            self.assertEqual(proc.returncode, 2, f"{args}: {proc.stdout}{proc.stderr}")
            self.assertIn("refusing", proc.stderr.lower(), args)


class CliUsage(unittest.TestCase):
    def test_help_exit0(self):
        proc = run_cli("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for word in ("demo", "bench", "sim"):
            self.assertIn(word, proc.stdout)

    def test_no_command_exit2(self):
        self.assertEqual(run_cli().returncode, 2)

    def test_unknown_command_exit2(self):
        self.assertEqual(run_cli("frobnicate").returncode, 2)

    def test_bench_too_few_seeds_exit2(self):
        # argparse validation fires before any core check.
        self.assertEqual(run_cli("bench", "--seeds", "1,2").returncode, 2)
        self.assertEqual(run_bench_script("--seeds", "1,2").returncode, 2)


@unittest.skipUnless(CORE_PRESENT, "core absent: live paths covered by refusal tests")
class LiveCore(unittest.TestCase):
    def test_sim_exit0(self):
        proc = run_cli("sim", "--policy", "railway",
                       "--scenario", "light", "--ticks", "200")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("simulation only", proc.stdout)

    def test_demo_exit0_lists_all_policies(self):
        proc = run_cli("demo", "--scenario", "light", "--ticks", "200")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for policy in ("fifo", "priority", "railway"):
            self.assertIn(policy, proc.stdout)

    def test_unknown_policy_and_scenario_exit2(self):
        self.assertEqual(run_cli("sim", "--policy", "warp").returncode, 2)
        self.assertEqual(run_cli("sim", "--scenario", "warp").returncode, 2)

    def test_bench_writes_results_to_given_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "results.json"
            proc = run_bench_script("--out", str(out), "--ticks", "200")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(doc["seeds"]), 5)
            for policy in ("fifo", "priority", "railway"):
                self.assertIn(policy, doc["results"])
                for scenario in doc["scenarios"]:
                    self.assertEqual(
                        len(doc["results"][policy][scenario]["runs"]),
                        len(doc["seeds"]),
                    )


if __name__ == "__main__":
    unittest.main()
