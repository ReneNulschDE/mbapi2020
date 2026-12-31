"""Define an object to interact with the Websocket API."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import contextlib  # NEW
from datetime import datetime, timezone
import logging
import time
from typing import Any
import uuid

from aiohttp import ClientSession, WSMsgType, WSServerHandshakeError, client_exceptions

from custom_components.mbapi2020.app_version import AppVersionManager
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DOMAIN,
    REGION_CHINA,
    RIS_OS_NAME,
    RIS_OS_VERSION,
    RIS_SDK_VERSION,
    SYSTEM_PROXY,
    VERIFY_SSL,
    WEBSOCKET_USER_AGENT,
)
from .errors import MBAuthError
from .event_log import CONNECTION, EventLog
from .helper import LogHelper as loghelper, UrlHelper as helper, Watchdog
from .oauth import Oauth
from .proto import vehicle_events_pb2
from .proto_diag import diagnose_proto_message

DEFAULT_WATCHDOG_TIMEOUT = 30
DEFAULT_WATCHDOG_TIMEOUT_CARCOMMAND = 180
INITIAL_WATCHDOG_TIMEOUT = 30
PING_WATCHDOG_TIMEOUT = 32
RECONNECT_WATCHDOG_TIMEOUT = 60
STATE_CONNECTED = "connected"
STATE_RECONNECTING = "reconnecting"
INITIATE_RELOGIN_AFTER_429 = True
MAX_RELOGIN_ATTEMPTS = 3
# After a longer block the car data can be outdated, so the component is reloaded
MAX_BLOCK_SECONDS_WITHOUT_RELOAD = 300

LOGGER = logging.getLogger(__name__)


class _PrefixAdapter(logging.LoggerAdapter):
    """Logger adapter that prefixes messages with config entry and instance ID."""

    def process(self, msg, kwargs):
        """Prepend entry_id and instance_id to log message."""
        return f"[{self.extra['entry_id']}][inst#{self.extra['instance_id']}] {msg}", kwargs


class Websocket:
    """Define the websocket."""

    _instance_counter: int = 0
    # Set by the client, for the diagnostics report
    event_log: EventLog | None = None

    def __init__(
        self,
        hass,
        oauth,
        region,
        session_id=str(uuid.uuid4()).upper(),
        vins_with_ignition_on: Callable[[], list[str]] = list,
        app_version: AppVersionManager | None = None,
    ) -> None:
        """Initialize."""
        Websocket._instance_counter += 1
        self._instance_id = Websocket._instance_counter

        self.oauth: Oauth = oauth
        self._hass: HomeAssistant = hass
        self.is_stopping: bool = False
        self._on_data_received: Callable[..., Awaitable] = None
        self._connection = None
        self._region = region
        self._app_version = app_version or AppVersionManager(region)
        self.connection_state = "unknown"
        self.is_connecting = False
        self.ha_stop_handler = None
        self._watchdog: Watchdog = Watchdog(
            self.initiatiate_connection_disconnect_with_reconnect,
            topic="Connection",
            timeout_seconds=INITIAL_WATCHDOG_TIMEOUT,
            log_events=True,
        )
        self._pingwatchdog: Watchdog = Watchdog(
            self.ping, topic="Ping", timeout_seconds=PING_WATCHDOG_TIMEOUT, log_events=False
        )
        self._reconnectwatchdog: Watchdog = Watchdog(
            self._reconnect_attempt, topic="Reconnect", timeout_seconds=RECONNECT_WATCHDOG_TIMEOUT, log_events=True
        )
        self.component_reload_watcher: Watchdog = Watchdog(
            self._blocked_account_reload_check, 30, "Blocked_account_reload", False
        )

        if getattr(self.oauth, "_config_entry", None):
            self._LOGGER = _PrefixAdapter(
                LOGGER, {"entry_id": self.oauth._config_entry.entry_id, "instance_id": self._instance_id}
            )
        else:
            self._LOGGER = _PrefixAdapter(LOGGER, {"entry_id": "unknown", "instance_id": self._instance_id})

        self._LOGGER.info(
            "Websocket instance created (total instances created: %d, obj_id: %s)",
            Websocket._instance_counter,
            id(self),
        )
        self._queue = asyncio.Queue()
        self._queue_shutdown_sentinel = object()  # Sentinel für graceful shutdown
        self.session_id = session_id
        self._vins_with_ignition_on: Callable[[], list[str]] = vins_with_ignition_on
        self.ws_connect_retry_counter_reseted: bool = False
        self.ws_connect_retry_counter: int = 0
        self.account_blocked: bool = False
        self.ws_blocked_connection_error_logged = False
        self._connection_start_time: float | None = None
        self._initial_timeout_used: bool = False

        self._queue_task: asyncio.Task = None
        self._websocket_task: asyncio.Task = None
        self._shutdown_task: asyncio.Task | None = None
        self._relogin_429_attempts: int = 0
        self._async_stop_call_count: int = 0
        self._connect_internal_active_count: int = 0
        self._blocked_since_time: float | None = None
        self._last_backup_reload_time: float | None = None
        self._block_started_time: float | None = None
        self._vehicle_data_received: bool = False
        self._vehicle_data_before_block: bool = False
        # Set by async_unload_entry to prevent dangling tasks (e.g. _graceful_shutdown_and_optionally_reconnect)
        # from re-arming watchdogs after the integration has been unloaded.
        self._unloaded: bool = False
        # End of the daily websocket pause (ws_pause.py); no handshake may happen before it.
        self.paused_until: datetime | None = None

    def _log_event(self, event: str, **details: Any) -> None:
        """Add an event for the diagnostics report."""
        if self.event_log is not None:
            self.event_log.add(CONNECTION, event, **details)

    @property
    def is_paused(self) -> bool:
        """Return True while the daily websocket pause is active."""
        return self.paused_until is not None

    async def _reconnect_attempt(self) -> None:
        """Attempt reconnection without cancelling the reconnect watchdog."""
        if self._is_orphaned():
            self._LOGGER.debug("Aborting reconnect attempt – instance is orphaned")
            return
        if self.is_paused:
            self._LOGGER.debug("Skipping reconnect attempt – websocket pause until %s", self.paused_until)
            return

        self._LOGGER.debug("Starting reconnect attempt")
        try:
            await self._async_connect_internal()
        except Exception as err:  # noqa: BLE001 - any connect failure must fall through to the backoff
            # below; narrowing risks escaping the retry loop entirely
            self._LOGGER.error("Reconnect attempt failed: %s (%s)", err, type(err).__name__)
        finally:
            # Re-trigger reconnect watchdog if not stopping and not connected
            if not self.is_stopping and self.connection_state != STATE_CONNECTED and not self._is_orphaned():
                self._LOGGER.debug("Re-triggering reconnect watchdog after failed attempt")
                await self._reconnectwatchdog.trigger()

    def _is_orphaned(self) -> bool:
        """Return True if this websocket instance no longer belongs to an active config entry.

        A reload replaces the websocket on the config entry's data slot. If this instance is
        not the one currently registered, it must not start new connections or re-arm watchdogs.
        """
        if self._unloaded:
            return True
        config_entry = getattr(self.oauth, "_config_entry", None)
        if config_entry is None:
            return True
        domain_data = self._hass.data.get(DOMAIN)
        if not domain_data:
            return True
        entry_data = domain_data.get(config_entry.entry_id)
        if entry_data is None:
            return True
        client = getattr(entry_data, "client", None)
        if client is None:
            return True
        return getattr(client, "websocket", None) is not self

    async def async_connect(self, on_data=None) -> None:
        """Connect to the socket."""
        # Cancel reconnect watchdog for manual connections
        self._reconnectwatchdog.cancel(graceful=True)
        await self._async_connect_internal(on_data)

    async def _force_immediate_reconnect_for_command(self) -> None:
        """Bypass the reconnect cooldown for user-initiated car commands.

        The reconnect watchdog normally waits RECONNECT_WATCHDOG_TIMEOUT seconds
        after a disconnect (protects against 429 blocking under background traffic).
        A user-initiated car command must not be silently dropped during that window,
        so cancel the pending watchdog and clear is_stopping; the call() path will
        then spawn an immediate async_connect().
        """
        self._LOGGER.debug("Forcing immediate reconnect for car command (bypassing reconnect cooldown)")
        self._reconnectwatchdog.cancel(graceful=True)
        self.is_stopping = False

    async def _async_connect_internal(self, on_data=None) -> None:
        """Connect internally without cancelling the reconnect watchdog."""
        if self.is_paused:
            self._LOGGER.debug("Skipping connect – websocket pause until %s", self.paused_until)
            return
        if self.is_connecting:
            return

        self._connect_internal_active_count += 1
        self._LOGGER.debug(
            "_async_connect_internal ENTER (active_count: %d, queue_task: %s, ws_task: %s)",
            self._connect_internal_active_count,
            self._queue_task.get_name() if self._queue_task and not self._queue_task.done() else "None/done",
            self._websocket_task.get_name()
            if self._websocket_task and not self._websocket_task.done()
            else "None/done",
        )

        async def _async_stop_handler(event):
            """Stop when Home Assistant is shutting down."""
            await self.async_stop()

        if on_data:
            self._on_data_received = on_data

        self.is_connecting = True
        self.is_stopping = False

        if not self.ha_stop_handler:
            # NICHT sofort aufrufen – Rückruf behalten, nicht deregistrieren
            self.ha_stop_handler = self._hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_handler)

        session = async_get_clientsession(self._hass, VERIFY_SSL)

        # Tasks erstellen und verwalten
        self._queue_task = asyncio.create_task(self._start_queue_handler(), name="mbapi2020.queue")
        self._websocket_task = asyncio.create_task(self._start_websocket_handler(session), name="mbapi2020.ws")

        # Warten, dass Tasks laufen - mit ordnungsgemäßer Exception-Behandlung
        try:
            await asyncio.gather(self._queue_task, self._websocket_task, return_exceptions=True)
        except Exception as e:  # noqa: BLE001 - gather(return_exceptions=True) already handles task
            # errors; this guards the gather call itself during shutdown
            self._LOGGER.debug("async_connect tasks finished with exception: %s", e)
        finally:
            self._connect_internal_active_count -= 1
            if self._connect_internal_active_count == 0:
                # The handler sets is_connecting before every handshake and clears it only
                # after a successful one. If it ends without a connection (e.g. cancelled
                # while waiting after a 429), the flag would block every later connect.
                self.is_connecting = False
            self._LOGGER.debug(
                "_async_connect_internal EXIT (remaining active: %d)", self._connect_internal_active_count
            )
            # Sicherstellen, dass Tasks ordnungsgemäß beendet werden
            await self._cleanup_tasks()

    async def async_stop(self, now: datetime = datetime.now()):
        """Close connection."""
        self._async_stop_call_count += 1
        self._LOGGER.debug(
            "async_stop called (call #%d, is_stopping_already: %s)", self._async_stop_call_count, self.is_stopping
        )
        self.is_stopping = True

        # Watchdogs anhalten (graceful: laufenden expire-Task nicht killen)
        self._pingwatchdog.cancel(graceful=True)
        self._reconnectwatchdog.cancel(graceful=True)
        self._watchdog.cancel(graceful=True)

        # Dann WebSocket-Verbindung ordentlich schließen (gegen Cancel geschützt)
        if self._connection is not None and not self._connection.closed:
            self._log_event("closed by the integration")
            try:
                self._LOGGER.debug("Closing WebSocket connection...")
                await asyncio.shield(
                    asyncio.wait_for(
                        self._connection.close(code=1000, message=b"Client shutdown"),
                        timeout=1.0,
                    )
                )
                self._LOGGER.debug("ws.close awaited (handshake done)")
            except asyncio.TimeoutError:
                self._LOGGER.warning("WebSocket close() timed out (no server CLOSE). Proceeding with shutdown.")
            except asyncio.CancelledError:
                # Beim Shutdown nicht re-raisen
                self._LOGGER.error("WebSocket close() was cancelled by outer task; ignoring during shutdown.")
            except Exception as e:  # noqa: BLE001 - shutdown must complete even if close() misbehaves
                self._LOGGER.debug("Error closing WebSocket connection: %s", e)

        # Zustände zurücksetzen
        self._watchdog.cancel(graceful=True)
        self.connection_state = "closed"
        self._connection_start_time = None
        self._initial_timeout_used = False

        # Queue-Handler zum Beenden signalisieren
        try:
            self._queue.put_nowait(self._queue_shutdown_sentinel)
        except asyncio.QueueFull:
            self._LOGGER.warning("Queue full during shutdown, forcing queue cleanup")
            await self._cleanup_queue("async_stop:queue_full")

        # Tasks ordnungsgemäß beenden (shield + kleine Timeouts)
        await self._await_tasks_then_cleanup()

    async def initiatiate_connection_disconnect_with_reconnect(self):
        """Initiate a connection disconnect."""

        if self.is_paused:
            # The pause already closed the connection; a watchdog armed by a late message
            # must neither keep re-arming itself (ignition on) nor schedule a reconnect.
            return

        if vins := self._vins_with_ignition_on():
            self._log_event("no message received, kept open: ignition is on")
            self._LOGGER.debug(
                "initiatiate_connection_disconnect_with_reconnect canceled - Reason: ignitions_state: %s",
                [loghelper.Mask_VIN(vin) for vin in vins],
            )
            await self._watchdog.trigger()
            return

        self._log_event("no message received", seconds=self._watchdog.timeout)
        # Verhindere Reentrancy: weitere Trigger sofort unterbinden, aber laufenden Task nicht killen
        self.is_stopping = True
        loop = asyncio.get_running_loop()
        self._watchdog.cancel(graceful=True)
        self._reconnectwatchdog.cancel(graceful=True)

        # Graceful shutdown in separatem Task ausführen, um Self-Cancel zu vermeiden
        # Reference is kept so the loop's weak reference cannot collect the task
        # while it is still running, which would drop the reconnect re-arm.
        self._shutdown_task = loop.create_task(
            self._graceful_shutdown_and_optionally_reconnect(), name="mbapi2020.shutdown"
        )

    async def _graceful_shutdown_and_optionally_reconnect(self):
        try:
            await self.async_stop()
        finally:
            if self._unloaded:
                self._LOGGER.debug("Skipping reconnect watchdog re-arm – instance unloaded")
            elif self.is_paused:
                self._LOGGER.debug("Skipping reconnect watchdog re-arm – websocket pause")
            else:
                # Wenn direkt ein Reconnect gewollt ist, hier starten:
                await self._reconnectwatchdog.trigger()

    async def ping(self):
        """Send a ping to the MB websocket servers."""
        if self.is_stopping:
            return

        try:
            await self._connection.ping()
            await self._pingwatchdog.trigger()
        except (client_exceptions.ClientError, ConnectionResetError):
            await self._pingwatchdog.trigger()

    async def call(self, message, car_command: bool = False):
        """Send a message to the MB websocket servers."""
        if self._unloaded:
            return

        if self.is_stopping and not car_command:
            return

        if car_command and self.is_paused:
            raise ServiceValidationError(
                f"The connection to the MB-server is paused until {self.paused_until.isoformat()} "
                "to avoid the daily MB block. Actions can't be executed during the pause."
            )

        if car_command and self.is_stopping:
            await self._force_immediate_reconnect_for_command()

        try:
            reconnect_task = None

            if not self._connection or self._connection.closed:
                reconnect_task = asyncio.create_task(self.async_connect())

            if car_command:
                self._set_watchdog_timeout(DEFAULT_WATCHDOG_TIMEOUT_CARCOMMAND)
                await self._watchdog.trigger()

            if reconnect_task:
                for _ in range(50):
                    if self._connection and not self._connection.closed:
                        break
                    await asyncio.sleep(0.1)

            if self._connection is None:
                # No connection since the start, so there is no closed one that would raise below
                raise HomeAssistantError("MB-Websocket connection is not active. Can't execute the call")

            await self._connection.send_bytes(message)

        except client_exceptions.ClientError as err:
            raise HomeAssistantError(
                f"MB-Websocket connection is not active. Can't execute the call. Check the homeassistant.log for more details Error: {err}"
            ) from err

    async def _start_queue_handler(self):
        """Start the queue handler - entry point for the task."""
        await self._queue_handler()

    async def _queue_handler(self):
        while not self.is_stopping:
            try:
                # Timeout für graceful shutdown
                data = await asyncio.wait_for(self._queue.get(), timeout=1.0)

                # Check for shutdown sentinel
                if data is self._queue_shutdown_sentinel:
                    self._LOGGER.debug("Queue handler received shutdown signal")
                    self._queue.task_done()
                    break

                try:
                    message = vehicle_events_pb2.PushMessage()
                    message.ParseFromString(data)
                except TypeError as err:
                    self._LOGGER.error("could not decode data (%s) from websocket: %s", data, err)
                    self._queue.task_done()
                    continue

                if message is None:
                    self._queue.task_done()
                    continue

                msg_type = message.WhichOneof("msg")
                self._LOGGER.debug("Got notification: %s", msg_type)
                if msg_type in ("vehicle_status_updates", "vepUpdates"):
                    self._vehicle_data_received = True

                if msg_type == "vehicle_status_updates":
                    diagnose_proto_message(message, data, message.DESCRIPTOR, label=msg_type)
                elif msg_type is None:
                    # WhichOneof() returns None when the server filled a oneof
                    # field our PushMessage does not define: the bytes parse,
                    # but nothing in them is addressable, so MessageToJson()
                    # yields "{}" and the message type cannot be named. Reading
                    # the field number straight off the wire is the only way to
                    # see what arrived.
                    diagnose_proto_message(message, data, message.DESCRIPTOR, label="unhandled push message")

                try:
                    ack_message = self._on_data_received(message)
                    if ack_message:
                        if isinstance(ack_message, str):
                            await self.call(bytes.fromhex(ack_message))
                        else:
                            await self.call(ack_message.SerializeToString())
                except Exception as err:  # noqa: BLE001 - a bad ack must not kill the queue handler
                    self._LOGGER.error("Error processing queue message: %s", err)

                self._queue.task_done()

            except asyncio.TimeoutError:
                # Timeout ist normal - weiter prüfen ob stopping
                continue
            except asyncio.CancelledError:
                self._LOGGER.debug("Queue handler cancelled")
                break
            except Exception as err:  # noqa: BLE001 - queue handler loop; a bad message is dropped, not fatal
                self._LOGGER.error("Unexpected error in queue handler: %s", err)
                break

        self._LOGGER.debug("Queue handler stopped")

    async def _start_websocket_handler(self, session: ClientSession):
        retry_in: int = 10

        self._LOGGER.debug(
            "_start_websocket_handler (is_stopping: %s, session.closed: %s)",
            self.is_stopping,
            session.closed,
        )

        while not self.is_stopping and not session.closed:
            try:
                await self.component_reload_watcher.trigger()
                await self._websocket_handler(session)
            except (client_exceptions.ClientConnectionError, TimeoutError) as cce:  # noqa: PERF203
                # A single failure is common and solved by the next attempt, only repeated ones are an error
                self._LOGGER.log(
                    logging.ERROR if self.ws_connect_retry_counter > 0 else logging.DEBUG,
                    "Could not connect: %s, retry in %s seconds...",
                    str(cce) or type(cce).__name__,  # a TimeoutError has no text
                    retry_in,
                )
                self._log_event("connect failed", error=type(cce).__name__, retry_in=retry_in)
                self.connection_state = STATE_RECONNECTING
                await asyncio.sleep(retry_in)
                retry_in = retry_in * 2 if retry_in < 120 else 120
                self.ws_connect_retry_counter += 1
            except ConnectionResetError as cce:
                self._LOGGER.info("Connection reseted: %s, retry in %s seconds...", cce, retry_in)
                self._log_event("connect failed", error=type(cce).__name__, retry_in=retry_in)
                self._LOGGER.debug(cce)
                self.connection_state = STATE_RECONNECTING
                await asyncio.sleep(retry_in)
                retry_in = retry_in * 2 if retry_in < 120 else 120
                self.ws_connect_retry_counter += 1
            except WSServerHandshakeError as error:
                if not self.ws_blocked_connection_error_logged:
                    self._LOGGER.info(
                        "MB-API access blocked. (First Message, expect a re-login) %s, retry in %s seconds...",
                        error,
                        retry_in,
                    )
                    self.ws_blocked_connection_error_logged = True
                else:
                    self._LOGGER.warning("WSS Connection blocked: %s, retry in %s seconds...", error, retry_in)

                if "429" in str(error.code):
                    self._note_block()
                    # Setze Zeitstempel für Backup-Reload
                    if self._blocked_since_time is None:
                        self._blocked_since_time = time.time()

                    if INITIATE_RELOGIN_AFTER_429 and self._relogin_429_attempts < MAX_RELOGIN_ATTEMPTS:
                        config_entry = getattr(self.oauth, "_config_entry", None)
                        if config_entry and "password" in config_entry.data:
                            password = config_entry.data["password"]
                            username = config_entry.data.get("username").strip()
                            if username and password and hasattr(self.oauth, "async_login_new"):
                                self._LOGGER.info("429 detected: Trying relogin with stored password")
                                try:
                                    await self.oauth.async_login_new(username, password)
                                    self._LOGGER.info("Relogin successful after 429")
                                    self._log_event("login after 429 successful")
                                    self._relogin_429_attempts = MAX_RELOGIN_ATTEMPTS
                                except Exception as relogin_err:  # noqa: BLE001 - relogin failure is counted and retried, never fatal
                                    self._relogin_429_attempts += 1
                                    self._log_event("login after 429 failed", error=type(relogin_err).__name__)
                                    self._LOGGER.error(
                                        "Relogin after 429 failed (attempt %d/%d): %s",
                                        self._relogin_429_attempts,
                                        MAX_RELOGIN_ATTEMPTS,
                                        relogin_err,
                                    )

                self.ws_connect_retry_counter += 1
                self.connection_state = STATE_RECONNECTING
                self._log_event("connect refused", status=error.status, retry_in=retry_in)
                await asyncio.sleep(retry_in)
                retry_in = 10 * self.ws_connect_retry_counter * self.ws_connect_retry_counter
            except Exception as error:  # noqa: BLE001 - the reconnect backoff catch-all; every error type
                # must reach the sleep and retry, not escape the loop
                self._LOGGER.error("Other error: %s (%s)", error, type(error).__name__)
                self._log_event("connect failed", error=type(error).__name__, retry_in=retry_in)
                self.connection_state = STATE_RECONNECTING
                await asyncio.sleep(retry_in)
                retry_in = retry_in * 2 if retry_in < 120 else 120
                self.ws_connect_retry_counter += 1

    async def _websocket_handler(self, session: ClientSession, **kwargs):
        websocket_url = helper.Websocket_url(self._region)

        kwargs.setdefault("proxy", SYSTEM_PROXY)
        kwargs.setdefault("headers", await self._websocket_connection_headers())

        self.is_connecting = True
        self._LOGGER.debug("Connecting to %s", websocket_url)
        self._connection = await session.ws_connect(websocket_url, **kwargs)
        self._LOGGER.debug("Connected to mercedes websocket at %s", websocket_url)
        self._log_event("connected")

        # Always reset to initial timeout for each new connection (including reconnects)
        self._connection_start_time = asyncio.get_running_loop().time()
        self._initial_timeout_used = True
        self._watchdog.timeout = INITIAL_WATCHDOG_TIMEOUT

        await self._watchdog.trigger()

        while not self._connection.closed:
            if self.is_stopping:
                break
            self.is_connecting = False

            self.connection_state = STATE_CONNECTED
            # Reset blocked timestamp wenn Verbindung erfolgreich ist
            if self._blocked_since_time is not None:
                self._blocked_since_time = None
            self._relogin_429_attempts = 0

            msg = await self._connection.receive()

            # Wichtig: alle Close-Varianten sauber behandeln
            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
                self._LOGGER.debug("websocket connection is closing (%s)", msg.type)
                if not self.is_stopping:
                    self._log_event("closed by the server", code=self._connection.close_code)
                break
            if msg.type == WSMsgType.ERROR:
                self._LOGGER.debug("websocket connection is closing - message type error.")
                self._log_event("connection lost", error=type(msg.data).__name__)
                break
            if msg.type == WSMsgType.BINARY:
                self._queue.put_nowait(msg.data)
                await self._pingwatchdog.trigger()
                await self._watchdog.trigger()

    async def _websocket_connection_headers(self):
        session = async_get_clientsession(self._hass, VERIFY_SSL)
        await self._app_version.async_refresh(session)
        token = await self.oauth.async_get_cached_token()
        if token is None:
            raise MBAuthError("No valid token available - reauth required")

        header = {
            "Authorization": token["access_token"],
            "APP-SESSION-ID": self.session_id,
            "OUTPUT-FORMAT": "PROTO",
            "X-SessionId": self.session_id,
            "X-TrackingId": str(uuid.uuid4()).upper(),
            "ris-os-name": RIS_OS_NAME,
            "ris-os-version": RIS_OS_VERSION,
            # "ris-websocket-type": "ios-native",
            "ris-sdk-version": RIS_SDK_VERSION,
            "X-Locale": "de-DE",
            "User-Agent": WEBSOCKET_USER_AGENT,
            # "Accept-Language": " de-DE,de;q=0.9",
        }

        return self._get_region_header(header)

    def _get_region_header(self, header) -> list:
        return self._app_version.apply_websocket_headers(header)

    def _note_block(self) -> None:
        """Remember that the server refused the connection with a 429."""
        if not self.account_blocked:
            self._block_started_time = time.time()
            self._vehicle_data_before_block = self._vehicle_data_received
        self.account_blocked = True
        # Can still be set from an earlier connection problem, only a message from now on ends the block
        self.ws_connect_retry_counter_reseted = False

    def _reload_needed_after_block(self) -> bool:
        """Return whether entities can be missing or outdated after the block."""
        if self._block_started_time is None or not self._vehicle_data_before_block:
            return True
        return time.time() - self._block_started_time > MAX_BLOCK_SECONDS_WITHOUT_RELOAD

    async def _blocked_account_reload_check(self):
        if self.is_paused:
            # A reload would connect at once; check again after the pause.
            await self.component_reload_watcher.trigger()
            return

        if self.account_blocked and self.ws_connect_retry_counter_reseted:
            self.account_blocked = False
            self.ws_connect_retry_counter_reseted = False
            self._blocked_since_time = None
            self._last_backup_reload_time = None

            if not self._reload_needed_after_block():
                # A reload would close the working connection and open another one with a new session ID
                self.ws_blocked_connection_error_logged = False
                self._LOGGER.info("Account got unblocked, the connection stays open")
                self._log_event("unblocked", reload=False)
                return

            self._log_event("unblocked", reload=True)
            self._LOGGER.info("Initiating component reload after account got unblocked...")
            self._hass.config_entries.async_schedule_reload(self.oauth._config_entry.entry_id)

        elif self.account_blocked and not self.ws_connect_retry_counter_reseted:
            current_time = time.time()

            # Prüfe ob Backup-Reload notwendig und erlaubt ist
            if self._blocked_since_time is not None and self._should_trigger_backup_reload(current_time):
                self._LOGGER.info(
                    "Initiating scheduled backup component reload during allowed time window "
                    "(ignition mode or no message received)"
                )

                self.account_blocked = False
                self._blocked_since_time = None
                self._last_backup_reload_time = current_time
                self._hass.config_entries.async_schedule_reload(self.oauth._config_entry.entry_id)
            else:
                await self.component_reload_watcher.trigger()

    def _should_trigger_backup_reload(self, current_time: float) -> bool:
        """Prüft ob Backup-Reload ausgeführt werden soll (alle 30 Min oder garantiert nach Mitternacht GMT)."""

        # Kein Backup-Reload für China - Reauth ist dort nicht verfügbar
        if self._region == REGION_CHINA:
            return False

        # Mindestens 5 Minuten blockiert sein
        if current_time - self._blocked_since_time < 300:
            return False

        # Aktuelle Zeit in GMT
        now_utc = datetime.fromtimestamp(current_time, tz=timezone.utc)

        # GARANTIERT nach Mitternacht GMT (00:00 - 00:30 Zeitfenster)
        if now_utc.hour == 0 and now_utc.minute <= 30:
            # Prüfe ob schon heute nach Mitternacht ein Reload gemacht wurde
            if self._last_backup_reload_time is not None:
                last_reload_utc = datetime.fromtimestamp(self._last_backup_reload_time, tz=timezone.utc)
                # Wenn der letzte Reload heute nach Mitternacht war, nicht nochmal
                if (
                    last_reload_utc.date() == now_utc.date()
                    and last_reload_utc.hour == 0
                    and last_reload_utc.minute <= 30
                ):
                    return False
            return True

        # Alle 30 Minuten, aber nur wenn mindestens 30 Min seit letztem Reload
        if self._last_backup_reload_time is not None:
            if current_time - self._last_backup_reload_time < 1800:  # 30 * 60 = 1800 Sekunden
                return False

        # 30-Minuten-Intervalle (:00, :30) mit 5-Minuten-Fenster
        if now_utc.minute <= 5 or (25 <= now_utc.minute <= 35):
            return True

        return False

    async def _await_tasks_then_cleanup(self):
        """Warte kurz auf natürliches Ende der Tasks und räume dann auf."""
        # Warten auf _websocket_task
        if self._websocket_task and not self._websocket_task.done():
            try:
                await asyncio.shield(asyncio.wait_for(self._websocket_task, timeout=2.0))
            except asyncio.TimeoutError:
                self._LOGGER.warning("websocket task didn't finish in time, cancelling")
                if self._websocket_task:
                    self._websocket_task.cancel()
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await self._websocket_task
            except asyncio.CancelledError:
                # Beim Shutdown ignorieren
                pass

        # Queue-Task analog
        if self._queue_task and not self._queue_task.done():
            try:
                await asyncio.shield(asyncio.wait_for(self._queue_task, timeout=2.0))
            except asyncio.TimeoutError:
                self._queue_task.cancel()
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await self._queue_task
            except asyncio.CancelledError:
                pass

        # Queue bereinigen
        await self._cleanup_queue("_await_tasks_then_cleanup")

        # Task-Referenzen zurücksetzen
        self._queue_task = None
        self._websocket_task = None

    async def _cleanup_tasks(self):
        """Cleanup running tasks properly (Fallback)."""
        tasks_to_cancel = []

        if self._queue_task and not self._queue_task.done():
            tasks_to_cancel.append(self._queue_task)
            self._LOGGER.debug("Cancelling _queue_task")

        if self._websocket_task and not self._websocket_task.done():
            tasks_to_cancel.append(self._websocket_task)
            self._LOGGER.debug("Cancelling _websocket_task")

        if tasks_to_cancel:
            for task in tasks_to_cancel:
                task.cancel()

            # Warten auf ordnungsgemäße Beendigung mit Timeout
            try:
                await asyncio.wait_for(asyncio.gather(*tasks_to_cancel, return_exceptions=True), timeout=5.0)
            except asyncio.TimeoutError:
                self._LOGGER.warning("Some websocket tasks did not terminate within 5 seconds")

        # Queue bereinigen
        await self._cleanup_queue("_cleanup_tasks")

        # Task-Referenzen zurücksetzen
        self._queue_task = None
        self._websocket_task = None

    async def _cleanup_queue(self, caller: str = "unknown"):
        """Cleanup remaining queue items."""
        cleanup_count = 0
        try:
            while not self._queue.empty():
                try:  # noqa: PERF203 - this is a non-blocking drain; the inner
                    # try/except per item is what breaks out on QueueEmpty.
                    # Hoisting it out would fetch a single item, not drain.
                    self._queue.get_nowait()
                    self._queue.task_done()
                    cleanup_count += 1
                except asyncio.QueueEmpty:  # noqa: PERF203 - non-blocking drain
                    break
        except Exception as err:  # noqa: BLE001 - queue cleanup at shutdown; logging is enough
            self._LOGGER.error("Error cleaning up queue: %s", err)

        if cleanup_count > 0:
            self._LOGGER.debug(
                "Cleaned up %d remaining queue items (caller: %s, qsize: %d)",
                cleanup_count,
                caller,
                self._queue.qsize(),
            )

    def _set_watchdog_timeout(self, timeout: int) -> None:
        """Set watchdog timeout with protection period logic."""
        if not self._initial_timeout_used or self._connection_start_time is None:
            # Not in initial timeout mode, allow any timeout change
            self._watchdog.timeout = timeout
            return

        # After protection period, allow timeout changes and switch to default behavior
        self._watchdog.timeout = timeout
        # Reset to normal behavior after protection period (regardless of timeout value)
        self._initial_timeout_used = False
        self._connection_start_time = None

    def _reset_watchdog_timeout(self) -> None:
        """Reset watchdog timeout to default and clear initial timeout state."""
        self._watchdog.timeout = DEFAULT_WATCHDOG_TIMEOUT
        self._initial_timeout_used = False
        self._connection_start_time = None
