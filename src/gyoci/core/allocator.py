"""In-memory runner allocation for Gyo-CI (Python 3.10+, Pydantic v2).

The scheduler supplies dependency-ready suites in priority order. This module
only reserves resources. The caller launches jobs and releases reservations on
completion, cancellation or launch failure. Use one allocator per runner pool
in a single process. Separate processes need a shared reservation store.

Example:
    pool = Allocator([Runner(runner_id="linux", total_cpu=4, total_memory=8192)])
    result = pool.allocate(Request(suite_id="unit", required_cpu=1, required_memory=512))
    if result.allocation:
        pool.release(result.allocation.suite_id)

CPU is measured in cores, memory in MB, and duration in seconds. Runner
capacity is the budget this allocator exclusively controls. Start with an
empty pool of reservations. No external runner discovery or polling occurs.
"""
from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from enum import Enum
from math import isfinite
from threading import Lock
from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
PositiveFloat = Annotated[float, Field(gt=0, allow_inf_nan=False)]
PositiveInt = Annotated[int, Field(gt=0, strict=True)]


class _Model(BaseModel):
    """Immutable values can safely be returned to callers."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)


class Request(_Model):
    """Subset of TestSuite consumed by allocation. Extra object attributes are ignored."""

    suite_id: Identifier
    required_cpu: PositiveFloat | None = None
    required_memory: PositiveInt | None = None
    estimated_duration: PositiveFloat | None = None


class SuiteLike(Protocol):
    """Structural interface implemented by Request and Gyo-CI TestSuite."""

    @property
    def suite_id(self) -> str: ...
    @property
    def required_cpu(self) -> float | None: ...
    @property
    def required_memory(self) -> int | None: ...
    @property
    def estimated_duration(self) -> float | None: ...


class Runner(_Model):
    """Capacity of one runner. Increase the slot limit only for concurrent workers."""

    runner_id: Identifier
    total_cpu: PositiveFloat
    total_memory: PositiveInt
    max_concurrent_jobs: PositiveInt = 1
    online: bool = True


class Allocation(_Model):
    """Resources held until release. Duration is advisory, never a timeout."""

    suite_id: Identifier
    runner_id: Identifier
    allocated_cpu: PositiveFloat
    allocated_memory: PositiveInt
    estimated_duration: PositiveFloat | None = None


class AllocationStatus(str, Enum):
    """DEFERRED can be retried. UNSCHEDULABLE requires a capacity change."""

    ALLOCATED = "allocated"
    DEFERRED = "deferred"
    UNSCHEDULABLE = "unschedulable"


class AllocationResult(_Model):
    """An assignment on success or a diagnostic on failure."""

    suite_id: Identifier
    status: AllocationStatus
    allocation: Allocation | None = None
    reason: str | None = None


class RunnerState(_Model):
    """Point-in-time snapshot. Utilization values are fractions from zero to one."""

    runner: Runner
    available_cpu: float
    available_memory: int
    active_jobs: int

    @property
    def cpu_utilization(self) -> float:
        return 1 - self.available_cpu / self.runner.total_cpu

    @property
    def memory_utilization(self) -> float:
        return 1 - self.available_memory / self.runner.total_memory

    @property
    def slot_utilization(self) -> float:
        return self.active_jobs / self.runner.max_concurrent_jobs


class Demand(_Model):
    """Concrete resource requirements after applying the configured defaults."""

    cpu: PositiveFloat
    memory: PositiveInt


class ScoringPolicy(Protocol):
    """Implement a pure, fast score function. It runs inside the allocator lock."""

    def score(self, demand: Demand, state: RunnerState) -> float:
        """Return a finite score for an eligible runner. Higher is better."""
        ...


class HeadroomPolicy:
    """Prefer spare capacity after placement. Larger machines may score higher."""

    def score(self, demand: Demand, state: RunnerState) -> float:
        """Weight remaining CPU, memory and job slots by 40%, 40% and 20%."""
        runner = state.runner
        cpu = (state.available_cpu - demand.cpu) / runner.total_cpu
        memory = (state.available_memory - demand.memory) / runner.total_memory
        slots = 1 - (state.active_jobs + 1) / runner.max_concurrent_jobs
        return 0.4 * cpu + 0.4 * memory + 0.2 * slots


class Allocator:
    """Thread-safe reservations within one process, keyed by active suite ID.

    Missing requirements default to 1 core and 512 MB. Override both using
    defaults=Demand(...). Use distinct suite IDs for concurrent runs.
    """

    def __init__(
        self,
        runners: Iterable[Runner],
        *,
        defaults: Demand | None = None,
        policy: ScoringPolicy | None = None,
    ) -> None:
        """Register runners. Duplicate IDs are configuration errors."""
        self._runners: dict[str, Runner] = {}
        for runner in runners:
            if runner.runner_id in self._runners:
                raise ValueError(f"Duplicate runner ID: {runner.runner_id}")
            self._runners[runner.runner_id] = runner
        self._defaults = defaults or Demand(cpu=1, memory=512)
        self._policy = policy if policy is not None else HeadroomPolicy()
        self._active: dict[str, Allocation] = {}
        self._lock = Lock()

    def set_online(self, runner_id: str, online: bool) -> None:
        """Toggle admission without discarding existing jobs. Unknown IDs raise KeyError."""
        if not isinstance(online, bool):
            raise TypeError("online must be a bool")
        with self._lock:
            runner = self._runners[runner_id]
            self._runners[runner_id] = runner.model_copy(update={"online": online})

    def _demand(self, request: Request) -> Demand:
        """Resolve missing fields independently. Explicit zero is rejected at validation."""
        return Demand(
            cpu=request.required_cpu or self._defaults.cpu,
            memory=request.required_memory or self._defaults.memory,
        )

    def _states(self) -> dict[str, RunnerState]:
        """Derive capacity from active records under lock, avoiding counter drift."""

        cpu = {key: Decimal(str(r.total_cpu)) for key, r in self._runners.items()}
        memory = {key: r.total_memory for key, r in self._runners.items()}
        jobs = dict.fromkeys(self._runners, 0)
        for reservation in self._active.values():
            key = reservation.runner_id
            cpu[key] -= Decimal(str(reservation.allocated_cpu))
            memory[key] -= reservation.allocated_memory
            jobs[key] += 1
        return {
            key: RunnerState(
                runner=runner,
                available_cpu=float(cpu[key]),
                available_memory=memory[key],
                active_jobs=jobs[key],
            )
            for key, runner in self._runners.items()
        }

    def get_resource_utilization(self) -> dict[str, RunnerState]:
        """Return independent snapshots including idle and offline runners."""
        with self._lock:
            return self._states()

    @staticmethod
    def is_compatible(demand: Demand, runner: Runner) -> bool:
        """Check physical capacity regardless of current load or online status."""
        return demand.cpu <= runner.total_cpu and demand.memory <= runner.total_memory

    @staticmethod
    def is_available(demand: Demand, state: RunnerState) -> bool:
        """Check whether an online runner has enough free slots, cores and memory."""
        return (
            state.runner.online
            and state.active_jobs < state.runner.max_concurrent_jobs
            and demand.cpu <= state.available_cpu
            and demand.memory <= state.available_memory
        )

    def get_eligible_runners(self, suite: SuiteLike) -> list[RunnerState]:
        """Preview eligible runners. A preview does not reserve capacity."""
        demand = self._demand(Request.model_validate(suite))
        return [
            state for state in self.get_resource_utilization().values()
            if self.is_available(demand, state)
        ]

    def _select_runner(self, demand: Demand) -> Runner | None:
        """Score only eligible candidates under lock. Break ties by smallest ID."""
        best: tuple[float, str] | None = None
        for key, state in self._states().items():
            if not self.is_available(demand, state):
                continue
            score = self._policy.score(demand, state)
            if not isfinite(score):
                raise ValueError(f"Non-finite policy score for {key}")
            candidate = (-score, key)
            if best is None or candidate < best:
                best = candidate
        return self._runners[best[1]] if best is not None else None

    def _reserve(self, request: Request) -> AllocationResult:
        """Select and commit one assignment while the caller holds the lock."""
        key = request.suite_id
        if key in self._active:
            raise ValueError(f"Suite already allocated: {key}")
        demand = self._demand(request)
        runner = self._select_runner(demand)
        if runner is None:
            possible = any(self.is_compatible(demand, r) for r in self._runners.values())
            return AllocationResult(
                suite_id=key,
                status=AllocationStatus.DEFERRED if possible else AllocationStatus.UNSCHEDULABLE,
                reason="Compatible runners are busy or offline." if possible
                else f"No runner supports {demand.cpu} cores and {demand.memory} MB.",
            )
        assignment = Allocation(
            suite_id=key,
            runner_id=runner.runner_id,
            allocated_cpu=demand.cpu,
            allocated_memory=demand.memory,
            estimated_duration=request.estimated_duration,
        )
        result = AllocationResult(
            suite_id=key, status=AllocationStatus.ALLOCATED, allocation=assignment
        )
        self._active[key] = assignment
        return result

    def allocate(self, suite: SuiteLike) -> AllocationResult:
        """Atomically reserve one suite. Invalid or already active suites raise ValueError."""
        request = Request.model_validate(suite)
        with self._lock:
            return self._reserve(request)

    def allocate_batch(self, suites: Iterable[SuiteLike]) -> list[AllocationResult]:
        """Try ready suites in supplied order, returning one result per input.

        Deferred or impossible placements do not stop later attempts. Duplicate
        IDs, validation errors or policy exceptions leave the original pool intact.
        """
        requests = [Request.model_validate(suite) for suite in suites]
        if len({request.suite_id for request in requests}) != len(requests):
            raise ValueError("Duplicate suite ID in batch")
        with self._lock:
            previous = self._active.copy()
            try:
                return [self._reserve(request) for request in requests]
            except Exception:
                self._active = previous
                raise

    def release(self, suite_id: str) -> bool:
        """Free a reservation after any terminal outcome. Return False if absent."""
        with self._lock:
            return self._active.pop(suite_id.strip(), None) is not None
