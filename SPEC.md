# Railway Protocol — Specification

```
Title:        Railway Protocol: request scheduling as railway signalling
Status:       Experimental simulation specification (crazy slate 6)
Author:       GeltraxGT
Date:         2026-12-13
```

> **This document is written in RFC style for readability. It is NOT an
> IETF RFC, was not produced by any standards body, and carries no
> standards-track status.** Nothing here interoperates with real railway
> signalling, and nothing here should be used to control real trains,
> real locks, or production request traffic. It specifies a *simulation*
> and the scheduling policies compared inside it. Every number produced
> by this project comes from running that simulation; this specification
> deliberately contains no benchmark results.

The key words **MUST**, **MUST NOT**, **SHOULD**, and **MAY** below are
used in their usual specification sense, scoped to this simulation only.

## 1. Abstract

Railway Protocol models request scheduling as railway signalling. A line
of stations is divided into block sections; trains of three classes
(express, local, freight) travel in either direction, and some blocks
are single-track, so opposing trains cannot pass each other there. Three
admission policies — naive first-come-first-served (`fifo`), strict
class priority (`priority`), and timetable slots with end-to-end route
locking and aging (`railway`) — are compared on identical seeded demand.
The interesting failure is deadlock: two opposing trains nose-to-nose in
or around a single-track stretch with no legal move. The `railway`
policy is constructed so that deadlock cannot occur; the naive policies
are expected to be able to deadlock, and the benchmark exists to find
out whether, where, and at what cost in delay.

## 2. Terminology

- **Station**: a node on the line, indexed `0..N-1`. Trains dwell at
  stations according to class (locals stop everywhere, expresses skip
  most stations, freight is slow).
- **Block section** (block): the track between two adjacent stations.
  A train occupies a block while traversing it.
- **Single-track block**: capacity one train, in either direction.
  Opposing trains can never be inside it at the same time.
- **Double-track block**: capacity one train per direction; opposing
  trains pass freely, same-direction trains queue.
- **Single-track stretch**: a maximal run of consecutive single-track
  blocks. This is the unit that matters for deadlock: a train inside a
  stretch cannot be passed, overtaken, or (in this model) reversed out.
- **Route locking**: reserving an entire single-track stretch
  end-to-end, including a clear exit, before entering it.
- **Timetable slot**: a scheduled departure window assigned to a train
  by class and direction, used by the `railway` policy to order
  admission before contention happens.
- **Signal wait**: a tick a ready train spends held at a station because
  the next block (or locked route) is not available to it.
- **Delay**: actual arrival tick minus free-flow arrival tick (the
  arrival time with no contention), in ticks. Delay is therefore never
  negative by construction and isolates contention cost from running
  time.
- **Deadlock**: a state in which at least one train is stuck — it wants
  to move, no legal move exists for it or for the trains blocking it,
  and the state cannot resolve itself. See §7.

## 3. Model

### 3.1 Network

The network is a line of stations `0..N-1` with a block between each
adjacent pair. Each block is either single-track or double-track. The
default network (`default_network()`) mixes both so that at least one
single-track stretch acts as a bottleneck; the exact layout is owned by
the core simulation (`railway/core.py`, `railway/sim.py`) under
`CONTRACT.md`, and this specification does not freeze its dimensions.

### 3.2 Trains

Each train has:

- a **class**: `express`, `local`, or `freight`;
- an **origin** and **destination** station (travel may be in either
  direction);
- a **scheduled departure** tick;
- a **per-block running time** determined by class (express fastest,
  freight slowest);
- **station dwell**: locals stop at every station, expresses skip most,
  freight dwells long. Dwell occupies the station, not the block.

### 3.3 Safety invariant

At every tick, for every block:

1. occupancy MUST NOT exceed capacity (one train for single-track; one
   per direction for double-track);
2. a single-track block MUST NOT contain opposing trains.

This invariant is a property of the simulation mechanics, not of any
policy: no policy, however naive, may violate it. Policies differ only
in *which* waiting train is admitted next and *when* a train is allowed
to enter a stretch. Tests MUST assert/check the invariant.

### 3.4 Time and termination

Time advances in discrete ticks. A simulation run MUST terminate: it has
a tick cap, and any trains still unfinished at the cap are reported as
`stuck` rather than looping forever. Deadlock is therefore an
observable, countable outcome, not a hang.

### 3.5 Demand and determinism

For a given scenario and seed, demand (the set of trains, their classes,
origins, destinations, and scheduled departures) MUST be generated
first and then replayed identically under every policy. A run is
deterministic per `(policy, scenario, seed)`: same inputs, same
metrics. This is what makes policy comparison meaningful — differences
in outcome are attributable to the policy, not to luck of the draw.

### 3.6 Scenarios

- `light` — sparse demand; contention rare. Tests whether a careful
  policy pays a rigidity tax when there is nothing to be careful about.
- `rush_hour` — dense, express-heavy demand in both directions.
- `single_track_bottleneck` — demand concentrated through a
  single-track stretch; the deadlock stress test.
- `disruption` — a block closed for a window and/or a late freight;
  tests recovery, not just steady state.
- `freight_surge` — bulk traffic floods the line; tests whether
  expresses and locals survive low-priority volume.

## 4. Policies

All three policies answer the same question at each block boundary:
which waiting train, if any, may enter next?

### 4.1 `fifo` — naive signalling

Admit first-come-first-served. A train MAY enter a single-track block
as soon as that block is free, even if an opposing train is already
inside the wider stretch or will meet it head-on. `fifo` has no
lookahead and no class awareness. It is the baseline a real signalling
system exists to improve on, and it is expected — as a hypothesis to be
tested, not a result — to deadlock on single-track stretches under
opposing demand.

### 4.2 `priority` — strict class priority

At every block, admit express before local before freight. There is no
aging: a local's claim never strengthens with waiting time. `priority`
protects latency-critical traffic absolutely, at the risk of starving
locals and freight indefinitely under sustained express load, and it
has no more lookahead than `fifo`, so priority alone does not prevent
deadlock.

### 4.3 `railway` — slots, route locking, priority with aging

The `railway` policy combines three mechanisms:

1. **Timetable slots.** Departures are slotted by class and direction
   so opposing flows through a single-track stretch are separated in
   time before they can contend in space.
2. **Route locking.** Before entering a single-track stretch, a train
   MUST reserve the whole stretch end-to-end, and MUST NOT enter
   unless the exit beyond the stretch is clear (lookahead). At most
   one direction holds a stretch at any time, and a holder can always
   traverse and leave.
3. **Class priority with aging.** Expresses still go first, but a
   waiting train's effective priority rises with its wait, so locals
   (and eventually freight) cannot starve: any train that waits long
   enough outranks a newly arrived express.

The expected costs, again as hypotheses for the benchmark to confirm or
refute: slot rigidity wastes capacity under light traffic, and route
locking serialises a stretch that `fifo` would sometimes thread
successfully by luck.

## 5. Route locking in detail

A route lock over a single-track stretch is all-or-nothing:

- A train requests the lock for the entire stretch it is about to enter,
  plus confirmation that the first block/station beyond the stretch can
  receive it.
- If any part is unavailable, the train waits *outside* the stretch. It
  MUST NOT enter partially and wait inside for the rest.
- Once granted, the lock is held until the train exits the stretch;
  opposing trains wait outside. Same-direction trains MAY follow if
  block capacity allows, but MUST NOT be admitted in a way that blocks
  the exit.
- Locks are released in traversal order as blocks clear; there is no
  preemption and no revocation mid-stretch.

All-or-nothing acquisition is the whole point: it converts a potential
circular wait (each train holding part of what the other needs) into a
simple queue at the stretch entrance.

## 6. Priority and aging

Base priority is by class: express > local > freight. Under `railway`,
effective priority increases with time waited at a signal, so the
ordering is *mostly* by class but never permanently. Two quantities
expose whether this works: `local_mean_delay` (are locals systematically
sacrificed?) and `local_max_wait` (what is the worst single wait a
local endured?). A policy that keeps express delay low by letting
`local_max_wait` grow without bound has not solved scheduling; it has
chosen a victim. `priority` (no aging) is included precisely to make
that failure measurable.

## 7. Deadlock: definition and prevention

### 7.1 Definition

A deadlock event is counted when trains are stuck nose-to-nose in or
around a single-track stretch with no legal move: each blocking train
is itself blocked, no train in the set can advance, and no future tick
changes this. Stuck trains at the tick cap are reported (`stuck`), and
deadlock events are counted (`deadlocks`). A long queue is not a
deadlock; a queue that can never move is.

The classic shape: train A enters a stretch eastbound and occupies its
western blocks; train B enters westbound and occupies its eastern
blocks; the middle block is contested, neither can advance into it
without violating capacity, and neither can reverse. `fifo` and
`priority` both permit this because admission is decided block-by-block
with no view of the stretch as a whole.

### 7.2 Prevention under `railway`

Route locking (§5) removes the circular-wait condition: a train inside
a stretch holds the whole stretch and a clear exit, so it can always
complete traversal; a train outside holds nothing inside the stretch,
so it cannot be part of a cycle. Opposing trains therefore queue
instead of meeting. This is a by-construction argument, and the core
tests MUST also demonstrate it empirically across scenarios and seeds —
"must not deadlock" is a claim the test suite owns, not a slogan.

Prevention is not free. The lock is coarse: one slow freight holds a
stretch against a queue of expresses. The benchmark's job is to price
that coarseness against the deadlock and delay it avoids.

## 8. Metrics

`simulate(policy, scenario, seed=42, ticks=...)` returns a dict with:

| Metric | Meaning |
|---|---|
| `completed` | trains that reached their destination |
| `spawned` | trains generated by the scenario demand |
| `throughput_per_100ticks` | completions normalised per 100 ticks |
| `mean_delay` | mean delay (§2) over completed trains, ticks |
| `p95_delay` | 95th-percentile delay, ticks |
| `express_mean_delay` | mean delay for expresses |
| `local_mean_delay` | mean delay for locals |
| `local_max_wait` | worst single signal wait endured by a local |
| `deadlocks` | deadlock events detected (§7.1) |
| `stuck` | trains unfinished at the tick cap |
| `signal_waits` | total ticks trains spent held at signals |
| `block_utilisation` | fraction of block-ticks occupied |

Delay statistics cover completed trains; `completed` vs `spawned` and
`stuck` MUST always be read alongside them, since a policy that
deadlocks half the railway can post a flattering mean delay over the
survivors. The benchmark (`bench/bench.py`) runs every policy against
every scenario over at least five seeds and aggregates; it refuses to
produce a results file when the core simulation is absent rather than
fabricating numbers.

## 9. Mapping to request scheduling

The railway is an analogy for scheduling requests against contended
resources. The mapping the project intends:

| Railway | Request scheduling |
|---|---|
| Block section | A resource shard / partition with bounded concurrency |
| Single-track block | An exclusive lock: one holder, any direction |
| Double-track block | A directional / read-write split: opposing flows coexist |
| Single-track stretch | A chain of exclusive locks acquired in sequence |
| Express | Latency-critical request (interactive, user-facing) |
| Local | Ordinary / batch request that touches every shard |
| Freight | Bulk/background work: slow, long dwell, deferrable |
| Route locking | Acquire-all-locks-up-front (two-phase locking's strict cousin) |
| Timetable slot | Admission scheduling / time-division of a contended resource |
| Signal wait | Queueing delay at a lock or admission gate |
| Deadlock | Circular wait between transactions holding partial lock sets |
| Aging | Anti-starvation: priority that grows with queue time |
| Disruption scenario | A shard down / a straggler holding resources |

Read in this direction, the policies are familiar: `fifo` is naive
lock-as-you-go; `priority` is strict priority queueing; `railway` is
scheduled admission plus all-or-nothing lock acquisition plus aging.
The simulation's value is making their failure modes — deadlock,
starvation, rigidity tax — visible and countable in one small system.

## 10. Abuse considerations

Any scheduling system that grants priority invites gaming. In railway
terms, and in the request-scheduling systems it models:

- **Priority inflation.** If declaring "express" is free, everything
  becomes an express and the class system collapses. Mitigations in a
  real system: authenticated classes, quotas, or pricing. This
  simulation takes class as given and does not model enforcement.
- **Timetable gaming.** A train that books slots it does not use, or
  departs early to seize a stretch, converts scheduling into a land
  grab. Real systems need slot expiry and penalties; here slots are
  assigned by the policy, not requested by trains, so the attack is
  noted, not simulated.
- **Freight flooding.** Bulk work submitted as many small "locals" to
  dodge freight treatment. Aging bounds the damage any one class can
  do to others, but class honesty remains an input assumption.
- **Deadlock as denial of service.** Under `fifo`/`priority`, a small
  number of opposing trains can wedge a stretch for everyone. Route
  locking removes this specific lever at the cost of coarser
  serialisation (§7.2).

## 11. Honest limits

- **Simulation only.** Discrete ticks, a single line, no junctions,
  no reversing, no overtaking loops, no signalling hardware semantics.
  Real railways solve harder problems with more machinery.
- **Analogy, not evidence.** Results here say something about these
  three policies in this model. They do not validate a production
  scheduler, a locking protocol, or a timetable.
- **Demand is synthetic.** Scenarios are seeded generators, not traces
  of real traffic. Conclusions are conditional on the demand shapes in
  §3.6.
- **Delay excludes the stuck.** As noted in §8, delay statistics cover
  completed trains; throughput, stuck, and deadlock counts are the
  necessary context.
- **No numbers in this document.** Any performance claim belongs in
  benchmark output generated against the merged core, with seeds and
  scenarios attached — never quoted from this specification.

## 12. References

- `CONTRACT.md` in this repository — the binding build contract: model,
  API, scenarios, slice ownership, and integration requirements.
- `bench/bench.py` — policies × scenarios × ≥5 seeds benchmark; refuses
  (exit 2, no results file) if the core simulation is absent.
- `bin/railway` — CLI: `demo`, `bench`, and `sim` subcommands.
