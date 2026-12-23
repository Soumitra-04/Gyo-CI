"""
Test suite schemas for Gyo-CI.

This module defines Pydantic models for representing test suites, their execution
status, and execution results. These models are independent of scheduling, allocation,
and execution logic.
"""

from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class TestSuiteStatus(str, Enum):
    """
    Enumeration representing the lifecycle status of a test suite during CI execution.

    Status flow typically follows: PENDING -> QUEUED -> ASSIGNED -> RUNNING -> PASSED/FAILED/CANCELLED
    """

    PENDING = "PENDING"
    """Test suite is defined but not yet queued for execution."""
    QUEUED = "QUEUED"
    """Test suite is queued and waiting for an available runner."""
    ASSIGNED = "ASSIGNED"
    """Test suite has been assigned to a runner but has not started executing."""
    RUNNING = "RUNNING"
    """Test suite is currently executing on a runner."""
    PASSED = "PASSED"
    """Test suite completed successfully."""
    FAILED = "FAILED"
    """Test suite execution failed."""
    CANCELLED = "CANCELLED"
    """Test suite was cancelled before or during execution."""


class TestSuite(BaseModel):
    """
    Represents an individual test suite that can be scheduled and allocated to a runner.

    This model captures the definition and requirements of a test suite. Metrics such as
    estimated_duration, required_cpu, and required_memory may be manually assigned or
    synthetically generated during initial development, as real CI execution history
    is not yet available.

    Attributes:
        suite_id: Unique identifier for the test suite.
        name: Human-readable test suite name.
        command: Command or execution instruction associated with the test suite.
        estimated_duration: Estimated execution time in seconds (optional, synthetic).
        required_cpu: Minimum CPU cores required (optional, synthetic).
        required_memory: Minimum memory required in MB (optional, synthetic).
        dependencies: List of suite IDs that must complete before this suite can run.
        priority: Integer representing scheduling priority (convention defined separately).
        failure_impact: Severity/importance of failure on a 0-100 scale.
                        This is a severity score, NOT a probability of PR rejection.
        is_mandatory: Whether the test suite must always execute.
        blocks_merge: Whether failure of this suite should block merging, per repo policy.
                      This is repository-policy information, NOT a decision the allocator makes.
    """

    model_config = ConfigDict(
        str_strip_whitespace=True,
        validate_assignment=True,
        extra="forbid",
    )

    suite_id: str = Field(
        ...,
        description="Unique identifier for the test suite.",
    )
    name: str = Field(
        ...,
        description="Human-readable test suite name.",
    )
    command: str = Field(
        ...,
        description="Command or execution instruction associated with the test suite.",
    )
    estimated_duration: Optional[float] = Field(
        default=None,
        description="Estimated execution time in seconds. Initially synthetic or manually assigned.",
        gt=0,
    )
    required_cpu: Optional[int] = Field(
        default=None,
        description="Minimum CPU cores required. Initially synthetic or manually assigned.",
        gt=0,
    )
    required_memory: Optional[int] = Field(
        default=None,
        description="Minimum memory required in MB. Initially synthetic or manually assigned.",
        gt=0,
    )
    dependencies: list[str] = Field(
        default_factory=list,
        description="List of suite IDs that must be completed before this suite can run.",
    )
    priority: int = Field(
        ...,
        description="Integer representing scheduling priority. Priority convention defined separately.",
    )
    failure_impact: float = Field(
        ...,
        description="Severity/importance of failure on a 0-100 scale. This is a severity score, NOT a probability of PR rejection.",
        ge=0,
        le=100,
    )
    is_mandatory: bool = Field(
        default=False,
        description="Whether the test suite must always execute.",
    )
    blocks_merge: bool = Field(
        default=False,
        description="Whether failure of this suite should block merging, subject to repository policy. This is repository-policy information, NOT a decision the allocator should independently make.",
    )

    @field_validator("suite_id")
    @classmethod
    def suite_id_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("suite_id must not be empty or contain only whitespace")
        return v.strip()

    @field_validator("name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("name must not be empty or contain only whitespace")
        return v.strip()

    @field_validator("command")
    @classmethod
    def command_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("command must not be empty or contain only whitespace")
        return v.strip()

    @field_validator("dependencies")
    @classmethod
    def validate_dependencies(cls, v: list[str]) -> list[str]:
        # Check for duplicate IDs
        seen: set[str] = set()
        for dep in v:
            if not dep or not dep.strip():
                raise ValueError("dependency IDs must not be empty")
            dep_stripped = dep.strip()
            if dep_stripped in seen:
                raise ValueError("dependencies must not contain duplicate IDs")
            seen.add(dep_stripped)
        return [dep.strip() for dep in v]

    @field_validator("failure_impact")
    @classmethod
    def validate_failure_impact(cls, v: float) -> float:
        if v < 0 or v > 100:
            raise ValueError("failure_impact must be between 0 and 100 inclusive")
        return v

    @field_validator("estimated_duration")
    @classmethod
    def validate_estimated_duration(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and v <= 0:
            raise ValueError("estimated_duration must be greater than zero when provided")
        return v

    @field_validator("required_cpu")
    @classmethod
    def validate_required_cpu(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v <= 0:
            raise ValueError("required_cpu must be greater than zero when provided")
        return v

    @field_validator("required_memory")
    @classmethod
    def validate_required_memory(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v <= 0:
            raise ValueError("required_memory must be greater than zero when provided")
        return v

    @model_validator(mode="after")
    def validate_no_self_dependency(self) -> "TestSuite":
        if self.suite_id in self.dependencies:
            raise ValueError("a suite must not depend on itself")
        return self


class TestSuiteResult(BaseModel):
    """
    Represents the execution outcome of a test suite.

    This model is distinct from TestSuite: TestSuite defines what a test suite is and its
    requirements, while TestSuiteResult captures what happened when it was executed.

    Attributes:
        suite_id: ID of the executed test suite.
        status: Execution status of the test suite.
        actual_duration: Actual execution time in seconds (non-negative).
        failure_message: Optional string containing failure details (absent for success).
        runner_id: ID of the runner that executed the suite.
    """

    model_config = ConfigDict(
        str_strip_whitespace=True,
        validate_assignment=True,
        extra="forbid",
    )

    suite_id: str = Field(
        ...,
        description="ID of the executed test suite.",
    )
    status: TestSuiteStatus = Field(
        ...,
        description="Execution status of the test suite.",
    )
    actual_duration: float = Field(
        ...,
        description="Actual execution time in seconds.",
        ge=0,
    )
    failure_message: Optional[str] = Field(
        default=None,
        description="Optional failure details. May be absent for successful executions.",
    )
    runner_id: str = Field(
        ...,
        description="ID of the runner that executed the suite.",
    )

    @field_validator("suite_id")
    @classmethod
    def suite_id_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("suite_id must not be empty")
        return v.strip()

    @field_validator("runner_id")
    @classmethod
    def runner_id_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("runner_id must not be empty")
        return v.strip()

    @field_validator("actual_duration")
    @classmethod
    def validate_actual_duration(cls, v: float) -> float:
        if v < 0:
            raise ValueError("actual_duration must be non-negative")
        return v