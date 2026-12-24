from fastapi import APIRouter

from app.api.v1 import agents, alerts, audit, auth, cases, dashboard, feed, policies, system

api_router = APIRouter(prefix="/api/v1")
for r in (auth.router, dashboard.router, alerts.router, cases.router, agents.router, audit.router, system.router, feed.router, policies.router):
    api_router.include_router(r)
