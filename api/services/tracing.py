"""Structured audit tracing for myOS.

Two tiers:
  A. Durable audit entries -> .ostk/audit.jsonl
  B. Structured log lines  -> backend logger (per-request, not durable)

All functions are wrapped in try/except and will never raise.
"""
import json
import logging
import os
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config as _config
from config import PROJECT_ROOT
from services.app_paths import get_engine_ostk_dir, is_bundled_app

logger = logging.getLogger(__name__)

_DEFAULT_PROJECT_ROOT = PROJECT_ROOT

# Per-request trace ID. Set by TraceMiddleware for each HTTP request.
# Default is empty string so callers never receive None.
_trace_id_var: ContextVar[str] = ContextVar("_trace_id_var", default="")


def get_trace_id() -> str:
    """Return the trace ID for the current request context."""
    return _trace_id_var.get()


def _resolve_audit_ostk_dir() -> Path:
    """Resolve the mutable .ostk directory for audit.jsonl."""
    if is_bundled_app() or os.environ.get("YOUROS_OSTK_STATE_DIR", "").strip():
        return get_engine_ostk_dir(_config.PROJECT_ROOT)
    if PROJECT_ROOT != _DEFAULT_PROJECT_ROOT:
        patched = Path(PROJECT_ROOT)
        legacy_parent = patched.parent / ".ostk"
        if legacy_parent.is_dir() and not patched.exists():
            return legacy_parent
        return get_engine_ostk_dir(patched)
    return Path(_config.OSTK_DIR)


def trace_event(name: str, **kwargs: Any) -> None:
    """Emit one structured audit event.

    Tier A: appends a JSON line to .ostk/audit.jsonl (durable).
    Tier B: logs a JSON line at INFO level (per-request, not durable).

    Never raises. Any exception is silently swallowed so instrumentation
    can never break a request path.
    """
    try:
        ts = datetime.now(timezone.utc).isoformat()
        trace_id = _trace_id_var.get()
        payload: dict[str, Any] = {
            "ts": ts,
            "trace_id": trace_id,
            "event": name,
        }
        payload.update(kwargs)

        line = json.dumps(payload, default=str)

        # Tier B: structured log (always)
        logger.info(line)

        # Tier A: durable append to project .ostk/audit.jsonl
        try:
            ostk_dir = _resolve_audit_ostk_dir()
            audit_path = ostk_dir / "audit.jsonl"
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            with audit_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass  # audit write failure must never surface

    except Exception:
        pass  # tracing must never raise
