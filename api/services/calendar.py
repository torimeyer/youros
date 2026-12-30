"""Google Calendar service.

Fetches events from the user's primary calendar and caches them locally.
Cache lives in ~/.youros/calendar_cache/ -- never inside the repo.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.network_pool import run_network
from services.atomic_io import atomic_write_text
from services.google_auth import get_credentials, is_authenticated
from services.youros_paths import youros_home

MYOS_DIR = youros_home()
CALENDAR_CACHE_DIR = MYOS_DIR / "calendar_cache"
EVENTS_CACHE_PATH = CALENDAR_CACHE_DIR / "events.json"

# 15 minutes TTL for the events cache.
_CACHE_TTL_SECONDS = 900

# Matches Google Calendar "where I'm working from" / WFH location markers.
# These are all-day recurring events that show up every day and carry no
# actionable info, so we strip them before the events reach the UI.
_WFH_PATTERN = re.compile(
    r"work\s+from|WFH|where\s+i'?m\s+working|working\s+from\s+home",
    re.IGNORECASE,
)


def _is_wfh_event(event: dict) -> bool:
    """Return True if the event is a daily WFH location marker."""
    summary = event.get("summary") or ""
    return bool(_WFH_PATTERN.search(summary))


def _ensure_dirs() -> None:
    CALENDAR_CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _build_calendar_service():
    """Build an authenticated Google Calendar API service object."""
    try:
        from googleapiclient.discovery import build
        from google.oauth2.credentials import Credentials
    except ImportError as exc:
        raise RuntimeError(
            "Google API client is not available on this server."
        ) from exc

    tokens = get_credentials()
    client_config = {}
    try:
        from services.google_auth import _load_client_config
        client_config = _load_client_config()
    except Exception:
        pass
    creds = Credentials(
        token=tokens.get("access_token"),
        refresh_token=tokens.get("refresh_token"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_config.get("client_id"),
        client_secret=client_config.get("client_secret"),
    )
    return build("calendar", "v3", credentials=creds)


def _load_cache() -> list[dict] | None:
    """Return cached events if they exist, are less than 15 minutes old,
    and were fetched for today's date.

    The cache stores ``{"fetched_date": "YYYY-MM-DD", "events": [...]}``.
    If the local calendar day has changed since the cache was written,
    the events are stale (they cover a different 7-day window) and must
    be re-fetched. This prevents the Calendar page from showing events
    from a previous month when the server stays running across midnight.
    """
    if not EVENTS_CACHE_PATH.exists():
        return None
    age = time.time() - EVENTS_CACHE_PATH.stat().st_mtime
    if age > _CACHE_TTL_SECONDS:
        return None
    try:
        raw = json.loads(EVENTS_CACHE_PATH.read_text())
    except Exception:
        return None
    # Support both old format (bare list) and new format (dict with date).
    if isinstance(raw, list):
        # Old format without date metadata. Treat as expired so we
        # re-fetch with the current date range.
        return None
    if not isinstance(raw, dict):
        return None
    today_str = datetime.now().strftime("%Y-%m-%d")
    if raw.get("fetched_date") != today_str:
        return None
    events = raw.get("events")
    # Defensive: if a previous version persisted an empty list, do not
    # serve it. Force a re-fetch so a brief earlier-today blip cannot
    # leave the Calendar page blank for the rest of the day.
    if not events:
        return None
    return events


def _save_cache(events: list[dict]) -> None:
    """Persist events with the fetch date so we can detect stale caches.

    Skip persisting an EMPTY events list. A transient zero-result fetch
    (network hiccup, momentary scope blip, or simply caught between two
    real syncs) would otherwise be pinned for the 15-minute TTL and the
    Calendar page would render blank even though the user has events.
    Letting the next request hit the API fresh on a zero result is the
    right tradeoff. If the calendar truly is empty, the next call still
    returns [] in well under a second. Regression guard for the
    "Calendar tab shows nothing" demo bug.
    """
    if not events:
        return
    today_str = datetime.now().strftime("%Y-%m-%d")
    payload = {"fetched_date": today_str, "events": events}
    atomic_write_text(EVENTS_CACHE_PATH, json.dumps(payload))


def _clear_cache() -> None:
    """Remove the cached events file."""
    if EVENTS_CACHE_PATH.exists():
        EVENTS_CACHE_PATH.unlink(missing_ok=True)


_DETAIL_FIELDS = ",description,recurringEventId,attendees(displayName,email,self,resource,responseStatus)"


def _fetch_events_sync(days: int = 7, details: bool = False) -> list[dict]:
    """Synchronous call to the Calendar API.

    ``details`` adds guests and notes. They are left out of the everyday list,
    which is saved to disk and sent to the phone.

    ``time_min`` is the START of TODAY in local time, not ``now``. The
    old code used ``datetime.now(tz=utc).isoformat()`` which, at 9:51
    PM Central, meant timeMin was 2:51 AM UTC **tomorrow**. Google's
    Calendar API then filtered out every event that started earlier
    today (the Fox soccer game at 11:30 AM Central would stay in the
    result only because it was tomorrow; anything on today's Central
    day before 7 PM was silently dropped). Regression guard for
    needle 285.
    """
    # Local midnight today as the lower bound so events from earlier
    # today are still returned. Upper bound: end of day ``days - 1``
    # from now in local time (so days=1 means "today only").
    now_local = datetime.now()
    today_local_midnight = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    time_min = today_local_midnight.astimezone().isoformat()
    time_max = (today_local_midnight + timedelta(days=days)).astimezone().isoformat()

    service = _build_calendar_service()
    result = (
        service.events()
        .list(
            calendarId="primary",
            timeMin=time_min,
            timeMax=time_max,
            maxResults=250 if details else 50,
            singleEvents=True,
            orderBy="startTime",
            fields=f"items(id,summary,start,end,location,htmlLink,hangoutLink,colorId{_DETAIL_FIELDS if details else ''})",
        )
        .execute()
    )
    return result.get("items", [])


async def get_upcoming_events(days: int = 7) -> list[dict]:
    """Return upcoming events for the next *days* days.

    Checks the on-disk cache first (15 min TTL).  On cache miss, calls the
    Calendar API in a thread so the async event loop is not blocked.
    """
    cached = _load_cache()
    if cached is not None:
        return [e for e in cached if not _is_wfh_event(e)]

    events = await run_network(lambda: _fetch_events_sync(days))
    events = [e for e in events if not _is_wfh_event(e)]
    _save_cache(events)
    return events

async def fetch_events_uncached(days: int = 7, details: bool = False) -> list[dict]:
    """Fetch events for the next *days* days, bypassing the on-disk cache.

    The shared cache is keyed by date only, not by window size. Day/Month
    range requests must skip it so a 7-day cache hit does not get served
    back as a 1-day or 30-day result. Cache writes are also skipped here
    so a Day fetch cannot poison the default 7-day cache.
    """
    events = await run_network(lambda: _fetch_events_sync(days, details) if details else _fetch_events_sync(days))
    return [e for e in events if not _is_wfh_event(e)]




async def get_today_events() -> list[dict]:
    """Return events starting today (local calendar day).

    Filters on the LOCAL calendar day the caller is currently living
    in. The old code compared raw ISO prefixes from the event start,
    which silently mismatches when the event string uses UTC (``Z``
    suffix) or when the caller's local tz differs from the event tz.
    Now both sides go through the same local-day conversion.
    Regression guard for needle 285.
    """
    all_events = await get_upcoming_events(days=1)
    today_local = datetime.now()
    today_key = today_local.strftime("%Y-%m-%d")
    result = []
    for ev in all_events:
        start = ev.get("start", {})
        if start.get("date"):
            # All-day event: the date is already a calendar day.
            if start["date"] == today_key:
                result.append(ev)
            continue
        start_val = start.get("dateTime") or ""
        if not start_val:
            continue
        try:
            parsed = datetime.fromisoformat(start_val.replace("Z", "+00:00"))
        except ValueError:
            if start_val.startswith(today_key):
                result.append(ev)
            continue
        local_start = parsed.astimezone()
        if local_start.strftime("%Y-%m-%d") == today_key:
            result.append(ev)
    return result


def _rank_slots_by_busy(slots: list[dict]) -> list[dict]:
    """Return slots sorted ascending by busy_count (fewest attendees busy first)."""
    return sorted(slots, key=lambda s: s.get("busy_count", 0))


async def search_contacts(query: str, max_results: int = 10) -> list[dict]:
    """Search the user's Google contacts via the People API.

    Returns a list of dicts with ``name`` and ``email`` keys.
    Requires the contacts.readonly OAuth scope.
    """
    def _search_sync() -> list[dict]:
        try:
            from googleapiclient.discovery import build
            from google.oauth2.credentials import Credentials
        except ImportError as exc:
            raise RuntimeError("Google API client is not available.") from exc

        tokens = get_credentials()
        client_config = {}
        try:
            from services.google_auth import _load_client_config
            client_config = _load_client_config()
        except Exception:
            pass

        creds = Credentials(
            token=tokens.get("token"),
            refresh_token=tokens.get("refresh_token"),
            token_uri=tokens.get("token_uri", "https://oauth2.googleapis.com/token"),
            client_id=client_config.get("client_id") or tokens.get("client_id"),
            client_secret=client_config.get("client_secret") or tokens.get("client_secret"),
            scopes=tokens.get("scopes"),
        )
        service = build("people", "v1", credentials=creds, cache_discovery=False)
        result = (
            service.people()
            .searchContacts(
                query=query,
                readMask="names,emailAddresses",
                pageSize=max_results,
            )
            .execute()
        )
        contacts = []
        for person in result.get("results", []):
            p = person.get("person", {})
            names = p.get("names", [])
            emails = p.get("emailAddresses", [])
            name = names[0].get("displayName", "") if names else ""
            for email_entry in emails:
                email = email_entry.get("value", "")
                if email:
                    contacts.append({"name": name, "email": email})
                    break
        return contacts

    return await run_network(_search_sync)


async def suggest_meeting_times(
    attendees: list[str],
    time_min: str,
    time_max: str,
    duration_minutes: int = 60,
    max_slots: int = 5,
) -> list[dict]:
    """Query Google Calendar freebusy and return suggested meeting slots.

    When all attendees are free, returns those slots first.
    When no slot is fully free, returns slots ranked by fewest-busy attendees.
    """
    def _freebusy_sync() -> dict:
        service = _build_calendar_service()
        calendars = [{"id": "primary"}] + [{"id": a} for a in attendees]
        body = {
            "timeMin": time_min if "T" in time_min else time_min + "T00:00:00Z",
            "timeMax": time_max if "T" in time_max else time_max + "T00:00:00Z",
            "items": calendars,
        }
        return service.freebusy().query(body=body).execute()

    fb = await run_network(_freebusy_sync)

    # Collect all busy intervals per calendar
    busy_by_cal: dict[str, list[tuple[float, float]]] = {}
    for cal_id, cal_info in fb.get("calendars", {}).items():
        intervals = []
        for b in cal_info.get("busy", []):
            try:
                from datetime import datetime as _dt
                s = _dt.fromisoformat(b["start"].replace("Z", "+00:00")).timestamp()
                e = _dt.fromisoformat(b["end"].replace("Z", "+00:00")).timestamp()
                intervals.append((s, e))
            except (KeyError, ValueError):
                pass
        busy_by_cal[cal_id] = intervals

    # Generate candidate slots of duration_minutes every 30 minutes
    from datetime import datetime as _dt, timedelta as _td
    import time as _time
    fmt = "%Y-%m-%dT%H:%M:%S"
    try:
        t_min = _dt.fromisoformat(time_min.replace("Z", "+00:00"))
        t_max = _dt.fromisoformat(time_max.replace("Z", "+00:00"))
    except ValueError:
        return []

    step = _td(minutes=30)
    dur = _td(minutes=duration_minutes)
    slots = []
    cur = t_min
    while cur + dur <= t_max:
        slot_start = cur.timestamp()
        slot_end = (cur + dur).timestamp()
        busy_count = 0
        for cal_id, intervals in busy_by_cal.items():
            for b_start, b_end in intervals:
                if b_start < slot_end and b_end > slot_start:
                    busy_count += 1
                    break
        slots.append({
            "start": cur.isoformat(),
            "end": (cur + dur).isoformat(),
            "busy_count": busy_count,
        })
        cur += step

    ranked = _rank_slots_by_busy(slots)
    return ranked[:max_slots]


async def create_event(
    *,
    summary: str,
    start: str,
    end: str | None = None,
    all_day: bool = False,
    description: str = "",
    location: str = "",
    attendees: list[str] | None = None,
) -> dict:
    """Create a new event on the user's primary Google Calendar.

    Parameters:
        summary: Event title (required).
        start: Start date or datetime. For timed events use ISO format
               like ``2026-04-28T09:00:00``. For all-day events use
               ``YYYY-MM-DD``.
        end: End date or datetime. Defaults to one hour after start for
             timed events or the next day for all-day events.
        all_day: When True, ``start`` and ``end`` are treated as dates.
        description: Optional event description.
        location: Optional location text.

    Returns the created event dict from the Calendar API.
    """
    import copy
    from datetime import datetime as _dt, timedelta as _td

    body: dict = {"summary": summary}

    if description:
        body["description"] = description
    if location:
        body["location"] = location
    if attendees:
        body["attendees"] = [{"email": e} for e in attendees if e]

    if all_day or (len(start) == 10 and "T" not in start):
        # All-day event: use date fields.
        body["start"] = {"date": start}
        if end:
            body["end"] = {"date": end}
        else:
            # Default end: the next day.
            try:
                d = _dt.strptime(start, "%Y-%m-%d")
                body["end"] = {"date": (d + _td(days=1)).strftime("%Y-%m-%d")}
            except ValueError:
                body["end"] = {"date": start}
    else:
        # Timed event: use dateTime fields.
        # Always include timeZone so Google never rejects with
        # "Missing time zone definition for start time."
        import time as _time
        local_tz = _time.tzname[0]
        # Prefer IANA zone from the TZ env var or fall back to a
        # fixed offset derived from the UTC offset right now.
        iana_tz = os.environ.get("TZ", "")
        if not iana_tz or "/" not in iana_tz:
            try:
                from datetime import timezone as _tz
                offset = _dt.now(_tz.utc).astimezone().strftime("%z")
                iana_tz = f"Etc/GMT{'+' if offset[0] == '-' else '-'}{int(offset[1:3])}" if offset else "America/Chicago"
            except Exception:
                iana_tz = "America/Chicago"
        body["start"] = {"dateTime": start, "timeZone": iana_tz}
        if end:
            body["end"] = {"dateTime": end, "timeZone": iana_tz}
        else:
            # Default end: one hour after start.
            try:
                parsed = _dt.fromisoformat(start)
                body["end"] = {"dateTime": (parsed + _td(hours=1)).isoformat(), "timeZone": iana_tz}
            except ValueError:
                body["end"] = {"dateTime": start, "timeZone": iana_tz}

    def _insert_sync():
        service = _build_calendar_service()
        return (
            service.events()
            .insert(calendarId="primary", body=body)
            .execute()
        )

    event = await run_network(_insert_sync)

    # Bust the cache so the new event shows up immediately.
    _clear_cache()

    return event


async def delete_event(event_id: str) -> None:
    """Delete a single event from the user's primary Google Calendar.

    Raises whatever the Google client raises (typically HttpError) so the
    caller can map 404 to "already gone" and 403 to a reauth prompt.
    """
    def _delete_sync():
        service = _build_calendar_service()
        service.events().delete(calendarId="primary", eventId=event_id).execute()

    await run_network(_delete_sync)
    _clear_cache()


async def needs_reauth() -> bool:
    """Return True if the Calendar scope is missing (403 insufficientPermissions).

    Makes a minimal API call and checks for the specific error.  Any other
    error is treated as False (not a scope problem) to avoid spurious reauth
    prompts.
    """
    if not is_authenticated():
        return False
    try:
        await run_network(lambda: _fetch_events_sync(days=1))
        return False
    except Exception as exc:
        msg = str(exc).lower()
        # Only flag as needs_reauth for OAuth scope errors, not API-not-enabled errors
        if "accessnotconfigured" in msg or "has not been used" in msg:
            return False
        return "insufficientpermissions" in msg or "insufficient authentication scopes" in msg
