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
                raise MomenceError(
                    "Momence is not authenticated: MOMENCE_CLIENT_ID, MOMENCE_CLIENT_SECRET "
                    f"and MOMENCE_REFRESH_TOKEN must be set in {ENV_PATH}. Run "
                    f"`MOMENCE_ENV_FILE={ENV_PATH} uv run auth_setup.py` "
                    "in the momence-mcp folder, then retry."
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


_client: MomenceClient | None = None


def client() -> MomenceClient:
    global _client
    if _client is None:
        _client = MomenceClient()
    return _client


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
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
        "Tools for managing a Momence studio as a host/staff user: list classes (sessions), "
        "view rosters, search members, view memberships, book, cancel and check in members. "
        "IDs are integers. Booking/cancel/check-in change real data - confirm with the user "
        "before acting when intent is ambiguous."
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
    sort_order: Literal["ASC", "DESC"] = "ASC",
) -> dict:
    """List classes/sessions (GET /host/sessions), sorted by start time.

    Args:
        start_after: Only sessions starting after this date/time (YYYY-MM-DD or ISO-8601).
            Defaults to now, so the result is upcoming sessions.
        start_before: Only sessions starting before this date/time. A bare date includes that whole day.
        page: Zero-based page number.
        page_size: Results per page (1-200).
        include_cancelled: Include cancelled sessions.
        teacher_id: Filter by teacher ID.
        location_id: Filter by location ID.
        sort_order: ASC (soonest first) or DESC.
    """
    if start_after is None:
        start_after = datetime.now(timezone.utc).isoformat()
    data = await _call(
        client().get(
            "/host/sessions",
            page=max(page, 0),
            pageSize=min(max(page_size, 1), 200),
            sortBy="startsAt",
            sortOrder=sort_order,
            startAfter=_iso(start_after),
            startBefore=_iso(start_before, end_of_day=True),
            includeCancelled=str(include_cancelled).lower(),
            teacherId=teacher_id,
            locationId=location_id,
        )
    )
    return data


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
    query: str,
    page: int = 0,
    page_size: int = 25,
    only_with_active_membership: bool = False,
) -> dict:
    """Search studio members/customers by name, email, or phone (POST /host/members/list).

    Args:
        query: Free-text search string (name, email, etc.).
        page: Zero-based page number.
        page_size: Results per page (1-100).
        only_with_active_membership: Restrict to members with an active membership.
    """
    body: dict[str, Any] = {
        "page": max(page, 0),
        "pageSize": min(max(page_size, 1), 100),
        "query": query,
    }
    if only_with_active_membership:
        body["filterPreset"] = "with-active-membership"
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


def main() -> None:
    log.info("Starting Momence MCP server (stdio), API base %s", base_url())
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
