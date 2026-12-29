"""Approval endpoints for risky chat tools (run_command, send_email, etc.).

The desktop and phone UIs use these endpoints to list pending approvals,
inspect an approval's status, and Approve or Deny a pending tool action.
Approvals can also continue server-side when a continuation callback is
registered or when ``continue_execution`` is requested.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from services import tool_approvals

router = APIRouter(tags=["chat"])


class ApproveToolRequest(BaseModel):
    continue_execution: bool = False


@router.get("/chat/tool-approvals/pending")
async def list_pending_tool_approvals():
    return {"approvals": tool_approvals.list_pending()}


@router.get("/chat/tool-approvals/follow-ups")
async def list_tool_follow_ups(chat_id: str):
    """Finished actions the given chat still has to carry on from."""
    return {"approval_ids": tool_approvals.list_follow_ups(chat_id)}


@router.get("/chat/tool-approvals/{approval_id}")
async def get_tool_approval_status(approval_id: str):
    record = tool_approvals.get_status(approval_id)
    if record is None:
        raise HTTPException(status_code=404, detail="That approval request has expired or does not exist.")
    return record


@router.post("/chat/tool-approvals/{approval_id}/approve")
async def approve_tool_action(
    approval_id: str,
    payload: Optional[ApproveToolRequest] = Body(default=None),
):
    continue_execution = bool(payload.continue_execution) if payload is not None else False
    if continue_execution:
        result = await tool_approvals.approve_and_run(approval_id)
    else:
        result = await tool_approvals.approve_and_continue(approval_id)
    if not result.get("ok"):
        raise HTTPException(
            status_code=404,
            detail="That approval request has expired, was already decided, or does not exist.",
        )
    response = {
        "ok": True,
        "approval_id": approval_id,
        "status": result["status"],
        "succeeded": result.get("succeeded"),
        "execution_result": result.get("execution_result"),
    }
    if result.get("execution_error"):
        response["execution_error"] = result["execution_error"]
    return response


@router.post("/chat/tool-approvals/{approval_id}/stop")
async def stop_tool_action(approval_id: str):
    """Stop an approved action that is still running."""
    if not await tool_approvals.stop(approval_id):
        raise HTTPException(status_code=409, detail="This action is not running any more.")
    return {"ok": True, "approval_id": approval_id}


class FollowUpRequest(BaseModel):
    chat_id: Optional[str] = None


@router.post("/chat/tool-approvals/{approval_id}/follow-up")
async def claim_tool_follow_up(approval_id: str, payload: Optional[FollowUpRequest] = Body(default=None)):
    """Let exactly one device tell the chat how an approved action ended."""
    record = tool_approvals.claim_follow_up(approval_id, payload.chat_id if payload else None)
    if record is None:
        raise HTTPException(status_code=409, detail="This action is still running or was already reported.")
    if payload is None:
        # An older phone app never confirms, so its claim is final. Otherwise a
        # second device would carry the chat on again a minute later.
        tool_approvals.confirm_follow_up(approval_id)
    return record


@router.post("/chat/tool-approvals/{approval_id}/deny")
async def deny_tool_action(approval_id: str):
    if not tool_approvals.deny(approval_id):
        raise HTTPException(status_code=404, detail="That approval request has expired or does not exist.")
    return {"ok": True, "approval_id": approval_id, "status": "denied"}
