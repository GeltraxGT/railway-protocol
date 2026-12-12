# Railway Protocol

Request scheduling as railway signalling: block sections, single-track
stretches, timetables, priority expresses vs local trains, and deadlock
prevention by route locking.

**Live demo:** https://geltraxgt.github.io/railway-protocol/
**Spec:** [SPEC.md](SPEC.md) (RFC-style, explicitly not IETF)

![Demo](docs/screenshots/demo.png)
![Trains under railway signalling](docs/screenshots/signals.gif)
![FIFO deadlock on the single-track stretch](docs/screenshots/deadlock.png)

Simulation only, labelled everywhere. Crazy slate 6.

## The idea

A line of 9 stations; blocks between them. Two blocks form a single-track
stretch (one train either direction); the rest is double-track (one per
direction). Expresses, locals and freight run both ways on identical
seeded demand under three signalling policies:

- **fifo** — enter the next block first-come-first-served if it is free,
  even if an opposing train is about to meet you on single track.
- **priority** — express > local > freight at every block, no aging.
- **railway** — timetable slots + route locking: reserve the whole
  single-track stretch end-to-end before entering, never enter unless
  the exit is clear, class priority with aging so locals cannot starve.

Mapping to request scheduling: blocks are resource shards, single-track
is an exclusive lock, expresses are latency-critical requests, locals
are batch, freight is bulk transfer. Deadlock is two request streams
holding resources each other needs.

## Benchmark (real run, `bench/results.json`, 5 seeds averaged)

| scenario | policy | completed | mean delay | p95 | express | local max wait | deadlocks |
|---|---|---:|---:|---:|---:|---:|---:|
| light | fifo | 14.0/14 | **0.8** | 5 | 0.9 | 4 | 0.0 |
| light | priority | 13.8/14 | **0.7** | 5 | 0.7 | 3 | 0.2 |
| light | railway | 14.0/14 | 5.0 | 20 | 5.9 | 16 | **0.0** |
| rush_hour | fifo | 54.8/56 | **4.4** | 17 | 6.2 | 13 | 1.2 |
| rush_hour | priority | 54.2/56 | **4.4** | 17 | 5.4 | 17 | 1.8 |
| rush_hour | railway | **56.0/56** | 15.0 | 46 | 15.9 | 47 | **0.0** |
| single_track_bottleneck | fifo | 46.4/48 | **6.9** | 23 | 10.1 | 21 | 1.6 |
| single_track_bottleneck | priority | 46.2/48 | **6.8** | 23 | 8.8 | 23 | 1.8 |
| single_track_bottleneck | railway | **48.0/48** | 24.6 | 65 | 22.8 | 72 | **0.0** |
| disruption | fifo | 40.0/41 | 12.9 | 55 | 19.4 | 52 | 1.0 |
| disruption | priority | 40.0/41 | **12.0** | 53 | 16.5 | 53 | 1.0 |
| disruption | railway | **41.0/41** | 24.7 | 71 | 28.9 | 93 | **0.0** |
| freight_surge | fifo | 45.8/48 | 7.6 | 25 | 13.2 | 18 | 2.2 |
| freight_surge | priority | 46.0/48 | **6.8** | 24 | 8.6 | 20 | 2.0 |
| freight_surge | railway | **48.0/48** | 33.1 | 100 | 39.9 | 98 | **0.0** |

Delay is ticks vs free-flow arrival, completed trains only.

## Honest reading

**Railway signalling never deadlocks and always completes everything —
and it is much slower.** Mean delay is 3–6× the naive policies in every
scenario, including light traffic (5.0 vs 0.8) where there is nothing to
prevent: timetable slots and end-to-end route locking are pure rigidity
when the line is empty. Under load the convoy-flipping of the
single-track stretch (drain one direction, flip, drain the other) makes
expresses wait behind the timetable like everyone else (freight_surge
express delay 39.9 vs priority's 8.6).

The naive policies' delay numbers flatter them: deadlocked trains are
cancelled by the operator and excluded from delay, so fifo/priority
"win" partly by abandoning 1–2 trains per run (survivor bias, stated
in the demo too). Priority does cut express delay vs fifo (rush_hour
5.4 vs 6.2) at a small local cost, but it deadlocks *more* than fifo
in rush_hour and bottleneck — queue-jumping into single track is not
signalling. If your workload can tolerate occasional deadlock-and-retry,
naive scheduling is faster; if a stuck train is unacceptable, route
locking buys certainty at a steep, measured latency price. A smarter
middle (lock only the stretch, no timetable slots; shorter convoys) is
future work, not claimed here.

## Run it

```sh
./bin/railway demo                 # all policies, one scenario
./bin/railway sim --policy railway --scenario single_track_bottleneck
./bin/railway bench                # writes bench/results.json
python3 -m unittest discover -s tests
```

Python stdlib only. Exit codes 0/2/1.

## Honest limits

Tick simulation with chosen constants, one line, no junctions, no
real signalling standards (this is a scheduling metaphor with precise
rules, not ETCS); demand shapes invented; deadlock victim cancellation
is an operator model, not recovery; demo mirrors the rules in JS at
smaller scale, not the Python core. Priority inflation and timetable
gaming discussed in SPEC, not solved.

## Future work

Lock-without-timetable ablation, adaptive convoy length, junction
networks, delay-aware slot assignment, second implementation vs SPEC.
