"""Deterministic exact-key assignments for one Mutmut package/domain pair."""

from __future__ import annotations

from heapq import heappop, heappush

SHARD_COUNTS = {("core", "unit"): 2, ("core", "fixture"): 6}


def shard_indices(package: str, domain: str) -> range:
    return range(1, SHARD_COUNTS.get((package, domain), 1) + 1)


def artifact_name(package: str, domain: str, shard: int) -> str:
    return f"mutmut-leg-{package}-{domain}-{shard}"


def balanced_keys(weights: dict[str, float], count: int) -> list[list[str]]:
    """Place the most expensive key next on the least-loaded runner."""
    assignments: list[list[str]] = [[] for _ in range(count)]
    # Ties are settled by key count, then by shard number. Zero-route keys also spread.
    loads = [(0.0, 0, index) for index in range(count)]
    for key in sorted(weights, key=lambda key: (-weights[key], key)):
        weight, size, index = heappop(loads)
        assignments[index].append(key)
        heappush(loads, (weight + weights[key], size + 1, index))
    return assignments
