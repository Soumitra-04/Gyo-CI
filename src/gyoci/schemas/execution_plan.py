from pydantic import BaseModel
from gyoci.schemas.test_suite import TestSuite
from gyoci.core.allocator import Runner, AllocationResult

class SchedulingRequest(BaseModel):
    test_suites: list[TestSuite]
    runners: list[Runner]

class SchedulingResponse(BaseModel):
    allocations: list[AllocationResult]
