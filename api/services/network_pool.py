"""A separate set of worker threads for slow internet calls.

``asyncio.to_thread`` shares one small pool across the whole app. When Google
calls stalled they filled it, and everything else that needed a worker,
including chat, waited minutes behind them. Calls to outside services run
here instead, so they can only slow each other down.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

MAX_WORKERS = 16
_pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="network")


async def run_network(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """Like ``asyncio.to_thread``, on the outside-services pool."""
    ctx = contextvars.copy_context()
    call = functools.partial(ctx.run, fn, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_pool, call)
