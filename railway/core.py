"""Core model for the Railway Protocol simulation.

Request scheduling modelled as railway signalling.  This is a simulation
only: no real trains, no real signalling, and no claim about any real
railway.  Python standard library only.

Model summary
-------------
A line of stations ``0..N-1`` with a block section between each pair of
adjacent stations (block ``i`` lies between stations ``i`` and ``i+1``).
Some blocks are single-track (at most one train, either direction) and the
rest are double-track (at most one train per direction).

Intermediate stations have a passing loop of limited capacity; a train
releases its block section when it enters a loop, and stops holding the
section if the loop ahead is full.  That hold-while-requesting is what
makes nose-to-nose deadlock on a single-track stretch possible, and it
is also the scheduling analogy: a request holds a resource shard while
requesting the next one.

Trains are expresses (fast, skip most stations), locals (stop everywhere)
or freight (slow).  Demand is generated first, from a seed, and the exact
same demand is then run under every policy.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

__all__ = [
    "Train",
    "Network",
    "default_network",
    "SCENARIOS",
    "POLICIES",
    "RUN_TICKS",
    "generate_demand",
    "free_flow_arrival",
    "dwell_ticks",
    "check_block_safety",
]

POLICIES = ("fifo", "priority", "railway")

# Per-block running time in ticks, by train class.
RUN_TICKS = {"express": 4, "local": 6, "freight": 10}

# Class rank for priority policies: higher wins.
CLASS_RANK = {"express": 3, "local": 2, "freight": 1}


@dataclass(frozen=True)
class Train:
    """One scheduled train (one unit of demand).

    ``kind`` is ``"express"``, ``"local"`` or ``"freight"``; ``origin`` and
    ``dest`` are station indices (either direction); ``depart`` is the
    scheduled departure tick (its timetable slot).
    """

    id: int
    kind: str
    origin: int
    dest: int
    depart: int

    def __post_init__(self):
        if self.kind not in RUN_TICKS:
            raise ValueError(f"unknown train kind: {self.kind!r}")
        if self.origin == self.dest:
            raise ValueError("origin and dest must differ")
        if self.depart < 0:
            raise ValueError("depart must be >= 0")

    @property
    def direction(self) -> int:
        """+1 eastbound (increasing station), -1 westbound."""
        return 1 if self.dest > self.origin else -1

    # Alias: "class" is a keyword, so the field is ``kind``.
    @property
    def train_class(self) -> str:
        return self.kind

    def blocks(self):
        """Block indices traversed, in travel order."""
        if self.direction > 0:
            return list(range(self.origin, self.dest))
        return list(range(self.origin - 1, self.dest - 1, -1))

    def stations(self):
        """Station indices visited, in travel order (origin first)."""
        step = self.direction
        return list(range(self.origin, self.dest + step, step))


@dataclass(frozen=True)
class Network:
    """A line of ``stations`` stations; ``single_track`` holds block indices.

    Block ``i`` is between stations ``i`` and ``i+1``.  Blocks not in
    ``single_track`` are double-track.
    """

    stations: int
    single_track: frozenset = field(default_factory=frozenset)

    def __post_init__(self):
        object.__setattr__(self, "single_track", frozenset(self.single_track))
        if self.stations < 2:
            raise ValueError("need at least 2 stations")
        for b in self.single_track:
            if not 0 <= b < self.stations - 1:
                raise ValueError(f"single-track block out of range: {b}")

    @property
    def n_blocks(self) -> int:
        return self.stations - 1

    def is_single(self, block: int) -> bool:
        return block in self.single_track

    def stretches(self):
        """Contiguous single-track stretches, as lists of block indices."""
        out, cur = [], []
        for b in range(self.n_blocks):
            if self.is_single(b):
                cur.append(b)
            elif cur:
                out.append(tuple(cur))
                cur = []
        if cur:
            out.append(tuple(cur))
        return out

    def stretch_of(self, block: int):
        """The single-track stretch containing ``block``, or None."""
        if not self.is_single(block):
            return None
        lo = block
        while lo - 1 >= 0 and self.is_single(lo - 1):
            lo -= 1
        hi = block
        while hi + 1 < self.n_blocks and self.is_single(hi + 1):
            hi += 1
        return tuple(range(lo, hi + 1))


def default_network() -> Network:
    """9 stations, blocks 3-4 single-track (stations 3..5), rest double."""
    return Network(stations=9, single_track=frozenset({3, 4}))


def dwell_ticks(train: Train, station: int) -> int:
    """Station dwell at an intermediate station (0 at origin/destination).

    Locals stop everywhere, expresses only at stations divisible by 3,
    freight pauses briefly everywhere.
    """
    if station in (train.origin, train.dest):
        return 0
    if train.kind == "local":
        return 3
    if train.kind == "express":
        return 2 if station % 3 == 0 else 0
    return 1  # freight


def free_flow_arrival(train: Train) -> int:
    """Arrival tick with no contention: depart + running + dwell."""
    run = RUN_TICKS[train.kind] * len(train.blocks())
    dwell = sum(dwell_ticks(train, s) for s in train.stations()[1:-1])
    return train.depart + run + dwell


def check_block_safety(occupancy, network: Network) -> None:
    """Assert the safety invariant on a block-occupancy snapshot.

    ``occupancy`` maps block index -> iterable of ``(train_id, direction)``.
    Raises AssertionError if a single-track block holds more than one train
    or opposing trains, or a double-track block holds more than one train
    in the same direction.
    """
    for block, trains in occupancy.items():
        trains = list(trains)
        if network.is_single(block):
            if len(trains) > 1:
                raise AssertionError(
                    f"single-track block {block} holds {len(trains)} trains: {trains}"
                )
        else:
            for direction in (1, -1):
                same = [t for t in trains if t[1] == direction]
                if len(same) > 1:
                    raise AssertionError(
                        f"double-track block {block} holds {len(same)} trains "
                        f"in direction {direction}: {same}"
                    )


# --------------------------------------------------------------------------
# Scenarios and demand generation
# --------------------------------------------------------------------------

# count: trains spawned; mean_gap: mean ticks between scheduled departures;
# weights: class mix; cross: fraction whose journey crosses the whole
# single-track stretch (origin on one side, destination on the other).
SCENARIOS = {
    "light": {
        "description": "Sparse mixed traffic; signalling should barely matter.",
        "count": 14,
        "mean_gap": 34.0,
        "weights": {"express": 0.35, "local": 0.45, "freight": 0.20},
        "cross": 0.65,
    },
    "rush_hour": {
        "description": "Dense express/local traffic in both directions.",
        "count": 56,
        "mean_gap": 12.0,
        "weights": {"express": 0.45, "local": 0.45, "freight": 0.10},
        "cross": 0.80,
    },
    "single_track_bottleneck": {
        "description": "Every train crosses the single-track stretch, both ways.",
        "count": 48,
        "mean_gap": 14.0,
        "weights": {"express": 0.35, "local": 0.40, "freight": 0.25},
        "cross": 1.00,
    },
    "disruption": {
        "description": "Moderate traffic, one double-track block closed for a "
        "window, plus one very late freight.",
        "count": 40,
        "mean_gap": 15.0,
        "weights": {"express": 0.35, "local": 0.45, "freight": 0.20},
        "cross": 0.80,
        # Block 5 (the eastbound exit from the stretch) closed [200, 290).
        "closure": {"block": 5, "start": 200, "end": 290},
    },
    "freight_surge": {
        "description": "Bulk freight floods the line; expresses must thread through.",
        "count": 48,
        "mean_gap": 14.0,
        "weights": {"express": 0.20, "local": 0.25, "freight": 0.55},
        "cross": 0.85,
    },
}


def _pick(rng: random.Random, weights: dict) -> str:
    r = rng.random()
    acc = 0.0
    for kind in ("express", "local", "freight"):
        acc += weights[kind]
        if r < acc:
            return kind
    return "freight"


def generate_demand(scenario: str, seed: int = 42, network: Network = None):
    """Generate the demand for (scenario, seed) as a list of Train.

    This is policy-independent: every policy is run on the identical list,
    so differences in metrics come from signalling, not from luck.
    """
    if scenario not in SCENARIOS:
        raise ValueError(
            f"unknown scenario {scenario!r}; expected one of {sorted(SCENARIOS)}"
        )
    net = network or default_network()
    spec = SCENARIOS[scenario]
    rng = random.Random(f"railway-protocol:{scenario}:{seed}")

    stretches = net.stretches()
    if stretches:
        stretch = stretches[0]
        west_edge = stretch[0]          # station index at west end of stretch
        east_edge = stretch[-1] + 1     # station index at east end
    else:  # degenerate network: split in the middle
        west_edge = net.stations // 2 - 1
        east_edge = net.stations // 2

    trains = []
    tick = rng.randint(0, 10)
    for i in range(spec["count"]):
        kind = _pick(rng, spec["weights"])
        if rng.random() < spec["cross"]:
            # Cross the stretch: origin on one side, destination on the other.
            if rng.random() < 0.5:
                origin = rng.randint(0, west_edge)
                dest = rng.randint(east_edge, net.stations - 1)
            else:
                origin = rng.randint(east_edge, net.stations - 1)
                dest = rng.randint(0, west_edge)
        else:
            # Short hop that may or may not touch the stretch.
            origin = rng.randint(0, net.stations - 1)
            dest = origin
            while dest == origin:
                dest = max(0, min(net.stations - 1, origin + rng.randint(-4, 4)))
        trains.append(Train(id=i, kind=kind, origin=origin, dest=dest, depart=tick))
        tick += max(1, int(rng.expovariate(1.0 / spec["mean_gap"])))

    if scenario == "disruption":
        # One very late freight, dropped into the middle of the closure
        # window, running the full line westbound.
        trains.append(
            Train(
                id=len(trains),
                kind="freight",
                origin=net.stations - 1,
                dest=0,
                depart=255,
            )
        )
        trains.sort(key=lambda t: (t.depart, t.id))
        trains = [
            Train(id=i, kind=t.kind, origin=t.origin, dest=t.dest, depart=t.depart)
            for i, t in enumerate(trains)
        ]
    return trains
