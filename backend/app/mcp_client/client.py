"""Synchronous client for the travel tools, speaking MCP.

Why synchronous: the app's request handlers are plain `def` functions running in worker threads. The MCP SDK is
async, so one background event loop (an anyio "blocking portal") owns a single long-lived connection and every
call is handed to it from whatever thread asks. Many threads can call at once.

Safety properties:
 - Everything the provider returns is validated against app.mcp_servers.contracts (untrusted data).
 - Error mapping uses MCP error codes, not message text; internal details are logged, never shown to users.
 - If the server process dies, the next call transparently reconnects. READ-ONLY tools are retried once
   automatically; book_ticket is NEVER retried (it might already have gone through; the provider also dedupes
   on (session, option) so a deliberate resend by the workflow is safe).
 - book_ticket refuses anything but a real boolean for user_confirmed.
"""
import logging
import sys
import threading
from collections.abc import Sequence
from contextlib import AbstractContextManager
from datetime import date, time
from enum import Enum
from pathlib import Path
from typing import Any

import anyio
from anyio.from_thread import BlockingPortal, start_blocking_portal
from mcp import Client, MCPError, StdioServerParameters
from mcp.types import CONNECTION_CLOSED, REQUEST_TIMEOUT
from pydantic import BaseModel, ValidationError

from app.domain.travel import DepartureTimePreference, TransportMode, TravelClass, TravelRequest
from app.domain.validation import missing_fields
from app.errors import ToolExecutionError, ToolResponseError, ToolTimeoutError, ToolUnavailableError
from app.mcp_servers.contracts import BookingResponse, OptionResponse, PassengerDetail, SearchResponse, clean_text

logger = logging.getLogger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[2]  # the folder that contains the `app` package
_BOOKING_AMBIGUOUS = (
    "The booking request did not finish cleanly, so it may or may not have gone through. "
    "Check the booking status before trying again."
)


class _NotConnected(Exception):
    pass


class _Connection:
    """Lives on the portal's event loop. One task owns the connection for its whole life (anyio requires the
    task that opened the connection to be the one that closes it); other tasks just use `client`."""

    def __init__(self, target: Any, timeout: float):
        self._target, self._timeout = target, timeout
        self.client: Client | None = None
        self.error: BaseException | None = None
        self._ready = anyio.Event()
        self._stop = anyio.Event()

    async def run(self) -> None:
        try:
            async with Client(self._target, read_timeout_seconds=self._timeout) as client:
                self.client = client
                self._ready.set()
                await self._stop.wait()
        except Exception as exc:  # failed to start, or failed while closing an already-dead connection
            if self.client is None:
                self.error = exc
            else:
                logger.debug("error while closing tool connection: %r", exc)
        finally:
            self.client = None
            self._ready.set()

    async def wait_ready(self, timeout: float) -> None:
        with anyio.fail_after(timeout):
            await self._ready.wait()

    async def call(self, name: str, arguments: dict[str, Any], timeout: float):
        client = self.client
        if client is None:
            raise _NotConnected
        return await client.call_tool(name, arguments, read_timeout_seconds=timeout)

    async def stop(self) -> None:
        self._stop.set()


async def _new_connection(target: Any, timeout: float) -> _Connection:
    return _Connection(target, timeout)  # created inside the loop: anyio events need a running loop


class TravelToolClient(AbstractContextManager["TravelToolClient"]):
    """`target` is anything mcp.Client accepts: StdioServerParameters (production), an in-process MCPServer
    (tests), or a URL. The connection is opened lazily on first use."""

    def __init__(self, target: Any, *, timeout_seconds: float = 15.0, startup_timeout_seconds: float = 20.0):
        self._target = target
        self._timeout = timeout_seconds
        self._startup_timeout = startup_timeout_seconds
        self._lock = threading.RLock()
        self._closed = False
        self._portal_cm: Any = None
        self._portal: BlockingPortal | None = None
        self._conn: _Connection | None = None
        self._task: Any = None

    # ------------------------------------------------------------------ construction
    @classmethod
    def for_mock_provider(cls, db_path: str = ":memory:", *, timeout_seconds: float = 15.0, timezone: str = "Asia/Kolkata") -> "TravelToolClient":
        """Spawn the bundled mock provider as a subprocess speaking MCP over stdio."""
        db = db_path if db_path == ":memory:" else str(Path(db_path).expanduser().resolve())
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "app.mcp_servers.travel_server"],
            cwd=str(_BACKEND_DIR),
            env={"PYTHONPATH": str(_BACKEND_DIR), "MOCK_PROVIDER_DB": db, "MOCK_PROVIDER_TZ": timezone},
        )
        return cls(params, timeout_seconds=timeout_seconds)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._ensure_started()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._shutdown_locked()

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _ensure_started(self) -> tuple[BlockingPortal, _Connection]:
        with self._lock:
            if self._closed:
                raise ToolUnavailableError("The travel tool client has been closed.")
            if self._conn is None:
                self._start_locked()
            assert self._portal is not None and self._conn is not None
            return self._portal, self._conn

    def _start_locked(self) -> None:
        cm = start_blocking_portal()
        portal = cm.__enter__()
        conn = task = None
        try:
            conn = portal.call(_new_connection, self._target, self._timeout)
            task = portal.start_task_soon(conn.run)
            try:
                portal.call(conn.wait_ready, self._startup_timeout)
            except TimeoutError:
                raise ToolUnavailableError("The travel tool server took too long to start.") from None
            if conn.error is not None or conn.client is None:
                logger.error("travel tool server failed to start: %r", conn.error)
                raise ToolUnavailableError("The travel tool server could not be started.") from None
        except BaseException:
            self._shutdown(cm, portal, conn, task, grace_seconds=0.5)  # never became ready: don't wait around
            raise
        self._portal_cm, self._portal, self._conn, self._task = cm, portal, conn, task

    def _shutdown_locked(self) -> None:
        if self._portal_cm is not None:
            cm, portal, conn, task = self._portal_cm, self._portal, self._conn, self._task
            self._portal_cm = self._portal = self._conn = self._task = None
            self._shutdown(cm, portal, conn, task)

    @staticmethod
    def _shutdown(cm: Any, portal: BlockingPortal, conn: _Connection | None, task: Any, grace_seconds: float = 5.0) -> None:
        graceful = True
        try:
            if conn is not None:
                portal.call(conn.stop)
            if task is not None:
                task.result(timeout=grace_seconds)
        except Exception:
            graceful = False
        try:
            if graceful:
                cm.__exit__(None, None, None)
            else:  # an exception on exit makes the portal cancel whatever is still running
                cm.__exit__(RuntimeError, RuntimeError("forced shutdown"), None)
        except Exception as exc:
            logger.debug("portal shutdown: %r", exc)

    def _discard(self, conn: _Connection) -> None:
        """Forget a dead connection so the next call reconnects. No-op if it was already replaced."""
        with self._lock:
            if self._conn is conn:
                self._shutdown_locked()

    # ------------------------------------------------------------------ calling
    def _call(self, tool: str, arguments: dict[str, Any], *, retry_on_disconnect: bool, ambiguous_message: str | None = None) -> dict[str, Any]:
        attempts = 2 if retry_on_disconnect else 1
        for attempt in range(1, attempts + 1):
            portal, conn = self._ensure_started()
            try:
                result = portal.call(conn.call, tool, arguments, self._timeout)
            except (_NotConnected, anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream):
                pass  # treated as a lost connection below
            except MCPError as exc:
                if exc.code == REQUEST_TIMEOUT:
                    raise ToolTimeoutError(ambiguous_message or "The travel tool server took too long to respond.") from exc
                if exc.code != CONNECTION_CLOSED:
                    logger.warning("tool %s failed with MCP error %s", tool, exc.code)
                    raise ToolExecutionError("The travel tool server reported an error.") from exc
            else:
                return self._unwrap(tool, result)

            self._discard(conn)
            if attempt == attempts:
                raise ToolUnavailableError(ambiguous_message or "The connection to the travel tool server was lost. Please try again.")
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _unwrap(tool: str, result: Any) -> dict[str, Any]:
        if result.is_error:
            text = clean_text(" ".join(getattr(c, "text", "") for c in result.content), 200)
            logger.warning("tool %s returned an error result: %s", tool, text)
            raise ToolExecutionError("The travel tool server rejected the request.")
        if not isinstance(result.structured_content, dict):
            raise ToolResponseError("The travel tool server did not return structured data.")
        return result.structured_content

    @staticmethod
    def _parse(model: type[BaseModel], tool: str, data: dict[str, Any]):
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            logger.warning("tool %s returned data that breaks the contract: %s", tool, clean_text(str(exc), 300))
            raise ToolResponseError("The travel tool server returned data in an unexpected format.") from None

    # ------------------------------------------------------------------ the six tools
    def search_trains(
        self, *, origin: str, destination: str, travel_date: date, passenger_count: int,
        travel_class: TravelClass | None = None, departure_time_preference: DepartureTimePreference | None = None,
        budget: float | None = None,
    ) -> SearchResponse:
        return self._search("search_trains", origin=origin, destination=destination, travel_date=travel_date,
                            passenger_count=passenger_count, travel_class=travel_class,
                            departure_time_preference=departure_time_preference, budget=budget)

    def search_flights(
        self, *, origin: str, destination: str, travel_date: date, passenger_count: int,
        departure_time_preference: DepartureTimePreference | None = None, arrival_deadline: time | None = None,
        budget: float | None = None,
    ) -> SearchResponse:
        return self._search("search_flights", origin=origin, destination=destination, travel_date=travel_date,
                            passenger_count=passenger_count, departure_time_preference=departure_time_preference,
                            arrival_deadline=arrival_deadline, budget=budget)

    def search_buses(
        self, *, origin: str, destination: str, travel_date: date, passenger_count: int,
        departure_time_preference: DepartureTimePreference | None = None, budget: float | None = None,
    ) -> SearchResponse:
        return self._search("search_buses", origin=origin, destination=destination, travel_date=travel_date,
                            passenger_count=passenger_count, departure_time_preference=departure_time_preference, budget=budget)

    def _search(self, tool: str, **args: Any) -> SearchResponse:
        data = self._call(tool, _to_json_args(args), retry_on_disconnect=True)
        return self._parse(SearchResponse, tool, data)

    def get_trip_details(self, option_id: str) -> OptionResponse:
        data = self._call("get_trip_details", {"option_id": option_id}, retry_on_disconnect=True)
        return self._parse(OptionResponse, "get_trip_details", data)

    def book_ticket(self, *, session_id: str, option_id: str, passengers: Sequence[PassengerDetail], user_confirmed: bool) -> BookingResponse:
        if not isinstance(user_confirmed, bool):
            raise TypeError("user_confirmed must be a real bool")
        args = {
            "session_id": session_id,
            "option_id": option_id,
            "passenger_details": [p.model_dump(mode="json", exclude_none=True) for p in passengers],
            "user_confirmed": user_confirmed,
        }
        data = self._call("book_ticket", args, retry_on_disconnect=False, ambiguous_message=_BOOKING_AMBIGUOUS)
        return self._parse(BookingResponse, "book_ticket", data)

    def get_booking_status(self, booking_id: str) -> BookingResponse:
        data = self._call("get_booking_status", {"booking_id": booking_id}, retry_on_disconnect=True)
        return self._parse(BookingResponse, "get_booking_status", data)

    # ------------------------------------------------------------------ routing
    def search_for_request(self, req: TravelRequest) -> SearchResponse:
        """Deterministic routing: the transport mode picks the tool. Callers must only search a complete request."""
        missing = missing_fields(req)
        if missing:
            raise ValueError(f"cannot search an incomplete request (missing: {', '.join(missing)})")
        common: dict[str, Any] = dict(
            origin=req.origin, destination=req.destination, travel_date=req.travel_date,
            passenger_count=req.passenger_count, departure_time_preference=req.departure_time_preference, budget=req.budget,
        )
        if req.transport_mode is TransportMode.TRAIN:
            return self.search_trains(**common, travel_class=req.travel_class)
        if req.transport_mode is TransportMode.FLIGHT:
            response = self.search_flights(**common, arrival_deadline=req.arrival_deadline)
        else:
            response = self.search_buses(**common)
        # The flight and bus tools take no class argument (per the tool spec), so a class preference is applied here.
        if req.travel_class is not None and response.ok:
            response = response.model_copy(update={"options": [o for o in response.options if o.travel_class is req.travel_class]})
        return response


def _to_json_args(args: dict[str, Any]) -> dict[str, Any]:
    """Primitives only. Optional arguments that are None are omitted so the tool's own default applies."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        if value is None:
            continue
        if isinstance(value, Enum):
            value = value.value
        elif isinstance(value, date):
            value = value.isoformat()
        elif isinstance(value, time):
            value = value.strftime("%H:%M")
        out[key] = value
    return out
