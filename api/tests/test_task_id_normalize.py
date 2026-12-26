"""Task numbers must match however they are written (ledger, display, front matter)."""
import json

import pytest

from services.ostk import OstkService


@pytest.mark.parametrize("raw,expected", [
    ("\u2192007", "7"), ("->007", "7"), ("007", "7"), (7, "7"), ("\u21927", "7"),
    ("\u21921323", "1323"), ("100", "100"), ("\u2192000", "0"),
    ("t-001", "t-001"), ("", ""), (None, ""),
])
def test_normalize_task_id(raw, expected):
    assert OstkService._normalize_task_id(raw) == expected


@pytest.mark.asyncio
async def test_priority_change_finds_a_padded_task_number(tmp_path):
    """A new user's first tasks are shown as 007 but stored as 7."""
    ledger = tmp_path / ".ostk" / "needles" / "issues.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"id": 7, "title": "x", "priority": "P2"}) + "\n")
    svc = OstkService.__new__(OstkService)
    svc.cwd = str(tmp_path)
    await svc.update_task_priority("\u2192007", "P0")
    assert json.loads(ledger.read_text())["priority"] == "P0"
