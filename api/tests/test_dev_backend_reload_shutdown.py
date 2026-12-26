"""A code reload must not wait forever on open live-update connections."""
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev-backend.sh"


def test_reload_mode_caps_graceful_shutdown():
    reload_launch = SCRIPT.read_text().split("exec uvicorn main:app")[-1]
    assert "--reload" in reload_launch
    assert "--timeout-graceful-shutdown" in reload_launch
