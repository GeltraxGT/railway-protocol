"""Signalling policies and the tick simulation.

Simulation only.  Three policies run on identical seeded demand:

``fifo``
    Naive signalling: a train may enter its next block as soon as that
    block is free (first-come-first-served among contenders), even if an
    opposing train is already inside the single-track stretch heading
    towards it, and without checking whether the loop at the far end has
    room for it.  Opposing trains can meet nose-to-nose with no legal
    move: deadlock.

``priority``
    Express > local > freight at every block, no aging.  Still naive
    about single-track stretches, so it can also deadlock, and locals
    (and freight) can be starved by a stream of expresses jumping the
    queue at every signal.

``railway``
    Timetable slots + route locking + priority with aging:

    * Route locking: a single-track stretch is locked to one direction
      at a time.  A train may enter the stretch only if the lock is free
      (it then establishes the direction) or already locked to its own
      direction (it joins the convoy).  The lock clears when the last
      train in the stretch leaves it.  Opposing trains are therefore
      never inside the stretch together.
    * Lookahead: establishing a route into the stretch requires the
      exit block beyond it to be clear in the train's direction and the
      exit loop to have room, so the first train in can always get out.
      One loop slot at each stretch-edge station is reserved for trains
      exiting the stretch; approaching trains may not take it.  Together
      with route locking this makes nose-to-nose deadlock impossible by
      construction (proved by test across scenarios and seeds).
    * Timetable slots: establishing a new direction on a stretch is only
      allowed on slot ticks (every ``SLOT_INTERVAL`` ticks).  This is
      the rigidity cost: under light traffic a lone train may wait for
      its slot even though the line is empty.
    * Priority with aging: contenders are ordered by class, but waiting
      raises effective priority, and a long-waiting opposing train stops
      new same-direction trains joining the convoy (the stretch drains
      and flips), so locals cannot starve.

Physical model: intermediate stations have a passing loop holding
``STATION_CAPACITY`` trains (dwelling or waiting at a signal) -- shared
between directions at single-track-stretch stations, one platform loop
per direction elsewhere, so a queue cannot spill back across directions
on double track; termini are unlimited.  A train releases its block when it enters a loop.  If
the loop ahead is full, the train stops holding its block section --
which is exactly how a queue of opposing trains filling a loop can
deadlock the naive policies.  A train whose origin loop is full waits
in the depot past its scheduled departure.

Deadlock handling: when a wait-for cycle is detected it is counted, and
the train that arrived at the deadlock point most recently is cancelled
by the operator (counted as stuck, its block/loop slot released) so the
rest of the line can move.  That recovery is part of the simulation,
stated here rather than hidden: deadlocked trains never complete, and
the deadlock/stuck counters say so.

The simulation always terminates: a tick cap bounds it, and trains still
unfinished at the cap are reported as stuck.
"""

from __future__ import annotations

from .core import (
    CLASS_RANK,
    POLICIES,
    RUN_TICKS,
    SCENARIOS,
    Network,
    Train,
    check_block_safety,
    default_network,
    dwell_ticks,
    free_flow_arrival,
    generate_demand,
)

__all__ = [
    "simulate",
    "SLOT_INTERVAL",
    "AGING_TICKS",
    "DRAIN_WAIT_TICKS",
    "STATION_CAPACITY",
]

# Establishing a direction on a single-track stretch needs a slot tick.
SLOT_INTERVAL = 10
# Railway aging: +1 effective score step per this many consecutive wait ticks.
AGING_TICKS = 8
# An opposing train waiting at least this long forces the stretch to drain:
# no new same-direction trains may join the convoy.
DRAIN_WAIT_TICKS = 40
# Passing-loop capacity of an intermediate station, in trains.
STATION_CAPACITY = 2

_BASE_SCORE = {"express": 30, "local": 20, "freight": 10}


class _State:
    __slots__ = (
        "train", "status", "station", "holding", "remaining", "dwell",
        "ready_since", "wait_total", "wait_consecutive", "arrival",
        "lock_stretch",
    )

    def __init__(self, train: Train):
        self.train = train
        # pending|at_station|moving|blocked|done|stuck
        # "blocked": arrived at `station` but its loop is full; still
        # holding the block section it traversed.
        self.status = "pending"
        self.station = train.origin
        self.holding = None       # block currently held, if any
        self.remaining = 0        # ticks left traversing `holding`
        self.dwell = 0
        self.ready_since = train.depart
        self.wait_total = 0
        self.wait_consecutive = 0
        self.arrival = None
        self.lock_stretch = None  # stretch this train holds a lock share in

    @property
    def ready(self) -> bool:
        """At a loop, dwell finished, waiting for the next block."""
        return self.status == "at_station" and self.dwell == 0

    def next_block(self):
        t = self.train
        if self.station == t.dest:
            return None
        return self.station if t.direction > 0 else self.station - 1


def _order_key(policy: str, st: _State):
    """Sort key for contenders; smaller is admitted first."""
    if policy == "fifo":
        return (st.ready_since, st.train.id)
    if policy == "priority":
        return (-CLASS_RANK[st.train.kind], st.ready_since, st.train.id)
    # railway: class priority with aging on consecutive signal wait.
    score = _BASE_SCORE[st.train.kind] + st.wait_consecutive // AGING_TICKS
    return (-score, st.ready_since, st.train.id)


def simulate(policy, scenario, seed=42, ticks=4000, network=None,
             demand=None, trace=False):
    """Run one policy on one scenario; return a metrics dict.

    Deterministic per (policy, scenario, seed).  Demand is generated from
    (scenario, seed) before the run, identically for every policy; pass
    ``demand`` (a list of Train) to run custom demand instead, in which
    case ``scenario`` may be ``"custom"`` (no closure) or a named scenario
    (its closure, if any, still applies).

    Metrics: completed, spawned, throughput_per_100ticks, mean_delay,
    p95_delay, express_mean_delay, local_mean_delay, local_max_wait,
    deadlocks, stuck, signal_waits, block_utilisation.  Delay is actual
    arrival minus free-flow arrival, in ticks, over completed trains.
    ``signal_waits`` is total train-ticks spent waiting for a signal, a
    loop slot, or a depot exit; ``local_max_wait`` is the largest total
    such wait of any local.  With ``trace=True`` the dict also carries
    ``trace``: per-tick block occupancy snapshots
    ``{block: [(train_id, direction), ...]}``.
    """
    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy!r}; expected one of {POLICIES}")
    if demand is None:
        demand = generate_demand(scenario, seed=seed, network=network)
    elif scenario != "custom" and scenario not in SCENARIOS:
        raise ValueError(
            f"unknown scenario {scenario!r}; expected one of {sorted(SCENARIOS)}"
        )
    net = network or default_network()
    closure = SCENARIOS.get(scenario, {}).get("closure")
    stretches = net.stretches()
    edge_stations = set()
    shared_stations = set()
    for s in stretches:
        edge_stations.add(s[0])
        edge_stations.add(s[-1] + 1)
        # Stations of a single-track stretch share one loop between
        # directions; double-track stations have a platform loop per
        # direction, so a queue in one direction cannot spill back and
        # block the other direction's exit path.
        shared_stations.update(range(s[0], s[-1] + 2))

    states = [_State(t) for t in demand]
    by_id = {st.train.id: st for st in states}
    occupancy = {b: [] for b in range(net.n_blocks)}      # block -> holders
    loops = {}  # loop key -> occupants; key is station (shared) or
    # (station, direction) for directional platform loops

    def loop_of(station, direction):
        key = station if station in shared_stations else (station, direction)
        return loops.setdefault(key, [])
    locks = {s: {"direction": None, "holders": set()} for s in stretches}

    deadlocks = 0
    stuck = 0
    signal_waits = 0
    occupied_samples = 0
    trace_log = []
    elapsed = 0

    def block_free_for(block, direction):
        holders = occupancy[block]
        if net.is_single(block):
            return not holders
        return all(h.train.direction != direction for h in holders)

    def closed(block, tick):
        return (
            closure is not None
            and closure["block"] == block
            and closure["start"] <= tick < closure["end"]
        )

    def loop_limit(station, exiting_stretch):
        """How many loop occupants may be present for a new arrival.

        Termini are unlimited.  At a stretch-edge station one slot is
        reserved for trains exiting the stretch, so other arrivals may
        only fill the loop up to capacity-1.
        """
        if station in (0, net.stations - 1):
            return 10 ** 9
        if station in edge_stations and not exiting_stretch:
            return STATION_CAPACITY - 1
        return STATION_CAPACITY

    def can_enter_loop(st):
        """May st (arriving at st.station holding st.holding) enter the loop?"""
        exiting = (
            st.holding is not None
            and net.is_single(st.holding)
            and st.station in edge_stations
        )
        return len(loop_of(st.station, st.train.direction)) < loop_limit(st.station, exiting)

    def enter_loop(st, tick):
        if st.holding is not None:
            occupancy[st.holding].remove(st)
            st.holding = None
        loop_of(st.station, st.train.direction).append(st)
        st.status = "at_station"
        st.dwell = dwell_ticks(st.train, st.station)
        st.ready_since = tick + st.dwell

    def exit_block(st, stretch):
        """First block beyond `stretch` in st's direction, if it needs one."""
        t = st.train
        if t.direction > 0:
            beyond = stretch[-1] + 1
            return beyond if t.dest > stretch[-1] + 1 else None
        beyond = stretch[0] - 1
        return beyond if t.dest < stretch[0] else None

    def can_enter(st, tick):
        """(allowed, blockers) for st entering its next block at `tick`.

        Blockers are states st is waiting on (for the wait-for graph).
        Waiting on a closure or a timetable slot has no blocker.
        """
        block = st.next_block()
        direction = st.train.direction
        if closed(block, tick):
            return False, []
        if not block_free_for(block, direction):
            return False, [
                h for h in occupancy[block]
                if net.is_single(block) or h.train.direction == direction
            ]
        if policy == "railway" and net.is_single(block):
            stretch = net.stretch_of(block)
            if st.lock_stretch != stretch:
                # Entering the stretch: route locking.
                lock = locks[stretch]
                if lock["direction"] is not None and lock["direction"] != direction:
                    return False, [by_id[i] for i in lock["holders"]]
                if lock["direction"] == direction:
                    # Joining the convoy: not if an opposing train has
                    # aged long enough to force a drain-and-flip.
                    for other in states:
                        if (
                            other is not st
                            and other.ready
                            and other.train.direction != direction
                            and other.next_block() in stretch
                            and other.wait_consecutive >= DRAIN_WAIT_TICKS
                        ):
                            return False, [other]
                else:
                    # Establishing a direction needs a timetable slot,
                    # and lookahead: the exit block beyond the stretch
                    # must be clear and the exit loop must have room,
                    # so the first train in can always get out.  Convoy
                    # followers rely on the established lock instead.
                    if tick % SLOT_INTERVAL != 0:
                        return False, []
                    ex = exit_block(st, stretch)
                    if ex is not None:
                        if closed(ex, tick):
                            return False, []
                        if not block_free_for(ex, direction):
                            return False, [
                                h for h in occupancy[ex]
                                if net.is_single(ex)
                                or h.train.direction == direction
                            ]
                        exit_station = (
                            stretch[-1] + 1 if direction > 0 else stretch[0]
                        )
                        exit_loop = loop_of(exit_station, direction)
                        if len(exit_loop) >= STATION_CAPACITY:
                            return False, list(exit_loop)
        return True, []

    def release_lock_share(st):
        if st.lock_stretch is not None:
            lock = locks[st.lock_stretch]
            lock["holders"].discard(st.train.id)
            if not lock["holders"]:
                lock["direction"] = None
            st.lock_stretch = None

    def admit(st, tick):
        block = st.next_block()
        own_loop = loop_of(st.station, st.train.direction)
        if st in own_loop:
            own_loop.remove(st)
        # Leaving a single-track stretch into a non-stretch block
        # releases the route lock share.
        if st.lock_stretch is not None and block not in st.lock_stretch:
            release_lock_share(st)
        st.holding = block
        occupancy[block].append(st)
        st.status = "moving"
        st.remaining = RUN_TICKS[st.train.kind]
        st.wait_consecutive = 0
        if policy == "railway" and net.is_single(block):
            stretch = net.stretch_of(block)
            if st.lock_stretch != stretch:
                lock = locks[stretch]
                lock["direction"] = st.train.direction
                lock["holders"].add(st.train.id)
                st.lock_stretch = stretch

    def cancel(st):
        """Operator cancels a deadlocked train: it never completes."""
        nonlocal stuck
        if st.holding is not None:
            occupancy[st.holding].remove(st)
            st.holding = None
        own_loop = loop_of(st.station, st.train.direction)
        if st in own_loop:
            own_loop.remove(st)
        release_lock_share(st)
        st.status = "stuck"
        stuck += 1

    def find_deadlock(tick):
        """Trains in a closed wait set (true deadlock), or None.

        A ready train waits for *all* its blockers to clear (block and
        lock holders); a blocked train waits for *any* loop occupant to
        leave.  Plain cycle detection would false-positive on the
        OR-wait, so instead compute the set of trains that can
        eventually move (moving/dwelling trains, trains waiting only on
        a closure or a timetable slot, then iteratively ready trains
        whose blockers can all move and blocked trains with an occupant
        that can move).  Waiting trains outside that set can never move:
        each ready one has a blocker in the set, each blocked one has
        every occupant in the set.  That closed set is the deadlock.
        """
        waiting = [
            st for st in states
            if st.ready or st.status == "blocked"
            or (st.status == "pending" and st.train.depart <= tick)
        ]
        eventually = set()
        for st in states:
            if st.status == "moving" or (
                st.status == "at_station" and st.dwell > 0
            ):
                eventually.add(st.train.id)
        blockers_of = {}
        for st in waiting:
            if st.ready or (
                st.status == "pending" and policy == "railway"
                and st.station not in edge_stations
                and net.is_single(st.next_block())
            ):
                allowed, blockers = can_enter(st, tick)
                blockers_of[st.train.id] = [] if allowed else blockers
                if not blockers_of[st.train.id]:
                    # Waiting only on a closure or a timetable slot.
                    eventually.add(st.train.id)
        changed = True
        while changed:
            changed = False
            for st in waiting:
                if st.train.id in eventually:
                    continue
                if st.status == "blocked":
                    # Any occupant leaving frees the loop slot.
                    if any(o.train.id in eventually
                           for o in loop_of(st.station, st.train.direction)):
                        eventually.add(st.train.id)
                        changed = True
                elif st.status == "pending" and st.train.id not in blockers_of:
                    # Waiting for a depot exit into the origin loop: it
                    # can move if the loop already has a slot for it
                    # (it spawns next tick) or any occupant can move.
                    own_loop = loop_of(st.station, st.train.direction)
                    if len(own_loop) < loop_limit(st.station, False) or any(
                        o.train.id in eventually for o in own_loop
                    ):
                        eventually.add(st.train.id)
                        changed = True
                elif all(b.train.id in eventually
                         for b in blockers_of.get(st.train.id, [])):
                    eventually.add(st.train.id)
                    changed = True
        stuck_set = [st for st in waiting if st.train.id not in eventually]
        return stuck_set or None

    for tick in range(ticks):
        elapsed = tick + 1
        # Spawn: a train leaves its depot only if the origin loop has a
        # slot for it (edge-station reservation applies to spawns too).
        for st in states:
            if st.status == "pending" and st.train.depart <= tick:
                origin = st.train.origin
                if (
                    policy == "railway"
                    and origin not in edge_stations
                    and origin not in (0, net.stations - 1)
                    and net.is_single(st.next_block())
                ):
                    # Origin inside a single-track stretch: under route
                    # locking the train stays in its depot siding (not
                    # occupying the loop) until it can be admitted
                    # straight into the stretch under the lock.
                    continue
                origin_loop = loop_of(origin, st.train.direction)
                if len(origin_loop) < loop_limit(origin, False):
                    origin_loop.append(st)
                    st.status = "at_station"
                    st.dwell = 0
                    st.ready_since = tick
        # Movement and dwell.
        for st in states:
            if st.status == "moving":
                st.remaining -= 1
                if st.remaining == 0:
                    st.station += st.train.direction
                    if st.station == st.train.dest:
                        occupancy[st.holding].remove(st)
                        st.holding = None
                        release_lock_share(st)
                        st.status = "done"
                        st.arrival = tick
                    elif can_enter_loop(st):
                        enter_loop(st, tick)
                    else:
                        st.status = "blocked"
            elif st.status == "at_station" and st.dwell > 0:
                st.dwell -= 1
        # Blocked trains enter loops as slots free up (oldest waiter first).
        for st in sorted(
            (s for s in states if s.status == "blocked"),
            key=lambda s: (-s.wait_consecutive, s.train.id),
        ):
            if can_enter_loop(st):
                enter_loop(st, tick)
        # Admissions, in policy order, until no train can move.  A
        # deadlock found mid-phase is counted and its victim cancelled,
        # then admissions resume.  Admitting a train frees a loop slot,
        # which may unblock a train holding a block, so loop entry is
        # retried inside the same phase.
        while True:
            progress = False
            for st in sorted(
                (s for s in states if s.status == "blocked"),
                key=lambda s: (-s.wait_consecutive, s.train.id),
            ):
                if can_enter_loop(st):
                    enter_loop(st, tick)
                    progress = True
            contenders = sorted(
                (
                    st for st in states
                    if st.ready
                    or (
                        policy == "railway"
                        and st.status == "pending"
                        and st.train.depart <= tick
                        and st.station not in edge_stations
                        and st.station not in (0, net.stations - 1)
                        and net.is_single(st.next_block())
                    )
                ),
                key=lambda st: _order_key(policy, st),
            )
            for st in contenders:
                if not (st.ready or st.status == "pending"):
                    continue
                allowed, _ = can_enter(st, tick)
                if allowed:
                    admit(st, tick)
                    progress = True
            if progress:
                continue
            stuck_set = find_deadlock(tick)
            if stuck_set is None:
                break
            deadlocks += 1
            # The operator cancels one train from the deadlocked set:
            # prefer a blocked train holding a block section (the nose
            # of the deadlock), then a lock holder, and among those the
            # one that arrived most recently, regardless of class.
            # Trains merely queued behind the deadlock are not victims.
            def victim_key(st):
                rank = (
                    0 if st.status == "blocked"
                    else 1 if st.lock_stretch is not None
                    else 2
                )
                return (rank, st.wait_consecutive, -st.train.id)

            victim = min(stuck_set, key=victim_key)
            cancel(victim)
            # loop again: the released block/slot may unblock the line
        # Waiting accounting.
        for st in states:
            if (
                st.ready
                or st.status == "blocked"
                or (st.status == "pending" and st.train.depart <= tick)
            ):
                st.wait_total += 1
                st.wait_consecutive += 1
                signal_waits += 1
        # Safety invariant + utilisation sample.
        snapshot = {
            b: [(h.train.id, h.train.direction) for h in holders]
            for b, holders in occupancy.items() if holders
        }
        check_block_safety(snapshot, net)
        for key, occupants in loops.items():
            station = key if isinstance(key, int) else key[0]
            if station not in (0, net.stations - 1):
                assert len(occupants) <= STATION_CAPACITY, (
                    f"loop {key} over capacity: "
                    f"{[o.train.id for o in occupants]}"
                )
        occupied_samples += len(snapshot)
        if trace:
            trace_log.append(snapshot)
        if all(st.status in ("done", "stuck") for st in states):
            break
    else:
        # Tick cap reached: everything unfinished is stuck.
        for st in states:
            if st.status not in ("done", "stuck"):
                cancel(st)

    completed_states = [st for st in states if st.status == "done"]
    delays = sorted(
        st.arrival - free_flow_arrival(st.train) for st in completed_states
    )

    def mean(xs):
        return round(sum(xs) / len(xs), 3) if xs else 0.0

    def kind_delays(kind):
        return [
            st.arrival - free_flow_arrival(st.train)
            for st in completed_states if st.train.kind == kind
        ]

    if delays:
        # Nearest-rank p95.
        rank = max(1, -(-95 * len(delays) // 100))
        p95 = delays[rank - 1]
    else:
        p95 = 0

    metrics = {
        "policy": policy,
        "scenario": scenario,
        "seed": seed,
        "spawned": len(states),
        "completed": len(completed_states),
        "throughput_per_100ticks": round(
            len(completed_states) / elapsed * 100, 3) if elapsed else 0.0,
        "mean_delay": mean(delays),
        "p95_delay": p95,
        "express_mean_delay": mean(kind_delays("express")),
        "local_mean_delay": mean(kind_delays("local")),
        "local_max_wait": max(
            (st.wait_total for st in states if st.train.kind == "local"),
            default=0,
        ),
        "deadlocks": deadlocks,
        "stuck": stuck,
        "signal_waits": signal_waits,
        "block_utilisation": round(
            occupied_samples / (net.n_blocks * elapsed), 4) if elapsed else 0.0,
        "elapsed_ticks": elapsed,
    }
    if trace:
        metrics["trace"] = trace_log
    return metrics
