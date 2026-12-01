"""Momence v2 host API - MCP server (stdio).

Run with:  uv run server.py
All logging goes to stderr; stdout is reserved for MCP JSON-RPC traffic.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import httpx
from dotenv import dotenv_values, load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from momence_auth import (
    ENV_PATH,
    MomenceAuthError,
    arequest_token,
    base_url,
    describe_error_response,
    parse_expiry,
    persist_tokens,
)

# --------------------------------------------------------------------------- #
# Logging (stderr only!)
# --------------------------------------------------------------------------- #
load_dotenv(ENV_PATH)
logging.basicConfig(
    stream=sys.stderr,
    level=os.environ.get("MOMENCE_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("momence-mcp")
logging.getLogger("httpx").setLevel(logging.WARNING)

REFRESH_SKEW = timedelta(seconds=60)


class MomenceError(Exception):
    """Error with a message that is safe and useful to show to the model/user."""


# --------------------------------------------------------------------------- #
# HTTP client with automatic token refresh
# --------------------------------------------------------------------------- #
class MomenceClient:
    def __init__(self) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url(),
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={"Accept": "application/json", "User-Agent": "momence-mcp/0.1"},
        )
        self._lock = asyncio.Lock()
        self.access_token: str | None = os.environ.get("MOMENCE_ACCESS_TOKEN") or None
        self.refresh_token: str | None = os.environ.get("MOMENCE_REFRESH_TOKEN") or None
        self.expires_at = parse_expiry(os.environ.get("MOMENCE_ACCESS_TOKEN_EXPIRES_AT"))

    # ---- token management ------------------------------------------------- #
    def _token_is_fresh(self) -> bool:
        if not self.access_token:
            return False
        if self.expires_at is None:
            return True  # unknown expiry: use it and rely on 401 handling
        return datetime.now(timezone.utc) + REFRESH_SKEW < self.expires_at

    def _reload_env(self) -> None:
        """Pick up tokens written by auth_setup.py while the server was running."""
        values = dotenv_values(ENV_PATH)
        file_refresh = values.get("MOMENCE_REFRESH_TOKEN")
        if file_refresh and file_refresh != self.refresh_token:
            log.info("Detected new refresh token in .env; using it.")
            self.refresh_token = file_refresh
            self.access_token = values.get("MOMENCE_ACCESS_TOKEN") or None
            self.expires_at = parse_expiry(values.get("MOMENCE_ACCESS_TOKEN_EXPIRES_AT"))
        for key in ("MOMENCE_CLIENT_ID", "MOMENCE_CLIENT_SECRET"):
            if values.get(key):
                os.environ[key] = values[key]  # type: ignore[assignment]

    async def _refresh(self, stale_token: str | None) -> None:
        async with self._lock:
            # Another coroutine may already have refreshed while we waited.
            if self.access_token and self.access_token != stale_token and self._token_is_fresh():
                return
            self._reload_env()
            if self.access_token and self.access_token != stale_token and self._token_is_fresh():
                return

            client_id = os.environ.get("MOMENCE_CLIENT_ID")
            client_secret = os.environ.get("MOMENCE_CLIENT_SECRET")
            if not (client_id and client_secret and self.refresh_token):
                env_hint = (
                    f" with MOMENCE_ENV_FILE set to {ENV_PATH}"
                    if os.environ.get("MOMENCE_ENV_FILE")
                    else ""
                )
                raise MomenceError(
                    "Momence is not authenticated: MOMENCE_CLIENT_ID, MOMENCE_CLIENT_SECRET "
                    f"and MOMENCE_REFRESH_TOKEN must be set in {ENV_PATH}. In a terminal, run "
                    f"`uv run auth_setup.py` in the momence-mcp folder{env_hint}, then retry."
                )
            log.info("Refreshing Momence access token")
            try:
                tokens = await arequest_token(
                    self._http,
                    client_id,
                    client_secret,
                    {"grant_type": "refresh_token", "refresh_token": self.refresh_token},
                )
            except MomenceAuthError as exc:
                raise MomenceError(
                    f"Momence token refresh failed ({exc}). The refresh token may have "
                    "expired or been revoked - run `uv run auth_setup.py` to log in again."
                ) from exc
            except httpx.HTTPError as exc:
                raise MomenceError(f"Could not reach Momence to refresh token: {exc}") from exc

            self.access_token = tokens["access_token"]
            self.expires_at = parse_expiry(tokens.get("access_token_expires_at"))
            if tokens.get("refresh_token"):
                self.refresh_token = tokens["refresh_token"]
            try:
                persist_tokens(tokens)
            except OSError as exc:  # don't fail the request just because .env is read-only
                log.warning("Could not persist refreshed tokens to .env: %s", exc)

    # ---- requests ---------------------------------------------------------- #
    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        if not self._token_is_fresh():
            await self._refresh(self.access_token)

        params = {k: v for k, v in (params or {}).items() if v is not None}
        for attempt in (1, 2):
            token = self.access_token
            try:
                resp = await self._http.request(
                    method,
                    path,
                    params=params or None,
                    json=json,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.TimeoutException as exc:
                raise MomenceError(f"Momence request timed out: {method} {path}") from exc
            except httpx.HTTPError as exc:
                raise MomenceError(f"Network error calling Momence {method} {path}: {exc}") from exc

            if resp.status_code == 401 and attempt == 1:
                log.info("401 from Momence; refreshing token and retrying once")
                await self._refresh(token)
                continue
            break

        if resp.status_code >= 400:
            hint = ""
            if resp.status_code == 401:
                hint = " Authentication failed after refresh - run `uv run auth_setup.py`."
            elif resp.status_code == 403:
                hint = " The staff user may lack permission for this action."
            elif resp.status_code == 404:
                hint = " Check that the ID is correct."
            elif resp.status_code == 429:
                hint = " Rate limited by Momence - wait a moment and retry."
            raise MomenceError(f"Momence {method} {path} failed - {describe_error_response(resp)}.{hint}")

        if not resp.content:
            return {"ok": True, "status": resp.status_code}
        try:
            return resp.json()
        except ValueError:
            return {"ok": True, "status": resp.status_code, "body": resp.text[:2000]}

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, body: Any = None) -> Any:
        return await self.request("POST", path, json=body)

    async def delete(self, path: str, body: Any = None) -> Any:
        return await self.request("DELETE", path, json=body)

    async def put(self, path: str, body: Any = None) -> Any:
        return await self.request("PUT", path, json=body)


_client: MomenceClient | None = None


def client() -> MomenceClient:
    global _client
    if _client is None:
        _client = MomenceClient()
    return _client


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
SessionType = Literal[
    "private", "special-event", "special-event-new", "retreat", "fitness",
    "course", "course-class", "semester", "recital",
]


def _b(value: bool | None) -> str | None:
    """Booleans as Momence query strings; None means 'omit'."""
    return None if value is None else str(value).lower()


def _ps(page_size: int, maximum: int) -> int:
    return min(max(page_size, 1), maximum)


def _iso(value: str | None, *, end_of_day: bool = False) -> str | None:
    """Accept 'YYYY-MM-DD' or ISO-8601 datetimes; return ISO-8601 UTC."""
    if not value:
        return None
    v = value.strip()
    try:
        if len(v) == 10:
            d = datetime.fromisoformat(v).replace(tzinfo=timezone.utc)
            if end_of_day:
                d = d + timedelta(days=1) - timedelta(milliseconds=1)
            return d.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolError(f"Invalid date '{value}'. Use YYYY-MM-DD or ISO-8601 (e.g. 2026-12-01T09:00:00Z).") from exc
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def _call(coro: Any) -> Any:
    """Convert MomenceError into a clean MCP tool error."""
    try:
        return await coro
    except MomenceError as exc:
        raise ToolError(str(exc)) from None


async def _all_session_bookings(session_id: int, include_cancelled: bool, max_pages: int = 20) -> list[dict]:
    bookings: list[dict] = []
    page = 0
    while page < max_pages:
        data = await client().get(
            f"/host/sessions/{session_id}/bookings",
            page=page,
            pageSize=100,
            includeCancelled=str(include_cancelled).lower(),
        )
        payload = data.get("payload", []) if isinstance(data, dict) else []
        bookings.extend(payload)
        total = (data.get("pagination") or {}).get("totalCount", len(bookings))
        if not payload or len(bookings) >= total:
            break
        page += 1
    return bookings


async def _resolve_booking_id(
    booking_id: int | None, session_id: int | None, member_id: int | None
) -> int:
    if booking_id:
        return booking_id
    if not (session_id and member_id):
        raise ToolError("Provide booking_id, or both session_id and member_id to look the booking up.")
    bookings = await _call(_all_session_bookings(session_id, include_cancelled=False))
    matches = [b for b in bookings if (b.get("member") or {}).get("id") == member_id]
    if not matches:
        raise ToolError(f"No active booking found for member {member_id} in session {session_id}.")
    if len(matches) > 1:
        ids = ", ".join(str(b["id"]) for b in matches)
        raise ToolError(f"Member {member_id} has multiple bookings in session {session_id} ({ids}); pass booking_id.")
    return int(matches[0]["id"])


# --------------------------------------------------------------------------- #
# MCP server & tools
# --------------------------------------------------------------------------- #
mcp = MCPServer(
    "momence",
    instructions=(
        "Tools for managing a Momence studio as a host/staff user. Read: classes (sessions), "
        "rosters, members and their history/notes/appointments/memberships, the membership "
        "catalog, tags, appointments, sales, payment transactions, leads, semesters and "
        "reports. Write: book/waitlist/cancel/check in, create/update members, tags, "
        "membership credits and freezes. IDs are integers. Every write changes real studio "
        "data - confirm with the user before acting when intent is ambiguous. List tools "
        "are paginated (page starts at 0); check pagination.totalCount."
    ),
)


@mcp.tool()
async def list_sessions(
    start_after: str | None = None,
    start_before: str | None = None,
    page: int = 0,
    page_size: int = 50,
    include_cancelled: bool = False,
    teacher_id: int | None = None,
    location_id: int | None = None,
    include_child_locations: bool | None = None,
    session_types: list[SessionType] | None = None,
    end_after: str | None = None,
    end_before: str | None = None,
    sort_by: Literal["startsAt", "endsAt", "name"] = "startsAt",
    sort_order: Literal["ASC", "DESC"] = "ASC",
) -> dict:
    """List classes/sessions (GET /host/sessions).

    Args:
        start_after: Only sessions starting after this date/time (YYYY-MM-DD or ISO-8601).
            Defaults to now, so the result is upcoming sessions. Pass "all" for no lower bound.
        start_before: Only sessions starting before this date/time. A bare date includes that whole day.
        page: Zero-based page number.
        page_size: Results per page (1-200).
        include_cancelled: Include cancelled sessions.
        teacher_id: Filter by teacher ID.
        location_id: Filter by location ID.
        include_child_locations: With location_id, also include its child locations.
        session_types: Filter by session type(s), e.g. ["fitness", "special-event"].
        end_after: Only sessions ending after this date/time.
        end_before: Only sessions ending before this date/time.
        sort_by: startsAt, endsAt or name.
        sort_order: ASC or DESC.
    """
    if start_after is None:
        start_after = datetime.now(timezone.utc).isoformat()
    elif start_after.strip().lower() == "all":
        start_after = None
    return await _call(
        client().get(
            "/host/sessions",
            page=max(page, 0),
            pageSize=min(max(page_size, 1), 200),
            sortBy=sort_by,
            sortOrder=sort_order,
            startAfter=_iso(start_after),
            startBefore=_iso(start_before, end_of_day=True),
            endAfter=_iso(end_after),
            endBefore=_iso(end_before, end_of_day=True),
            includeCancelled=_b(include_cancelled),
            includeChildLocations=_b(include_child_locations),
            types=session_types or None,
            teacherId=teacher_id,
            locationId=location_id,
        )
    )


@mcp.tool()
async def get_session_details(session_id: int, include_cancelled_bookings: bool = False) -> dict:
    """Get full details for one session plus its current roster (all bookings).

    Each roster entry includes the booking `id` (needed for cancel/check-in), the member
    (id, name, email, phone), `checkedIn`, and `cancelledAt`.

    Args:
        session_id: Momence session ID.
        include_cancelled_bookings: Also include cancelled bookings in the roster.
    """
    session = await _call(client().get(f"/host/sessions/{session_id}"))
    bookings = await _call(_all_session_bookings(session_id, include_cancelled_bookings))
    return {
        "session": session,
        "roster": bookings,
        "rosterCount": len(bookings),
        "checkedInCount": sum(1 for b in bookings if b.get("checkedIn")),
    }


@mcp.tool()
async def search_members(
    query: str | None = None,
    page: int = 0,
    page_size: int = 25,
    only_with_active_membership: bool = False,
    static_segment_id: int | None = None,
    sort_by: Literal["lastSeenAt", "firstSeenAt", "firstName", "lastName", "email"] | None = None,
    sort_order: Literal["ASC", "DESC"] | None = None,
    filter: dict[str, Any] | None = None,
) -> dict:
    """Search or list studio members/customers (POST /host/members/list).

    Each result includes profile, first/last seen, visit counts, custom fields and tags.
    Leave `query` empty to list everyone (combine with sort/filter).

    Args:
        query: Free-text search (name, email, phone...).
        page: Zero-based page number.
        page_size: Results per page (1-100).
        only_with_active_membership: Restrict to members with an active membership.
        static_segment_id: Restrict to a saved static segment.
        sort_by: lastSeenAt, firstSeenAt, firstName, lastName or email.
        sort_order: ASC or DESC.
        filter: Advanced Momence segment filter (HostCustomersListFilterDto). Requires
            "type": "and"|"or" plus any criteria, e.g.
            {"type": "and", "joinedSince": "2026-01-01",
             "visits": {"count": {"type": "moreThan", "value": 10}},
             "memberships": [{"membershipState": "expired"}],
             "customerTags": {"type": "or", "tags": [12], "customerHaveTag": "have"},
             "futureBookings": {"count": {"type": "exactly", "value": 0}}}
            Other criteria: lastContacted, address, customerAge, customFields,
            homeLocations, parentsChildren, customerRankings.
    """
    body: dict[str, Any] = {
        "page": max(page, 0),
        "pageSize": min(max(page_size, 1), 100),
    }
    if query:
        body["query"] = query
    if only_with_active_membership:
        body["filterPreset"] = "with-active-membership"
    if static_segment_id is not None:
        body["staticSegmentId"] = static_segment_id
    if sort_by:
        body["sortBy"] = sort_by
    if sort_order:
        body["sortOrder"] = sort_order
    if filter:
        if "type" not in filter:
            raise ToolError('filter must include "type": "and" or "or".')
        body["filter"] = filter
    return await _call(client().post("/host/members/list", body))


@mcp.tool()
async def get_member_details(member_id: int, include_frozen: bool = True) -> dict:
    """Get a member's profile plus their active memberships, packages and credits.

    The `activeMemberships` entries include `id` (the boughtMembershipId used for booking),
    `type` (subscription, package-events, package-money, ...), credits left/total, and
    validity dates.

    Args:
        member_id: Momence member ID.
        include_frozen: Include frozen memberships.
    """
    member = await _call(client().get(f"/host/members/{member_id}"))
    memberships: list[dict] = []
    page = 0
    while page < 10:
        data = await _call(
            client().get(
                f"/host/members/{member_id}/bought-memberships/active",
                page=page,
                pageSize=200,
                includeFrozen=str(include_frozen).lower(),
            )
        )
        payload = data.get("payload", []) if isinstance(data, dict) else []
        memberships.extend(payload)
        total = (data.get("pagination") or {}).get("totalCount", len(memberships))
        if not payload or len(memberships) >= total:
            break
        page += 1
    return {"member": member, "activeMemberships": memberships}


@mcp.tool()
async def book_member_into_session(
    session_id: int,
    member_id: int,
    payment: Literal["auto", "membership", "free"] = "auto",
    bought_membership_id: int | None = None,
    create_recurring_booking: bool = False,
) -> dict:
    """Book a member into a session.

    Payment modes:
      - "auto" (default): pay with `bought_membership_id` if given, otherwise the first
        compatible active membership/package the member holds. Fails (listing the
        options) if none is compatible - it never silently books for free.
      - "membership": same as auto but `bought_membership_id` is required.
      - "free": complimentary booking via POST /host/sessions/{id}/bookings/free
        (no credits used). Supports create_recurring_booking.

    Membership bookings use the Momence checkout flow:
    compatible-memberships -> prices -> checkout.

    Args:
        session_id: Session to book into.
        member_id: Member to book.
        payment: "auto", "membership", or "free".
        bought_membership_id: The member's bought membership (from get_member_details) to charge.
        create_recurring_booking: Free bookings only - book all future occurrences too.
    """
    c = client()
    if payment == "free":
        body: dict[str, Any] = {"memberId": member_id}
        if create_recurring_booking:
            body["createRecurringBooking"] = True
        result = await _call(c.post(f"/host/sessions/{session_id}/bookings/free", body))
        return {"status": "booked", "payment": "free", **(result or {})}

    if create_recurring_booking:
        raise ToolError("create_recurring_booking is only supported with payment='free'.")
    if payment == "membership" and not bought_membership_id:
        raise ToolError("payment='membership' requires bought_membership_id (see get_member_details).")

    item = {"id": "1", "type": "session", "sessionId": session_id}
    compat = await _call(
        c.post("/host/checkout/compatible-memberships", {"memberId": member_id, "items": [item]})
    )
    options = compat.get("items", []) if isinstance(compat, dict) else []
    usable = [o for o in options if not o.get("incompatibility")]

    def describe(o: dict) -> dict:
        bm = o.get("boughtMembership") or {}
        return {
            "boughtMembershipId": bm.get("id"),
            "name": (bm.get("membership") or {}).get("name"),
            "type": bm.get("type"),
            "eventCreditsLeft": bm.get("eventCreditsLeft"),
            "incompatibility": o.get("incompatibility"),
        }

    if bought_membership_id:
        chosen = next(
            (o for o in options if (o.get("boughtMembership") or {}).get("id") == bought_membership_id),
            None,
        )
        if chosen is None:
            raise ToolError(
                f"Bought membership {bought_membership_id} is not available for this member/session. "
                f"Options: {[describe(o) for o in options]}"
            )
        if chosen.get("incompatibility"):
            raise ToolError(
                f"Bought membership {bought_membership_id} cannot be used: {chosen['incompatibility']}. "
                f"Options: {[describe(o) for o in options]}"
            )
    else:
        if not usable:
            raise ToolError(
                "Member has no compatible membership/package for this session. "
                f"Checked: {[describe(o) for o in options] or 'none'}. "
                "Sell them a membership in Momence, or retry with payment='free' for a complimentary booking."
            )
        chosen = usable[0]

    bm_id = chosen["boughtMembership"]["id"]
    payment_methods = [{"id": "1", "type": "membership", "boughtMembershipId": bm_id}]
    prices = await _call(
        c.post(
            "/host/checkout/prices",
            {"memberId": member_id, "items": [item], "paymentMethods": payment_methods},
        )
    )
    priced = next((p for p in prices.get("itemsWithPrices", []) if str(p.get("id")) == "1"), None)
    if priced is None:
        raise ToolError(f"Momence did not return a price for this session: {prices}")
    attempted = priced.get("priceInCurrencyWithTax")

    result = await _call(
        c.post(
            "/host/checkout",
            {
                "memberId": member_id,
                "items": [{**item, "attemptedPriceInCurrency": attempted}],
                "paymentMethods": payment_methods,
            },
        )
    )
    booking_ids = [
        p.get("sessionBookingId")
        for p in (result.get("purchasedItems", []) if isinstance(result, dict) else [])
        if p.get("type") == "session"
    ]
    return {
        "status": "booked",
        "payment": "membership",
        "usedMembership": describe(chosen),
        "price": attempted,
        "sessionBookingId": booking_ids[0] if booking_ids else None,
        "raw": result,
    }


@mcp.tool()
async def cancel_session_booking(
    booking_id: int | None = None,
    session_id: int | None = None,
    member_id: int | None = None,
    refund: bool = True,
    is_late_cancellation: bool = False,
    disable_notifications: bool = False,
) -> dict:
    """Cancel a member's session booking (DELETE /host/session-bookings/{bookingId}).

    Identify the booking either by `booking_id` or by `session_id` + `member_id`.

    Args:
        booking_id: Session booking ID (from get_session_details roster).
        session_id: Session ID (used with member_id to find the booking).
        member_id: Member ID (used with session_id to find the booking).
        refund: Refund the credit/payment to the member.
        is_late_cancellation: Mark as a late cancellation (may apply late-cancel fees/rules).
        disable_notifications: Do not send the member a cancellation email.
    """
    bid = await _resolve_booking_id(booking_id, session_id, member_id)
    await _call(
        client().delete(
            f"/host/session-bookings/{bid}",
            {
                "refund": refund,
                "isLateCancellation": is_late_cancellation,
                "disableNotifications": disable_notifications,
            },
        )
    )
    return {"status": "cancelled", "bookingId": bid, "refund": refund, "isLateCancellation": is_late_cancellation}


@mcp.tool()
async def check_in_member(
    booking_id: int | None = None,
    session_id: int | None = None,
    member_id: int | None = None,
    checked_in: bool = True,
) -> dict:
    """Mark a booked member as checked in (or undo a check-in) for a session.

    Identify the booking either by `booking_id` or by `session_id` + `member_id`.

    Args:
        booking_id: Session booking ID (from get_session_details roster).
        session_id: Session ID (used with member_id to find the booking).
        member_id: Member ID (used with session_id to find the booking).
        checked_in: True to check in; False to mark as not checked in.
    """
    bid = await _resolve_booking_id(booking_id, session_id, member_id)
    path = f"/host/session-bookings/{bid}/check-in"
    if checked_in:
        await _call(client().post(path))
    else:
        await _call(client().delete(path))
    return {"status": "checked-in" if checked_in else "not-checked-in", "bookingId": bid}


# --------------------------------------------------------------------------- #
# Account
# --------------------------------------------------------------------------- #
@mcp.tool()
async def get_my_profile() -> dict:
    """Show which Momence staff user this server is logged in as (GET /auth/profile).

    Returns userId, memberId, email, firstName, lastName. Useful to confirm which
    studio/account a server registration is connected to.
    """
    return await _call(client().get("/auth/profile"))


# --------------------------------------------------------------------------- #
# Members: history, notes, appointments, create/update, tags
# --------------------------------------------------------------------------- #
@mcp.tool()
async def get_member_session_history(
    member_id: int,
    start_after: str | None = None,
    start_before: str | None = None,
    include_cancelled: bool = False,
    page: int = 0,
    page_size: int = 50,
    sort_order: Literal["ASC", "DESC"] = "DESC",
) -> dict:
    """A member's class/session bookings, past and future (GET /host/members/{id}/sessions).

    Each entry has the booking id, checkedIn, cancelledAt, createdAt and the session
    (name, type, start/end, teacher, location). Newest first by default.

    Args:
        member_id: Momence member ID.
        start_after: Only sessions starting after this date/time (YYYY-MM-DD or ISO-8601).
        start_before: Only sessions starting before this date/time.
        include_cancelled: Include cancelled bookings.
        page: Zero-based page number.
        page_size: Results per page (1-100).
        sort_order: DESC (newest first) or ASC.
    """
    return await _call(
        client().get(
            f"/host/members/{member_id}/sessions",
            page=max(page, 0),
            pageSize=_ps(page_size, 100),
            sortBy="startsAt",
            sortOrder=sort_order,
            startAfter=_iso(start_after),
            startBefore=_iso(start_before, end_of_day=True),
            includeCancelled=_b(include_cancelled),
        )
    )


@mcp.tool()
async def get_member_appointments(
    member_id: int,
    start_after: str | None = None,
    start_before: str | None = None,
    include_cancelled: bool = False,
    page: int = 0,
    page_size: int = 50,
    sort_order: Literal["ASC", "DESC"] = "DESC",
) -> dict:
    """A member's appointment reservations (GET /host/members/{id}/appointments).

    Each entry has service, board, teacher(s), times, price/deposit/paid status,
    location and the member's attendance status (booked/checkedIn/cancelled).

    Args:
        member_id: Momence member ID.
        start_after: Only appointments starting after this date/time.
        start_before: Only appointments starting before this date/time.
        include_cancelled: Include cancelled appointments.
        page: Zero-based page number.
        page_size: Results per page (1-200).
        sort_order: DESC (newest first) or ASC.
    """
    return await _call(
        client().get(
            f"/host/members/{member_id}/appointments",
            page=max(page, 0),
            pageSize=_ps(page_size, 200),
            sortBy="startsAt",
            sortOrder=sort_order,
            startAfter=_iso(start_after),
            startBefore=_iso(start_before, end_of_day=True),
            includeCancelled=_b(include_cancelled),
        )
    )


@mcp.tool()
async def get_member_notes(
    member_id: int,
    page: int = 0,
    page_size: int = 50,
    sort_by: Literal["createdAt", "modifiedAt"] = "createdAt",
    sort_order: Literal["ASC", "DESC"] = "DESC",
) -> dict:
    """Staff notes on a member (GET /host/members/{id}/notes).

    Notes may contain HTML and can be linked to a booking, appointment, order,
    membership or payment (see the *Id fields). type is "regular" or "soap".

    Args:
        member_id: Momence member ID.
        page: Zero-based page number.
        page_size: Results per page (1-100).
        sort_by: createdAt or modifiedAt.
        sort_order: DESC (newest first) or ASC.
    """
    return await _call(
        client().get(
            f"/host/members/{member_id}/notes",
            page=max(page, 0),
            pageSize=_ps(page_size, 100),
            sortBy=sort_by,
            sortOrder=sort_order,
        )
    )


@mcp.tool()
async def create_member(
    email: str,
    first_name: str,
    last_name: str,
    phone_number: str | None = None,
    home_location_id: int | None = None,
) -> dict:
    """Add a new member/customer to the studio (POST /host/members). Returns memberId.

    Search first (search_members) to avoid creating duplicates.

    Args:
        email: Email address (required).
        first_name: First name.
        last_name: Last name.
        phone_number: Optional phone number.
        home_location_id: Optional home location ID.
    """
    body: dict[str, Any] = {"email": email, "firstName": first_name, "lastName": last_name}
    if phone_number:
        body["phoneNumber"] = phone_number
    if home_location_id is not None:
        body["homeLocationId"] = home_location_id
    return await _call(client().post("/host/members", body))


@mcp.tool()
async def update_member(
    member_id: int,
    first_name: str | None = None,
    last_name: str | None = None,
    email: str | None = None,
    phone_number: str | None = None,
    remove_phone_number: bool = False,
) -> dict:
    """Update a member's name, email and/or phone number.

    Uses PUT /host/members/{id}/name, /email, /phone-number, and
    DELETE /host/members/{id}/phone-number (remove_phone_number=True).
    Only the fields you pass are changed. Changing the name needs both first and last
    name; if you give only one, the other is kept from the current profile.

    Args:
        member_id: Momence member ID.
        first_name: New first name.
        last_name: New last name.
        email: New email address.
        phone_number: New phone number.
        remove_phone_number: Delete all phone number records for the member.
    """
    if phone_number and remove_phone_number:
        raise ToolError("Pass either phone_number or remove_phone_number, not both.")
    if not any([first_name, last_name, email, phone_number, remove_phone_number]):
        raise ToolError("Nothing to update - pass at least one field.")
    c = client()
    changed: list[str] = []
    if first_name or last_name:
        if not (first_name and last_name):
            current = await _call(c.get(f"/host/members/{member_id}"))
            first_name = first_name or current.get("firstName")
            last_name = last_name or current.get("lastName")
        await _call(c.put(f"/host/members/{member_id}/name", {"firstName": first_name, "lastName": last_name}))
        changed.append("name")
    if email:
        await _call(c.put(f"/host/members/{member_id}/email", {"email": email}))
        changed.append("email")
    if phone_number:
        await _call(c.put(f"/host/members/{member_id}/phone-number", {"phoneNumber": phone_number}))
        changed.append("phoneNumber")
    if remove_phone_number:
        await _call(c.delete(f"/host/members/{member_id}/phone-number"))
        changed.append("phoneNumber (removed)")
    return {"status": "updated", "memberId": member_id, "changed": changed}


@mcp.tool()
async def list_tags(page: int = 0, page_size: int = 100) -> dict:
    """List the studio's customer tags/badges (GET /host/tags).

    Args:
        page: Zero-based page number.
        page_size: Results per page (1-100).
    """
    return await _call(
        client().get("/host/tags", page=max(page, 0), pageSize=_ps(page_size, 100), sortBy="name", sortOrder="ASC")
    )


@mcp.tool()
async def tag_member(member_id: int, tag_id: int, action: Literal["assign", "unassign"] = "assign") -> dict:
    """Assign or remove a tag on a member (POST/DELETE /host/members/{id}/tags/{tagId}).

    Use list_tags to find tag IDs.

    Args:
        member_id: Momence member ID.
        tag_id: Tag ID.
        action: "assign" or "unassign".
    """
    path = f"/host/members/{member_id}/tags/{tag_id}"
    if action == "assign":
        await _call(client().post(path))
    else:
        await _call(client().delete(path))
    return {"status": f"{action}ed", "memberId": member_id, "tagId": tag_id}


# --------------------------------------------------------------------------- #
# Waitlist & recurring bookings
# --------------------------------------------------------------------------- #
@mcp.tool()
async def add_member_to_waitlist(
    session_id: int,
    member_id: int,
    bought_membership_ids: list[int] | None = None,
) -> dict:
    """Put a member on a session's waitlist (POST /host/sessions/{id}/waitlist/bookings).

    Args:
        session_id: Session ID.
        member_id: Member ID.
        bought_membership_ids: Memberships to use when they're promoted from the waitlist.
            Omit to let Momence pick the best matching membership automatically.
    """
    body: dict[str, Any] = {"memberId": member_id}
    if bought_membership_ids:
        body["useBoughtMembershipIds"] = bought_membership_ids
    result = await _call(client().post(f"/host/sessions/{session_id}/waitlist/bookings", body))
    return {"status": "waitlisted", **(result or {})}


@mcp.tool()
async def cancel_recurring_booking(recurring_booking_id: int, after_session_id: int | None = None) -> dict:
    """Cancel a recurring (standing) booking and its individual bookings
    (DELETE /host/session-recurring-bookings/{id}).

    Find the recurring_booking_id in the `recurringBookingId` field of a roster entry
    (get_session_details).

    Args:
        recurring_booking_id: The recurringBookingId.
        after_session_id: Only cancel occurrences after this session ID (keeps earlier ones).
    """
    body: dict[str, Any] = {}
    if after_session_id is not None:
        body["afterSessionId"] = after_session_id
    await _call(client().delete(f"/host/session-recurring-bookings/{recurring_booking_id}", body))
    return {"status": "cancelled", "recurringBookingId": recurring_booking_id, "afterSessionId": after_session_id}


# --------------------------------------------------------------------------- #
# Memberships: catalog, credits, freezes
# --------------------------------------------------------------------------- #
@mcp.tool()
async def list_memberships(
    page: int = 0,
    page_size: int = 100,
    include_disabled: bool = False,
    only_featured: bool = False,
    compatible_with_session_id: int | None = None,
    compatible_with_appointment_id: int | None = None,
    sort_by: Literal["name", "orderNumber"] = "orderNumber",
) -> dict:
    """The studio's membership/pack catalog - what's for sale (GET /host/memberships).

    Includes type (subscription, package-events, package-money, ...), price, credits,
    duration, auto-renew, usage limits, intro-offer and trial settings.

    Args:
        page: Zero-based page number.
        page_size: Results per page (1-200).
        include_disabled: Include disabled memberships.
        only_featured: Only featured memberships.
        compatible_with_session_id: Only memberships usable for this session.
        compatible_with_appointment_id: Only memberships usable for this appointment.
        sort_by: name or orderNumber.
    """
    return await _call(
        client().get(
            "/host/memberships",
            page=max(page, 0),
            pageSize=_ps(page_size, 200),
            sortBy=sort_by,
            sortOrder="ASC",
            includeDisabled=_b(include_disabled),
            onlyFeatured=_b(only_featured) if only_featured else None,
            compatibleWithSessionId=compatible_with_session_id,
            compatibleWithAppointmentId=compatible_with_appointment_id,
        )
    )


@mcp.tool()
async def update_membership_credits(
    member_id: int,
    bought_membership_id: int,
    event_credits_left: float | None = None,
    money_credits_left: float | None = None,
) -> dict:
    """Set the remaining credits on a member's pack
    (PUT /host/members/{id}/bought-memberships/{boughtMembershipId}/credits).

    This SETS the balance (not adds). Use event_credits_left for class packs
    (package-events) and money_credits_left for money packs (package-money).
    Check the current balance with get_member_details first.

    Args:
        member_id: Member ID.
        bought_membership_id: The member's bought membership ID.
        event_credits_left: New class-credit balance (>= 0).
        money_credits_left: New money-credit balance (>= 0).
    """
    body: dict[str, Any] = {}
    if event_credits_left is not None:
        body["eventCreditsLeft"] = event_credits_left
    if money_credits_left is not None:
        body["moneyCreditsLeft"] = money_credits_left
    if not body:
        raise ToolError("Pass event_credits_left and/or money_credits_left.")
    if any(v < 0 for v in body.values()):
        raise ToolError("Credit balances cannot be negative.")
    result = await _call(
        client().put(f"/host/members/{member_id}/bought-memberships/{bought_membership_id}/credits", body)
    )
    return {"status": "updated", "boughtMembershipId": bought_membership_id, **(result or {})}


@mcp.tool()
async def manage_membership_freeze(
    member_id: int,
    bought_membership_id: int,
    action: Literal[
        "freeze", "schedule_freeze", "unfreeze", "schedule_unfreeze", "remove_scheduled_unfreeze"
    ],
    freeze_at: str | None = None,
    unfreeze_at: str | None = None,
    freeze_before_renewal: bool = False,
    reason: str | None = None,
) -> dict:
    """Freeze or unfreeze a member's membership, now or on a schedule.

    Actions:
      - "freeze": freeze now (or at freeze_at, or before next renewal), optionally
        with an automatic unfreeze at unfreeze_at. PUT .../membership-freeze
      - "schedule_freeze": schedule a future freeze at freeze_at (or before renewal).
        PUT .../membership-schedule-freeze
      - "unfreeze": unfreeze now, or cancel a scheduled freeze.
        DELETE .../membership-schedule-freeze
      - "schedule_unfreeze": schedule an unfreeze at unfreeze_at.
        PUT .../membership-schedule-unfreeze
      - "remove_scheduled_unfreeze": cancel a scheduled unfreeze.
        DELETE .../membership-schedule-unfreeze

    Momence may charge a freeze fee depending on the membership's settings.

    Args:
        member_id: Member ID.
        bought_membership_id: The member's bought membership ID.
        action: One of the actions above.
        freeze_at: When to freeze (YYYY-MM-DD or ISO-8601). Omit for "now".
        unfreeze_at: When to unfreeze (YYYY-MM-DD or ISO-8601).
        freeze_before_renewal: Freeze just before the next renewal instead of a date.
        reason: Optional reason (freeze action only).
    """
    base = f"/host/members/{member_id}/bought-memberships/{bought_membership_id}"
    c = client()

    def freeze_fields() -> dict[str, Any]:
        if freeze_before_renewal:
            return {"freezeType": "before_renewal", "freezeAt": None}
        if freeze_at:
            return {"freezeType": "scheduled", "freezeAt": _iso(freeze_at)}
        return {"freezeType": "now", "freezeAt": None}

    if action == "freeze":
        body = {
            **freeze_fields(),
            "unfreezeType": "scheduled" if unfreeze_at else "not_set",
            "unfreezeAt": _iso(unfreeze_at) if unfreeze_at else None,
        }
        if reason:
            body["reason"] = reason
        await _call(c.put(f"{base}/membership-freeze", body))
    elif action == "schedule_freeze":
        if not (freeze_at or freeze_before_renewal):
            raise ToolError("schedule_freeze needs freeze_at or freeze_before_renewal=True.")
        body = freeze_fields()
        await _call(c.put(f"{base}/membership-schedule-freeze", body))
    elif action == "unfreeze":
        body = None
        await _call(c.delete(f"{base}/membership-schedule-freeze"))
    elif action == "schedule_unfreeze":
        if not unfreeze_at:
            raise ToolError("schedule_unfreeze needs unfreeze_at.")
        body = {"unfreezeType": "scheduled", "unfreezeAt": _iso(unfreeze_at)}
        await _call(c.put(f"{base}/membership-schedule-unfreeze", body))
    else:
        body = None
        await _call(c.delete(f"{base}/membership-schedule-unfreeze"))
    return {"status": "ok", "action": action, "boughtMembershipId": bought_membership_id, "sent": body}


# --------------------------------------------------------------------------- #
# Appointments, sales, payments
# --------------------------------------------------------------------------- #
@mcp.tool()
async def list_appointments(
    start_after: str | None = None,
    start_before: str | None = None,
    include_cancelled: bool = False,
    include_cancelled_attendees: bool = False,
    is_paid: bool | None = None,
    page: int = 0,
    page_size: int = 100,
    sort_order: Literal["ASC", "DESC"] = "ASC",
) -> dict:
    """All appointment reservations across the studio (GET /host/appointments/reservations).

    Each has service, board, teacher(s), times, price/deposit/paid status, location and
    attendees (memberId, name, attendanceStatus). Defaults to upcoming appointments.

    Args:
        start_after: Only appointments starting after this (YYYY-MM-DD/ISO). Defaults to now;
            pass "all" for no lower bound.
        start_before: Only appointments starting before this.
        include_cancelled: Include cancelled appointments.
        include_cancelled_attendees: Include cancelled attendees within appointments.
        is_paid: Filter by paid (true) / unpaid (false). Omit for both.
        page: Zero-based page number.
        page_size: Results per page (1-200).
        sort_order: ASC (soonest first) or DESC.
    """
    if start_after is None:
        start_after = datetime.now(timezone.utc).isoformat()
    elif start_after.strip().lower() == "all":
        start_after = None
    return await _call(
        client().get(
            "/host/appointments/reservations",
            page=max(page, 0),
            pageSize=_ps(page_size, 200),
            sortBy="startsAt",
            sortOrder=sort_order,
            startAfter=_iso(start_after),
            startBefore=_iso(start_before, end_of_day=True),
            includeCancelled=_b(include_cancelled),
            includeCancelledAttendees=_b(include_cancelled_attendees),
            isPaid=_b(is_paid),
        )
    )


@mcp.tool()
async def list_sales(
    page: int = 0,
    page_size: int = 50,
    sort_by: str | None = None,
    sort_order: Literal["ASC", "DESC"] = "DESC",
) -> dict:
    """Recent sales with line items and payment methods (GET /host/sales).

    EXPERIMENTAL in Momence: it may need to be enabled by Momence support. Each sale has
    saleDate, items (itemType, name, paying/target member, quantity, unit price, tax,
    discount code, linked session/appointment/product) and payment methods used.
    For date-ranged totals use run_report with report_type="total-sales".

    Args:
        page: Zero-based page number.
        page_size: Results per page.
        sort_by: Field to sort by (Momence doesn't document the allowed values).
        sort_order: DESC (newest first) or ASC.
    """
    return await _call(
        client().get(
            "/host/sales",
            page=max(page, 0),
            pageSize=max(page_size, 1),
            sortBy=sort_by,
            sortOrder=sort_order,
        )
    )


@mcp.tool()
async def get_payment_transaction(payment_transaction_id: int) -> dict:
    """Full details of one payment (GET /host/payment-transactions/{id}).

    Includes status, amounts, tax, processor/platform fees, payment source and purchase
    type, sales line items, the payment methods/memberships/gift cards used, refunds
    and failure reason. Transaction IDs appear in notes, reports and sales.

    Args:
        payment_transaction_id: Payment transaction ID.
    """
    return await _call(client().get(f"/host/payment-transactions/{payment_transaction_id}"))


# --------------------------------------------------------------------------- #
# Leads & semesters
# --------------------------------------------------------------------------- #
@mcp.tool()
async def list_customer_leads(
    query: str | None = None,
    source_id: int | None = None,
    stage_id: int | None = None,
    page: int = 0,
    page_size: int = 50,
    sort_order: Literal["ASC", "DESC"] = "DESC",
    include_sources_and_stages: bool = True,
) -> dict:
    """List prospective-customer leads (GET /host/customer-leads), newest first.

    A lead with a non-null memberId has converted into a member. By default the
    response also includes the lead sources and stages (to resolve sourceId/stageId).

    Args:
        query: Search by first/last name, email or phone.
        source_id: Only leads from this source.
        stage_id: Only leads in this stage.
        page: Zero-based page number.
        page_size: Results per page (1-100).
        sort_order: DESC (newest first) or ASC.
        include_sources_and_stages: Also return the lead source and stage lists.
    """
    c = client()
    leads = await _call(
        c.get(
            "/host/customer-leads",
            page=max(page, 0),
            pageSize=_ps(page_size, 100),
            sortBy="createdAt",
            sortOrder=sort_order,
            query=query or None,
            sourceId=source_id,
            stageId=stage_id,
        )
    )
    if not include_sources_and_stages:
        return leads
    sources = await _call(c.get("/host/customer-lead-sources", page=0, pageSize=100, sortBy="name"))
    stages = await _call(c.get("/host/customer-lead-stages", page=0, pageSize=100, sortBy="order"))
    return {
        **leads,
        "leadSources": sources.get("payload", sources),
        "leadStages": stages.get("payload", stages),
    }


@mcp.tool()
async def list_semesters(
    active_from: str | None = None,
    active_to: str | None = None,
    include_cancelled: bool = False,
    include_drafts: bool = False,
    page: int = 0,
    page_size: int = 100,
    sort_by: Literal["startsAt", "endsAt", "name"] = "startsAt",
    sort_order: Literal["ASC", "DESC"] = "ASC",
) -> dict:
    """List semesters - groups of recurring classes (GET /host/semesters).

    A semester's id matches the semesterId on sessions.

    Args:
        active_from: Only semesters still running on/after this date.
        active_to: Only semesters that started on/before this date.
        include_cancelled: Include cancelled semesters.
        include_drafts: Include unpublished drafts.
        page: Zero-based page number.
        page_size: Results per page (1-200).
        sort_by: startsAt, endsAt or name.
        sort_order: ASC or DESC.
    """
    return await _call(
        client().get(
            "/host/semesters",
            page=max(page, 0),
            pageSize=_ps(page_size, 200),
            sortBy=sort_by,
            sortOrder=sort_order,
            activeFrom=_iso(active_from),
            activeTo=_iso(active_to, end_of_day=True),
            includeCancelled=_b(include_cancelled),
            includeDrafts=_b(include_drafts),
        )
    )


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #
@mcp.tool()
async def run_report(
    report_type: Literal["total-sales", "payroll", "franchise-gift-card-reconciliation"],
    date_from: str,
    date_to: str,
    host_id: int | None = None,
    location_id: int | None = None,
    teacher_id: int | None = None,
    tag_id: int | None = None,
    member_home_location_id: int | None = None,
    include_refunds: bool | None = None,
    sale_types: list[str] | None = None,
    money_credit_sales_filter: Literal[
        "noFilter", "filterOutMoneyCreditSales", "filterOutSalesPaidByMoneyCredits"
    ] | None = None,
    exclude_gift_card_payment_method: bool | None = None,
    exclude_transaction_fees_in_sale_value: bool | None = None,
    include_vat_in_revenue: bool | None = None,
    wait_seconds: int = 60,
) -> dict:
    """Generate a Momence report (POST /host/reports) and wait for the result.

    RATE LIMITED by Momence to 100 report runs per day - don't run reports in loops.
    If the report isn't done within wait_seconds, returns its id; fetch it later with
    get_report.

    Report types and their extra options:
      - "total-sales": every sale line in the range (customer, item, value, VAT, payment
        method/status, refunds). Options: location_id, tag_id, include_refunds,
        sale_types (e.g. ["membership","session","product"]), money_credit_sales_filter,
        exclude_gift_card_payment_method, exclude_transaction_fees_in_sale_value.
      - "payroll": per-teacher sessions, appointments, attendees, revenue, payouts, tips,
        commissions and time tracking. Options: teacher_id, location_id,
        member_home_location_id, include_vat_in_revenue.
      - "franchise-gift-card-reconciliation": cross-studio gift card balances.

    Args:
        report_type: Which report.
        date_from: Range start (YYYY-MM-DD or ISO-8601).
        date_to: Range end (a bare date includes that whole day).
        host_id: Momence host (studio) ID. Defaults to MOMENCE_HOST_ID from the env file.
        location_id: Filter (total-sales, payroll).
        teacher_id: Filter (payroll).
        tag_id: Filter (total-sales).
        member_home_location_id: Filter (payroll).
        include_refunds: total-sales option.
        sale_types: total-sales option.
        money_credit_sales_filter: total-sales option.
        exclude_gift_card_payment_method: total-sales option.
        exclude_transaction_fees_in_sale_value: total-sales option.
        include_vat_in_revenue: payroll option.
        wait_seconds: How long to poll for completion (0-120).
    """
    if host_id is None:
        env_host = os.environ.get("MOMENCE_HOST_ID")
        if not env_host:
            raise ToolError(
                "run_report needs the studio's Momence host_id. Pass host_id, or add "
                "MOMENCE_HOST_ID=<id> to the server's env file. (The host ID is in your "
                "Momence dashboard URL / settings.)"
            )
        host_id = int(env_host)
    params: dict[str, Any] = {
        "reportType": report_type,
        "hostId": host_id,
        "dateRange": {"from": _iso(date_from), "to": _iso(date_to, end_of_day=True)},
    }
    options = {
        "total-sales": {
            "locationId": location_id,
            "tagId": tag_id,
            "includeRefunds": include_refunds,
            "saleTypes": sale_types,
            "moneyCreditSalesFilter": money_credit_sales_filter,
            "excludeGiftCardPaymentMethod": exclude_gift_card_payment_method,
            "excludeTransactionFeesInSaleValue": exclude_transaction_fees_in_sale_value,
        },
        "payroll": {
            "teacherId": teacher_id,
            "locationId": location_id,
            "memberHomeLocationId": member_home_location_id,
            "includeVatInRevenue": include_vat_in_revenue,
        },
        "franchise-gift-card-reconciliation": {},
    }[report_type]
    params.update({k: v for k, v in options.items() if v is not None})

    created = await _call(client().post("/host/reports", {"parameters": params}))
    run_id = created.get("id")
    if not run_id:
        raise ToolError(f"Momence did not return a report id: {created}")
    return await _wait_for_report(int(run_id), max(0, min(wait_seconds, 120)))


@mcp.tool()
async def get_report(report_run_id: int, wait_seconds: int = 0) -> dict:
    """Fetch a report started with run_report (GET /host/reports/{id}).

    status is queued, running, completed or failed; `data.items` holds the rows once
    completed. Rate limited by Momence to 1000 reads per day.

    Args:
        report_run_id: The report run id.
        wait_seconds: Optionally keep polling up to this many seconds (0-120).
    """
    return await _wait_for_report(report_run_id, max(0, min(wait_seconds, 120)))


async def _wait_for_report(run_id: int, wait_seconds: int) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_seconds
    delay = 2.0
    while True:
        report = await _call(client().get(f"/host/reports/{run_id}"))
        status = report.get("status") if isinstance(report, dict) else None
        if status in ("completed", "failed") or loop.time() >= deadline:
            if status not in ("completed", "failed"):
                report = {**report, "note": f"Still {status}; call get_report({run_id}) later."}
            return report
        await asyncio.sleep(min(delay, max(0.0, deadline - loop.time())))
        delay = min(delay * 1.5, 10.0)


def main() -> None:
    log.info("Starting Momence MCP server (stdio), API base %s", base_url())
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
