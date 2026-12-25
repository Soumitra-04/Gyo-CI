from fastapi import APIRouter, HTTPException
from gyoci.core.allocator import Allocator
from gyoci.schemas.execution_plan import SchedulingRequest, SchedulingResponse

router = APIRouter()

@router.post("/schedule", response_model=SchedulingResponse)
async def schedule_tests(request: SchedulingRequest):
    try:
        # Create an allocator with the provided runners
        allocator = Allocator(request.runners)

        # Allocate the batch of test suites
        results = allocator.allocate_batch(request.test_suites)

        return SchedulingResponse(allocations=results)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"An unexpected error occurred: {str(e)}")
