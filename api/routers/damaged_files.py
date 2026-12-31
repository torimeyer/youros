"""Show damaged data files, and let the Mac owner start fresh without one."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import native_approval
from services.damaged_files import list_damaged, start_fresh

router = APIRouter(tags=["damaged-files"])


class StartFreshRequest(BaseModel):
    file: str


@router.get("/damaged-files")
async def get_damaged_files():
    return list_damaged()


@router.post("/damaged-files/start-fresh")
async def start_fresh_without_file(body: StartFreshRequest):
    """Stop waiting for a damaged file. The damaged copy is kept."""
    await native_approval.authorize("storage.fresh", body.file)
    if not start_fresh(body.file):
        raise HTTPException(status_code=404, detail="That damaged file is no longer listed.")
    return {"ok": True, "file": body.file}
