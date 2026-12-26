"""On-demand vehicle status refresh over the websocket.

The backend answers a refresh_vehicle_status request with a
refresh_vehicle_status_update whose state walks from ACKED to SUCCESS or
FAILURE, and pushes the fresh data as a normal vehicle_status_updates
message afterwards. The answer carries no VIN, so an account can only
have one refresh in flight. This module keeps that one request, the
cooldown after it, and the eligibility of a car.

Lives apart from client.py so the timing decisions can be tested without
a websocket and without waiting for real seconds to pass.
"""

from __future__ import annotations

from collections.abc import Callable
import time
from typing import Any

from homeassistant.exceptions import ServiceValidationError

from .const import REFRESH_VEHICLE_STATUS_COOLDOWN, REFRESH_VEHICLE_STATUS_TIMEOUT

# Only a car with built-in connectivity in the master data answers a refresh
ELIGIBLE_CONNECTIVITY = "BUILTIN"

# RefreshVehicleStatusUpdateState, spelled numerically because the enum lives
# in the generated vehicle_events proto and adding a value there must not
# break the comparison here.
REFRESH_STATE_UNKNOWN = 0
REFRESH_STATE_ACKED = 1
REFRESH_STATE_SUCCESS = 2
REFRESH_STATE_FAILURE = 3

REFRESH_STATE_NAMES = {
    REFRESH_STATE_UNKNOWN: "UNKNOWN",
    REFRESH_STATE_ACKED: "ACKED",
    REFRESH_STATE_SUCCESS: "SUCCESS",
    REFRESH_STATE_FAILURE: "FAILURE",
}


def refresh_eligible(masterdata: Any) -> bool:
    """Return whether a car with this master data may be refreshed."""
    return isinstance(masterdata, dict) and masterdata.get("vehicleConnectivity") == ELIGIBLE_CONNECTIVITY


def refresh_state_name(state: int) -> str:
    """Return the readable name of a reported refresh state."""
    return REFRESH_STATE_NAMES.get(state, f"UNKNOWN({state})")


class VehicleStatusRefresh:
    """Hold the one on-demand status refresh an account may have in flight."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Store the clock the timeouts and the cooldown are measured with."""
        self._clock = clock
        self._vin: str | None = None
        self._started: float | None = None
        self._last_request: float | None = None

    def pending_vin(self) -> str | None:
        """Return the VIN of the open request, None when there is none or it timed out."""
        if self._vin is None or self._started is None:
            return None
        if self._clock() - self._started >= REFRESH_VEHICLE_STATUS_TIMEOUT:
            return None
        return self._vin

    def elapsed(self) -> float | None:
        """Return the seconds since the open request was sent, None when there is none."""
        if self.pending_vin() is None:
            return None
        return self._clock() - self._started

    def check(self) -> None:
        """Raise when a refresh may not be sent right now."""
        if self.pending_vin() is not None:
            raise ServiceValidationError(
                "A vehicle status refresh is already running. Wait for its answer before sending another one"
            )
        if self._last_request is not None:
            since_last = self._clock() - self._last_request
            if since_last < REFRESH_VEHICLE_STATUS_COOLDOWN:
                raise ServiceValidationError(
                    f"The vehicle status was refreshed {since_last:.0f} seconds ago. "
                    f"Another refresh is possible {REFRESH_VEHICLE_STATUS_COOLDOWN} seconds after the last one"
                )

    def start(self, vin: str) -> None:
        """Record a request that is about to be sent."""
        now = self._clock()
        self._vin = vin
        self._started = now
        self._last_request = now

    def abort(self) -> None:
        """Forget a request that never reached the backend, so it holds no cooldown."""
        self._vin = None
        self._started = None
        self._last_request = None

    def finish(self) -> tuple[str, float] | None:
        """Drop the open request and return its VIN with the seconds it took.

        Returns None when there was no request, or when it already timed out.
        """
        vin = self.pending_vin()
        if vin is None:
            self._vin = None
            self._started = None
            return None
        elapsed = self._clock() - self._started
        self._vin = None
        self._started = None
        return vin, elapsed

    def data_received(self, vin: str) -> float | None:
        """Drop the open request when data arrives for its car and return the seconds it took.

        A vehicle_status_updates message for another car leaves the request open:
        the backend sends those for many reasons and only the one for the
        requested car is the answer here.
        """
        if self.pending_vin() != vin:
            return None
        finished = self.finish()
        return None if finished is None else finished[1]
