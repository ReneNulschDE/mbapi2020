"""Short history of what happened to an account, for the diagnostics report.

It answers the questions that otherwise need a debug log: when and why the
websocket was closed, which request failed with which status, whether the token
was refreshed, and what became of a command. Nothing in it may identify the
user: no response bodies, no positions, and VINs only masked.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Hashable
import re
from typing import Any
from urllib.parse import urlsplit

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

MAX_EVENTS = 100

CONNECTION = "connection"
REST = "rest"
TOKEN = "token"
COMMANDS = "commands"
CATEGORIES = (CONNECTION, REST, TOKEN, COMMANDS)

# Path segments with a digit that are no identifier: the API version and the token endpoint
_SAFE_SEGMENT = re.compile(r"v\d+|token\.oauth2")
_ERROR_CODE = re.compile(r"[\w.-]{1,40}")


def masked_path(url: str) -> str:
    """Return the path of a URL without the segments that can identify a car or an account."""
    return "/".join(
        segment if _SAFE_SEGMENT.fullmatch(segment) or not re.search(r"[\d@%]", segment) else "*"
        for segment in urlsplit(url).path.split("/")
    )


def error_code(body: Any) -> str | None:
    """Return the error code of a decoded error response, nothing else of it."""
    if not isinstance(body, dict):
        return None
    code = body.get("error") or body.get("code")
    return str(code) if code and _ERROR_CODE.fullmatch(str(code)) else None


class EventLog:
    """The last events of an account, a separate list per category.

    Separate, so a request that fails every few minutes does not push the
    connection events out.
    """

    def __init__(self) -> None:
        """Initialize."""
        self._events: dict[str, deque[dict[str, Any]]] = {name: deque(maxlen=MAX_EVENTS) for name in CATEGORIES}
        self._last_state: dict[Hashable, dict[str, Any]] = {}

    def add(self, category: str, event: str, **details: Any) -> None:
        """Add an event. A repetition of the last one only counts it up."""
        now = dt_util.now().isoformat(timespec="seconds")
        entry = {"event": event, **{key: value for key, value in details.items() if value is not None}}
        events = self._events[category]
        if events:
            last = events[-1]
            if {key: value for key, value in last.items() if key not in ("time", "count", "last_time")} == entry:
                last["count"] = last.get("count", 1) + 1
                last["last_time"] = now
                return
        events.append({"time": now, **entry})

    def add_change(self, category: str, event: str, key: Hashable, **details: Any) -> None:
        """Add an event if its details differ from the last ones of this key."""
        if self._last_state.get(key) != details:
            self._last_state[key] = details
            self.add(category, event, **details)

    def as_dict(self) -> dict[str, list[dict[str, Any]]]:
        """Return a copy of all events, the oldest first."""
        return {name: [dict(event) for event in events] for name, events in self._events.items()}


_DATA_EVENT_LOGS: HassKey[dict[str, EventLog]] = HassKey("mbapi2020_event_logs")


def async_get_event_log(hass: HomeAssistant, entry_id: str) -> EventLog:
    """Return the event log of a config entry; it outlives a reload of the entry."""
    return hass.data.setdefault(_DATA_EVENT_LOGS, {}).setdefault(entry_id, EventLog())
