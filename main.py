from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.core.config import settings
from app.core.cors import setup_cors
from app.core.rate_limit import setup_rate_limit
from app.core.wsgi import make_wsgi_application
from app.db.session import Base, engine
from app.routers import admin, auth, devices, notifications
from app.services.scheduler import shutdown_scheduler, start_scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    start_scheduler()
    try:
        yield
    finally:
        shutdown_scheduler()
        await engine.dispose()


app = FastAPI(
    title="Student Notifications API",
    description="FastAPI backend for student notification system",
    version="1.0.0",
    root_path=settings.API_ROOT_PATH,
    lifespan=lifespan,
)

setup_cors(app)
setup_rate_limit(app)

app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(notifications.router, prefix="/notifications", tags=["notifications"])
app.include_router(admin.router, prefix="/admin", tags=["admin"])
app.include_router(devices.router, prefix="/devices", tags=["devices"])


@app.get("/health")
async def health_check():
    return {"status": "healthy"}


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse(url="/docs")


# Expose a WSGI `application` callable for cPanel Phusion Passenger
# (`passenger_wsgi.py` loads `main.py` and reads `wsgi.application`).
application = make_wsgi_application(app)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
