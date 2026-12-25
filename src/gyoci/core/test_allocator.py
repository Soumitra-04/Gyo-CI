"""Run beside allocator.py with python -m unittest -v test_allocator."""
import sys
import unittest
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel, ValidationError

from gyoci.core.allocator import (
    AllocationStatus as Status,
    Allocator,
    Demand,
    HeadroomPolicy,
    Request,
    Runner,
)


def worker(name="linux", cpu=4, memory=4096, slots=1, online=True):
    """Build independent test runners without external services."""
    return Runner(
        runner_id=name, total_cpu=cpu, total_memory=memory,
        max_concurrent_jobs=slots, online=online,
    )


class AllocatorTests(unittest.TestCase):
    def check(self, label, actual, expected, *, approximate=False):
        """Display each observation before asserting so failures retain context."""
        def display(value):
            if isinstance(value, Status):
                return value.value
            if isinstance(value, list):
                return ", ".join(display(item) for item in value)
            if isinstance(value, float):
                return f"{value:.10g}"
            return str(value)

        print(f"  {label} | expected: {display(expected)} | actual: {display(actual)}",
              file=sys.stderr)
        if approximate:
            self.assertAlmostEqual(actual, expected)
        else:
            self.assertEqual(actual, expected)

    @contextmanager
    def expect_error(self, label, error):
        """Report the exception type and cause while retaining unittest checks."""
        with self.assertRaises(error):
            try:
                yield
            except Exception as exc:
                self.check(label, type(exc).__name__, error.__name__)
                reason = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
                print(f"    {reason}", file=sys.stderr)
                raise
            else:
                print(f"  {label} | expected: {error.__name__} | actual: no exception",
                      file=sys.stderr)

    def setUp(self):
        print(f"\n{self.id().split('.')[-1][5:].replace('_', ' ').capitalize()}",
              file=sys.stderr)
        self.pool = Allocator([worker()])
        self.unit = Request(suite_id="unit")

    def test_accepts_external_pydantic_suite(self):
        class TestSuite(BaseModel):
            suite_id: str = "db"
            command: str = "pytest tests/db"
            required_cpu: float = 2
            required_memory: int = 1024
            estimated_duration: float = 25
            priority: int = 3

        job = self.pool.allocate(TestSuite()).allocation
        self.check("CPU, memory (MB), duration (s)", (job.allocated_cpu, job.allocated_memory, job.estimated_duration),
                         (2, 1024, 25))

    def test_defaults_can_be_overridden_independently(self):
        pool = Allocator([worker()], defaults=Demand(cpu=2, memory=800))
        job = pool.allocate(Request(suite_id="db", required_cpu=1)).allocation
        self.check("CPU, memory (MB)", (job.allocated_cpu, job.allocated_memory), (1, 800))

    def test_invalid_input(self):
        for value in (0, -1, float("nan"), float("inf")):
            with self.subTest(value=value), self.expect_error(f"CPU={value}", ValidationError):
                Request(suite_id="unit", required_cpu=value)
        with self.expect_error("Zero slots", ValidationError):
            worker(slots=0)
        with self.expect_error("Blank suite ID", ValidationError):
            Request(suite_id="   ")

    def test_duplicate_runners(self):
        with self.expect_error("Duplicate runner", ValueError):
            Allocator([worker(), worker()])

    def test_empty_pool(self):
        self.check("Empty pool", Allocator([]).allocate(self.unit).status, Status.UNSCHEDULABLE)

    def test_impossible_requirements(self):
        for field, value in (("required_cpu", 5), ("required_memory", 4097)):
            result = self.pool.allocate(Request(suite_id="db", **{field: value}))
            self.check(f"{field}={value}", result.status, Status.UNSCHEDULABLE)
            self.check("Assignment", result.allocation, None)
            self.check("Reason supplied", bool(result.reason), True)
            print(f"    {result.reason}", file=sys.stderr)

    def test_offline_and_recovery(self):
        self.pool.set_online("linux", False)
        self.check("Offline", self.pool.allocate(self.unit).status, Status.DEFERRED)
        self.pool.set_online("linux", True)
        self.check("Back online", self.pool.allocate(self.unit).status, Status.ALLOCATED)

    def test_score_and_preview(self):
        pool = Allocator([worker("small"), worker("large", 8, 8192)])
        request = Request(suite_id="db", required_cpu=2, required_memory=2048)
        states = pool.get_eligible_runners(request)
        demand = Demand(cpu=2, memory=2048)
        self.check("Small runner score", HeadroomPolicy().score(demand, states[0]), 0.4, approximate=True)
        self.check("Large runner score", HeadroomPolicy().score(demand, states[1]), 0.6, approximate=True)
        self.check("Selected runner", pool.allocate(request).allocation.runner_id, "large")

    def test_ties_are_deterministic(self):
        pool = Allocator([worker("z"), worker("a")])
        self.check("Tie winner", pool.allocate(self.unit).allocation.runner_id, "a")

    def test_custom_policy_never_sees_ineligible_runners(self):
        class PreferSmall:
            def score(self, demand, state):
                assert state.runner.online and state.available_cpu >= demand.cpu
                return -state.available_cpu

        pool = Allocator([worker("off", online=False), worker("tiny", 0.5),
                          worker("big", 8), worker("small", 2)], policy=PreferSmall())
        self.check("Custom policy winner", pool.allocate(self.unit).allocation.runner_id, "small")

    def test_slot_limit_and_release(self):
        before = self.pool.get_resource_utilization()
        self.pool.allocate(self.unit)
        state = self.pool.get_resource_utilization()["linux"]
        self.check("CPU utilization", state.cpu_utilization, 0.25)
        self.check("Memory utilization", state.memory_utilization, 0.125)
        self.check("Slot utilization", state.slot_utilization, 1)
        self.check("Second request", self.pool.allocate(Request(suite_id="db")).status, Status.DEFERRED)
        self.check("Release", self.pool.release("unit"), True)
        self.check("Repeat release", self.pool.release("unit"), False)
        self.check("Capacity restored", self.pool.get_resource_utilization() == before, True)

    def test_resource_exhaustion_with_spare_slots(self):
        for runner in (worker(cpu=1, slots=2), worker(memory=512, slots=2)):
            pool = Allocator([runner])
            pool.allocate(self.unit)
            self.check(f"Second request with {runner.total_cpu} CPU, {runner.total_memory} MB", pool.allocate(Request(suite_id="db")).status, Status.DEFERRED)

    def test_fractional_cpu_exact_fit(self):
        pool = Allocator([worker(cpu=0.3, slots=2)])
        jobs = [Request(suite_id=str(n), required_cpu=n) for n in (0.1, 0.2)]
        self.check("Allocated jobs", sum(r.allocation is not None for r in pool.allocate_batch(jobs)), 2)
        self.check("Remaining CPU", pool.get_resource_utilization()["linux"].available_cpu, 0)

    def test_batch_order_and_partial_capacity(self):
        results = self.pool.allocate_batch([
            Request(suite_id="huge", required_cpu=100), self.unit, Request(suite_id="db")
        ])
        self.check("Suite order", [r.suite_id for r in results], ["huge", "unit", "db"])
        self.check("Assignment outcomes", [r.status for r in results],
                         [Status.UNSCHEDULABLE, Status.ALLOCATED, Status.DEFERRED])

    def test_duplicate_suite_and_batch_rollback(self):
        pool = Allocator([worker(slots=3)])
        pool.allocate(self.unit)
        before = pool.get_resource_utilization()
        with self.expect_error("Already active suite", ValueError):
            pool.allocate_batch([Request(suite_id="db"), self.unit])
        self.check("Capacity restored", pool.get_resource_utilization() == before, True)
        with self.expect_error("Duplicate suite in batch", ValueError):
            pool.allocate_batch([self.unit, self.unit])

    def test_policy_failure_rolls_back(self):
        class BadPolicy:
            def score(self, demand, state):
                return float("nan") if state.active_jobs else 1

        pool = Allocator([worker(slots=2)], policy=BadPolicy())
        with self.expect_error("Invalid policy score", ValueError):
            pool.allocate_batch([self.unit, Request(suite_id="db")])
        self.check("Active jobs after rollback", pool.get_resource_utilization()["linux"].active_jobs, 0)

    def test_threads_cannot_overbook(self):
        pool = Allocator([worker(slots=3)])
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(pool.allocate, [
                Request(suite_id=str(i)) for i in range(40)
            ]))
        self.check("Accepted out of 40", sum(r.status == Status.ALLOCATED for r in results), 3)
        self.check("Active jobs", pool.get_resource_utilization()["linux"].active_jobs, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
