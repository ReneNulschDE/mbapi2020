"""On-demand vehicle status refresh over the websocket.

The backend answers a refresh_vehicle_status request with a
refresh_vehicle_status_update whose state walks from ACKED to SUCCESS or
FAILURE, and pushes the fresh data as a normal vehicle_status_updates
message. The answer carries no VIN, so an account can only have one
refresh in flight. The app does the same: only SUCCESS, FAILURE or a
timeout end the request, a status update of the car does not. This module keeps that one request, the
cooldown after it, and the eligibility of a car.

Lives apart from client.py so the timing decisions can be tested without
a websocket and without waiting for real seconds to pass.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import time
from typing import Any

from homeassistant.exceptions import ServiceValidationError

from .const import REFRESH_VEHICLE_STATUS_COOLDOWN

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
        self._result: asyncio.Future[int] | None = None

    def pending_vin(self) -> str | None:
        """Return the VIN of the open request, None when there is none."""
        return self._vin

    def elapsed(self) -> float | None:
        """Return the seconds since the open request was sent, None when there is none."""
        if self._started is None:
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

    def start(self, vin: str) -> asyncio.Future[int]:
        """Record a request that is about to be sent and return the future of its final state."""
        now = self._clock()
        self._vin = vin
        self._started = now
        self._last_request = now
        self._result = asyncio.get_running_loop().create_future()
        return self._result

    def state_received(self, state: int) -> None:
        """Pass a final state on to the open request. ACKED only means that the backend has accepted it."""
        if state in (REFRESH_STATE_SUCCESS, REFRESH_STATE_FAILURE) and self._result and not self._result.done():
            self._result.set_result(state)

    def abort(self) -> None:
        """Forget a request that never reached the backend, so it holds no cooldown."""
        self.finish()
        self._last_request = None

    def finish(self) -> None:
        """Drop the open request. The cooldown goes on."""
        self._vin = None
        self._started = None
        self._result = None
