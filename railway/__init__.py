"""Railway Protocol: request scheduling as railway signalling.

Simulation only.  See CONTRACT.md and railway/core.py / railway/sim.py.
"""

from .core import (
    POLICIES,
    SCENARIOS,
    Network,
    Train,
    check_block_safety,
    default_network,
    free_flow_arrival,
    generate_demand,
)
from .sim import simulate

__all__ = [
    "Train",
    "Network",
    "default_network",
    "simulate",
    "generate_demand",
    "free_flow_arrival",
    "check_block_safety",
    "SCENARIOS",
    "POLICIES",
]
