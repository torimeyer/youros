"""Approval endpoint for risky chat tools (run_command, send_email).

The chat UI calls this when the user clicks Approve or Deny on a tool preview.
This is the only way an approval id becomes usable.
"""

from fastapi import APIRouter, HTTPException

from services import tool_approvals

router = APIRouter(tags=["chat"])


@router.post("/chat/tool-approvals/{approval_id}/approve")
async def approve_tool_action(approval_id: str):
    if not tool_approvals.approve(approval_id):
        raise HTTPException(status_code=404, detail="That approval request has expired or does not exist.")
    return {"ok": True, "approval_id": approval_id}


@router.post("/chat/tool-approvals/{approval_id}/deny")
async def deny_tool_action(approval_id: str):
    if not tool_approvals.deny(approval_id):
        raise HTTPException(status_code=404, detail="That approval request has expired or does not exist.")
    return {"ok": True, "approval_id": approval_id}
