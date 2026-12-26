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
from urllib.parse import parse_qs, urlsplit

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

MAX_EVENTS = 100
# Longest sequence of events that is recognized when it repeats
MAX_CYCLE = 4

CONNECTION = "connection"
REST = "rest"
TOKEN = "token"
COMMANDS = "commands"
CATEGORIES = (CONNECTION, REST, TOKEN, COMMANDS)

# Path segments with a digit that are no identifier: the API version and the token endpoint
_SAFE_SEGMENT = re.compile(r"v\d+|token\.oauth2")
_ERROR_CODE = re.compile(r"[\w.-]{1,40}")


def masked_path(url: str) -> str:
    """Return the path of a URL without the segments that can identify a car or an account.

    Of the query only the month is kept: the charging sessions are requested for two months.
    """
    parts = urlsplit(url)
    path = "/".join(
        segment if _SAFE_SEGMENT.fullmatch(segment) or not re.search(r"[\d@%]", segment) else "*"
        for segment in parts.path.split("/")
    )
    month = parse_qs(parts.query).get("month", [""])[0]
    return f"{path}?month={month}" if re.fullmatch(r"\d{1,2}", month) else path


def error_code(body: Any) -> str | None:
    """Return the error code of a decoded error response, nothing else of it."""
    if not isinstance(body, dict):
        return None
    code = body.get("error") or body.get("code")
    return str(code) if code and _ERROR_CODE.fullmatch(str(code)) else None


def _is_repetition(earlier: list[dict[str, Any]], repeated: list[dict[str, Any]]) -> bool:
    """Return if both sequences hold the same events, whenever and how often they happened.

    A sequence with an event of a car is kept, as the time of each change and command matters.
    """
    if len(earlier) != len(repeated) or (len(repeated) > 1 and any("car" in event for event in repeated)):
        return False
    return [_without_times(event) for event in earlier] == [_without_times(event) for event in repeated]


def _without_times(event: dict[str, Any]) -> dict[str, Any]:
    """Return what happened, without when and how often."""
    return {key: value for key, value in event.items() if key not in ("time", "count", "last_time")}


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
        """Add an event. A repetition of the last ones only counts them up.

        The websocket of a parked car is closed and opened again every 90
        seconds, so the repetition can be a cycle of several events.
        """
        now = dt_util.now().isoformat(timespec="seconds")
        entry = {"event": event, **{key: value for key, value in details.items() if value is not None}}
        events = self._events[category]
        recent = [*list(events)[1 - 2 * MAX_CYCLE :], {"time": now, **entry}]
        for length in range(1, MAX_CYCLE + 1):
            earlier, repeated = recent[-2 * length : -length], recent[-length:]
            if _is_repetition(earlier, repeated):
                for _ in range(length - 1):
                    events.pop()
                for first, again in zip(earlier, repeated, strict=True):
                    first["count"] = first.get("count", 1) + again.get("count", 1)
                    first["last_time"] = again.get("last_time", again["time"])
                return
        events.append(recent[-1])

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
