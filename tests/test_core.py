"""Core simulation tests: safety invariant, deadlock, determinism, metrics."""

import unittest

from railway import (
    POLICIES,
    SCENARIOS,
    Network,
    Train,
    check_block_safety,
    default_network,
    free_flow_arrival,
    generate_demand,
    simulate,
)

METRIC_KEYS = {
    "completed", "spawned", "throughput_per_100ticks", "mean_delay",
    "p95_delay", "express_mean_delay", "local_mean_delay", "local_max_wait",
    "deadlocks", "stuck", "signal_waits", "block_utilisation",
}


class Model(unittest.TestCase):
    def test_default_network(self):
        net = default_network()
        self.assertEqual(net.stations, 9)
        self.assertEqual(net.n_blocks, 8)
        self.assertEqual(net.stretches(), [(3, 4)])
        self.assertTrue(net.is_single(3))
        self.assertFalse(net.is_single(2))
        self.assertEqual(net.stretch_of(4), (3, 4))
        self.assertIsNone(net.stretch_of(0))

    def test_train_direction_and_blocks(self):
        east = Train(0, "local", 1, 6, 0)
        west = Train(1, "express", 6, 1, 0)
        self.assertEqual(east.direction, 1)
        self.assertEqual(east.blocks(), [1, 2, 3, 4, 5])
        self.assertEqual(west.direction, -1)
        self.assertEqual(west.blocks(), [5, 4, 3, 2, 1])

    def test_free_flow_arrival(self):
        # Local: 8 blocks * 6 ticks + 7 intermediate dwells * 3.
        self.assertEqual(free_flow_arrival(Train(0, "local", 0, 8, 10)), 79)
        # Express: 8 * 4 + dwells only at stations 3 and 6 (2 each).
        self.assertEqual(free_flow_arrival(Train(0, "express", 0, 8, 0)), 36)
        # Freight: 8 * 10 + 7 dwells * 1.
        self.assertEqual(free_flow_arrival(Train(0, "freight", 8, 0, 0)), 87)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            Train(0, "maglev", 0, 8, 0)
        with self.assertRaises(ValueError):
            Train(0, "local", 3, 3, 0)
        with self.assertRaises(ValueError):
            Network(stations=4, single_track={7})
        with self.assertRaises(ValueError):
            simulate("teleport", "light")
        with self.assertRaises(ValueError):
            simulate("fifo", "bank_holiday")
        with self.assertRaises(ValueError):
            generate_demand("bank_holiday")


class SafetyInvariant(unittest.TestCase):
    def test_checker_rejects_violations(self):
        net = default_network()
        # Single-track block with opposing trains.
        with self.assertRaises(AssertionError):
            check_block_safety({3: [(1, 1), (2, -1)]}, net)
        # Single-track block with two same-direction trains.
        with self.assertRaises(AssertionError):
            check_block_safety({4: [(1, 1), (2, 1)]}, net)
        # Double-track block with two same-direction trains.
        with self.assertRaises(AssertionError):
            check_block_safety({0: [(1, 1), (2, 1)]}, net)
        # Double-track block with opposing trains is legal.
        check_block_safety({0: [(1, 1), (2, -1)], 3: [(3, -1)]}, net)

    def test_trace_never_violates_safety(self):
        net = default_network()
        for policy in POLICIES:
            metrics = simulate(
                policy, "single_track_bottleneck", seed=42, trace=True
            )
            self.assertTrue(metrics["trace"])
            for snapshot in metrics["trace"]:
                check_block_safety(snapshot, net)
                for block, trains in snapshot.items():
                    if net.is_single(block):
                        self.assertLessEqual(len(trains), 1)


class DemandAndDeterminism(unittest.TestCase):
    def test_identical_demand_across_policies(self):
        for scenario in SCENARIOS:
            demand = generate_demand(scenario, seed=7)
            self.assertEqual(demand, generate_demand(scenario, seed=7))
            spawned = {
                simulate(policy, scenario, seed=7)["spawned"]
                for policy in POLICIES
            }
            self.assertEqual(spawned, {len(demand)})

    def test_deterministic_per_seed(self):
        first = simulate("railway", "rush_hour", seed=123)
        second = simulate("railway", "rush_hour", seed=123)
        self.assertEqual(first, second)
        self.assertNotEqual(
            generate_demand("rush_hour", seed=1),
            generate_demand("rush_hour", seed=2),
        )

    def test_scenarios_present(self):
        self.assertEqual(
            set(SCENARIOS),
            {"light", "rush_hour", "single_track_bottleneck",
             "disruption", "freight_surge"},
        )
        # Disruption carries a closure and the extra late freight.
        self.assertIn("closure", SCENARIOS["disruption"])
        demand = generate_demand("disruption", seed=42)
        self.assertTrue(
            any(t.kind == "freight" and t.depart == 255 for t in demand)
        )


class Metrics(unittest.TestCase):
    def test_metric_keys_and_accounting(self):
        for scenario in SCENARIOS:
            for policy in POLICIES:
                m = simulate(policy, scenario, seed=42)
                self.assertTrue(METRIC_KEYS <= set(m), m)
                self.assertEqual(m["completed"] + m["stuck"], m["spawned"])
                self.assertGreater(m["throughput_per_100ticks"], 0)
                self.assertGreaterEqual(m["mean_delay"], 0)
                self.assertGreaterEqual(m["p95_delay"], 0)
                self.assertTrue(0 < m["block_utilisation"] < 1)

    def test_tick_cap_terminates(self):
        m = simulate("fifo", "rush_hour", seed=42, ticks=10)
        self.assertEqual(m["completed"] + m["stuck"], m["spawned"])
        self.assertGreater(m["stuck"], 0)
        self.assertEqual(m["elapsed_ticks"], 10)

    def test_single_train_free_flow_and_slot_rigidity(self):
        demand = [Train(0, "express", 0, 8, 1)]
        fifo = simulate("fifo", "custom", demand=demand)
        railway = simulate("railway", "custom", demand=demand)
        self.assertEqual(fifo["completed"], 1)
        self.assertEqual(fifo["mean_delay"], 0.0)
        # The lone railway train still waits for its timetable slot to
        # establish a direction on the single-track stretch.
        self.assertEqual(railway["completed"], 1)
        self.assertGreater(railway["mean_delay"], 0)


class Deadlock(unittest.TestCase):
    def test_constructed_nose_to_nose(self):
        # A westbound freight heads for the middle loop while two
        # eastbound locals fill it waiting for the freight's block:
        # naive signalling deadlocks, route locking does not.
        demand = [
            Train(0, "freight", 8, 0, 0),
            Train(1, "local", 0, 8, 0),
            Train(2, "local", 0, 8, 3),
        ]
        for policy in ("fifo", "priority"):
            m = simulate(policy, "custom", demand=demand)
            self.assertEqual(m["deadlocks"], 1, policy)
            self.assertEqual(m["stuck"], 1, policy)
            self.assertEqual(m["completed"], 2, policy)
        m = simulate("railway", "custom", demand=demand)
        self.assertEqual(m["deadlocks"], 0)
        self.assertEqual(m["completed"], 3)

    def test_railway_never_deadlocks(self):
        for scenario in SCENARIOS:
            for seed in range(1, 6):
                m = simulate("railway", scenario, seed=seed)
                self.assertEqual(m["deadlocks"], 0, (scenario, seed, m))
                self.assertEqual(m["stuck"], 0, (scenario, seed, m))
                self.assertEqual(m["completed"], m["spawned"])

    def test_fifo_deadlocks_on_bottleneck(self):
        total = sum(
            simulate("fifo", "single_track_bottleneck", seed=seed)["deadlocks"]
            for seed in range(1, 11)
        )
        self.assertGreater(total, 0)


class PolicyBehaviour(unittest.TestCase):
    def test_priority_jumps_local_in_queue(self):
        # Freight ahead, then a local and an express queueing for the
        # same block: priority admits the express first, so the local
        # waits longer and the express is delayed less than under fifo.
        demand = [
            Train(0, "freight", 2, 8, 0),
            Train(1, "local", 2, 8, 1),
            Train(2, "express", 2, 8, 2),
        ]
        fifo = simulate("fifo", "custom", demand=demand)
        priority = simulate("priority", "custom", demand=demand)
        self.assertGreater(priority["local_max_wait"], fifo["local_max_wait"])
        self.assertLess(
            priority["express_mean_delay"], fifo["express_mean_delay"]
        )

    def test_railway_rigidity_cost_under_light_traffic(self):
        fifo = simulate("fifo", "light", seed=42)
        railway = simulate("railway", "light", seed=42)
        self.assertEqual(railway["completed"], railway["spawned"])
        self.assertGreater(railway["mean_delay"], fifo["mean_delay"])


if __name__ == "__main__":
    unittest.main()
