from fastapi import FastAPI
from gyoci.api.routes import health, scheduling

app = FastAPI(title="Gyo-CI API", version="0.1.0")

# Include routers
app.include_router(health.router)
app.include_router(scheduling.router, prefix="/api/v1", tags=["scheduling"])
