"""Seeded sparse and dense cycle-analysis throughput benchmark."""

from __future__ import annotations

import random
import time

from omniagent.dependency_analysis import DependencyGraph


def run(seed: int = 71) -> None:
    randomizer = random.Random(seed)
    for size in (100, 500, 1_000):
        for label, density in (("sparse", 2), ("dense", 12)):
            graph = DependencyGraph(max_nodes=size, max_edges=size * density * 2)
            started = time.perf_counter()
            for source in range(size):
                for _ in range(density):
                    target = randomizer.randrange(size)
                    graph.add_edge(str(source), str(target))
            elapsed = time.perf_counter() - started
            first = graph.cycle_witnesses()
            stable = first == graph.cycle_witnesses()
            print(f"{label} nodes={size} edges={len(graph.edges)} stable={stable} "
                  f"analysis_cycles_per_second={1 / elapsed:.1f}")


if __name__ == "__main__":
    run()
