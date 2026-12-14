from fastapi import APIRouter

from app.api.v1 import devices, incidents, logs, stats, telemetry, users, work_orders, zones

api_router = APIRouter()
api_router.include_router(users.router)
api_router.include_router(zones.router)
api_router.include_router(work_orders.router)
api_router.include_router(incidents.router)
api_router.include_router(logs.router)
api_router.include_router(devices.router)
api_router.include_router(stats.router)
api_router.include_router(telemetry.router)
