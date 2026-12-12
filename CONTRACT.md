# Railway Protocol — binding contract

Request scheduling as railway signalling. Simulation only; labelled everywhere.
Python stdlib only. No credentials, no backdating. GeltraxGT only.

## Model (Slice A owns `railway/core.py`, `railway/sim.py`, `railway/__init__.py`)
Line of stations 0..N-1; blocks between adjacent stations. Some blocks are
single-track (one train either direction), others double-track (one per
direction). Trains: express / local / freight, origin->dest (either
direction), scheduled departure, per-block running time by class, station
dwell (locals stop everywhere, expresses skip most, freight slow).
Safety invariant: a block section is never occupied beyond capacity;
single-track blocks never hold opposing trains. Assert/check in tests.

Policies compared on identical seeded demand:
- `fifo`: admit to next block first-come-first-served (naive signalling:
  enter a single-track block if free, even if opposing train will meet you).
- `priority`: express > local > freight at every block, no aging.
- `railway`: timetable slots + route locking (reserve a whole single-track
  stretch end-to-end before entering; lookahead: never enter unless the
  exit is clear) + class priority with aging so locals cannot starve.

Deadlock: opposing trains nose-to-nose in/around a single-track stretch
with no legal move. Detect and count deadlock events / stuck trains;
naive policies may deadlock, railway must not (by construction — prove in
tests). Simulation must terminate: tick cap, stuck trains reported, never
an infinite loop.

API:
- `Train` dataclass; `Network` (stations, single_track set);
  `default_network()`.
- `simulate(policy, scenario, seed=42, ticks=...) -> dict` metrics:
  completed, spawned, throughput_per_100ticks, mean_delay, p95_delay,
  express_mean_delay, local_mean_delay, local_max_wait, deadlocks,
  stuck, signal_waits, block_utilisation. Delay = actual arrival minus
  free-flow arrival (no contention), ticks.
- `SCENARIOS`: light, rush_hour, single_track_bottleneck, disruption
  (a block closed for a window / a late freight), freight_surge.
- Deterministic per (policy, scenario, seed). Identical demand across
  policies for a given scenario+seed (generate demand first, then run).

## Slice B: `SPEC.md`, `bench/bench.py`, `bin/railway`
RFC-style SPEC (explicitly not IETF): block sections, route locking,
timetable slots, priority+aging, deadlock definition/prevention, mapping
to request scheduling (blocks=resource shards, single-track=exclusive
locks, expresses=latency-critical, locals=batch, freight=bulk), abuse
(priority inflation, timetable gaming), honest limits.
Bench: all policies x scenarios, >=5 seeds, writes `bench/results.json`;
refuses (exit 2, no fabricated file) if core absent. Do NOT commit
results.json in slice B; integration generates it against merged core.
CLI `bin/railway demo|bench|sim [--policy P] [--scenario S]`, exit 0/2/1.

## Slice C: `web/` demo + root `index.html` redirect
Trains and signals on a line with a single-track stretch; policy toggle
(fifo/priority/railway) on identical demand, counters in words
(completed, delay, deadlocks), signals red/green with text labels not
colour alone, loading state, keyboard + reduced-motion, zero external
resources, honestly labelled in-browser simulation mirroring core rules.

## Integration
Real bench numbers, screenshots + GIF (unique port), full README with
honest losses (expect: railway rigidity loses under light traffic;
priority starves locals; fifo deadlocks on single track — publish
whatever actually happens), exec-bit fix if API push drops it,
fresh-clone tests, CI green on final main, Pages 200.
