"""Research evidence layer: novelty, hypotheses and baseline comparisons."""

from .benchmark import build_benchmark
from .compliance import build_compliance
from .novelty import ADVANTAGES, HYPOTHESES, NOVELTY

__all__ = [
    "ADVANTAGES",
    "HYPOTHESES",
    "NOVELTY",
    "build_benchmark",
    "build_compliance",
]
