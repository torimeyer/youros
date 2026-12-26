"""Agent teams: one parent task, several teammates, and a shared task list.

Part of ``routers.agents``, which includes this router. Import that module, not
this one, so every route is registered in the right order.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import recent_deletes
from services import teams as _teams_svc
from services.ostk import ostk

router = APIRouter()


class _TeamCreate(BaseModel):
    parent_task_id: str
    description: str = ""


class _TeamMemberAdd(BaseModel):
    agent_name: str
    role: str = "member"


class _TeamTaskAdd(BaseModel):
    task_id: str


@router.post("/teams")
async def create_team(body: _TeamCreate):
    team = _teams_svc.create_team(body.parent_task_id, body.description)
    return team


@router.get("/teams")
async def list_teams():
    return {"teams": _teams_svc.list_teams()}


@router.get("/teams/{team_id}")
async def get_team(team_id: str):
    team = _teams_svc.get_team(team_id)
    if team is None:
        raise HTTPException(status_code=404, detail=f"team {team_id!r} not found")
    return team


@router.post("/teams/{team_id}/members")
async def add_team_member(team_id: str, body: _TeamMemberAdd):
    try:
        team = _teams_svc.add_teammate(team_id, body.agent_name, body.role)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return team


@router.delete("/teams/{team_id}/members/{agent_name}")
async def remove_team_member(team_id: str, agent_name: str):
    try:
        team = _teams_svc.remove_teammate(team_id, agent_name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    recent_deletes.record_id(f"team-member:{team_id}:{agent_name}")
    return team


@router.post("/teams/{team_id}/tasks")
async def add_task_to_team(team_id: str, body: _TeamTaskAdd):
    try:
        team = _teams_svc.add_task_to_team(team_id, body.task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return team


@router.get("/teams/{team_id}/idle-check")
async def team_idle_check(team_id: str, agent_name: str = ""):
    """Check TeammateIdle gate for *agent_name* in *team_id*.

    Queries the live ostk open task list so the check reflects current
    state. The agent_name query param is optional; when absent returns
    the parent task open/closed status for the whole team.
    """
    team = _teams_svc.get_team(team_id)
    if team is None:
        raise HTTPException(status_code=404, detail=f"team {team_id!r} not found")
    try:
        raw_tasks = await ostk.list_tasks(status="open")
        open_ids = {t.get("id", "") for t in raw_tasks if t.get("id")}
    except Exception:
        open_ids = set()
    if not agent_name:
        parent_open = team["parent_task_id"] in open_ids
        return {
            "team_id": team_id,
            "parent_task_id": team["parent_task_id"],
            "parent_task_open": parent_open,
        }
    result = _teams_svc.teammate_idle_check(team_id, agent_name, open_ids)
    return {"team_id": team_id, "agent_name": agent_name, **result}
