"""Real-world defect dataset from human-written projects' git history.

    from evivibe.dataset import github, benchmark
    index = github.harvest_dataset("data/gitbench", max_per_repo=3)
    result = benchmark.run_benchmark("data/gitbench")
"""

from . import github, benchmark

__all__ = ["github", "benchmark"]
