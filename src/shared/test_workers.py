"""How many parallel workers a run of the test suite uses.

One rule for the Publish gate and a plain ``pytest`` of the whole suite.  Counts
the CPUs this process may actually use, which can be fewer than the machine has.
Leaves two free so a run does not starve the live VibeNode it is testing.
"""

import os


def _usable_cpus() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):       # Windows, macOS
        return os.cpu_count() or 2


def worker_count() -> int:
    """xdist workers: each is its own interpreter.  Measured on 24 usable
    CPUs (Windows, the Publish gate's run): 8 / 16 / 22 workers took
    117 / 96 / 116 seconds, so past 16 the start-up of each interpreter
    costs more than it saves."""
    return max(2, min(16, _usable_cpus() - 2))


def fork_worker_count() -> int:
    """Forked workers (Linux): measured on 32 usable CPUs on an idle machine,
    three runs each, 12 / 16 / 24 workers averaged 33.5 / 31.0 / 30.3
    seconds.  12 to 16 is above the run-to-run spread; 16 to 24 is inside it,
    with the CPUs half idle at every count (the slowest files set the floor),
    so past 16 only the load goes up."""
    return max(2, min(16, _usable_cpus() - 2))
