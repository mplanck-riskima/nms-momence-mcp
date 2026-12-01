# Momence MCP Server

A local [Model Context Protocol](https://modelcontextprotocol.io) server that lets Claude (Claude Code or Claude Desktop) manage a Momence studio through the **Momence v2 host API** (`https://api.momence.com/api/v2`).

It runs on your machine over **stdio**: nothing is hosted, and your Momence credentials stay in a local `.env` file.

## What it can do

| Tool | Momence endpoint(s) | Purpose |
|---|---|---|
| `list_sessions` | `GET /host/sessions` | Upcoming classes, with date range (`start_after` / `start_before`), teacher, location and paging filters |
| `get_session_details` | `GET /host/sessions/{id}` + `GET /host/sessions/{id}/bookings` | Session info plus the full roster, with booking IDs and check-in status |
| `search_members` | `POST /host/members/list` | Find customers by name, email or phone |
| `get_member_details` | `GET /host/members/{id}` + `GET /host/members/{id}/bought-memberships/active` | Profile plus active memberships, packages and remaining credits |
| `book_member_into_session` | `POST /host/checkout/compatible-memberships` → `/prices` → `/checkout`, or `POST /host/sessions/{id}/bookings/free` | Book using a membership or credits (auto-picks a compatible one), or a free/comp booking |
| `cancel_session_booking` | `DELETE /host/session-bookings/{bookingId}` | Cancel, with refund, late-cancel and notification options |
| `check_in_member` | `POST` / `DELETE /host/session-bookings/{bookingId}/check-in` | Check a member in, or undo a check-in |

Bookings can be identified either by `booking_id` or by `session_id` + `member_id`.

> **Heads-up:** booking, cancelling and check-in change live studio data. Claude is told to confirm with you when your intent is unclear.

---

## Quick start on a Mac (recommended for client installs)

Requirements: macOS, [Claude Code](https://claude.com/claude-code) installed (`claude` on your PATH), and a Momence account with API access.

1. **Copy this folder to the Mac.** For example, `git clone` it or unzip it to `~/momence-mcp`. Do **not** copy someone else's `.env`.
2. **Run the installer:**
   ```bash
   cd ~/momence-mcp
   chmod +x install-mac.sh
   ./install-mac.sh
   ```
   The installer:
   - installs [`uv`](https://docs.astral.sh/uv/) if it's missing (Python is handled automatically, so no separate Python install is needed)
   - installs dependencies (`uv sync`)
   - runs the **Momence login helper**, which asks for the client ID, client secret, staff email and password (see below)
   - registers the server with Claude Code (`claude mcp add momence --scope user …`)
   - prints a ready-to-paste Claude Desktop config snippet
3. **Restart Claude Code** and ask: *"List my Momence classes for this week."* Use `/mcp` in Claude Code to confirm `momence` is connected.

That's it. The server refreshes its own access token, so you shouldn't need to log in again unless the refresh token expires or is revoked.

---

## Authentication

### 1. Get API client credentials from Momence
In the Momence dashboard, open the API / developer settings and create (or ask Momence support for) an **API client**. You will get:

- `MOMENCE_CLIENT_ID`
- `MOMENCE_CLIENT_SECRET`

### 2. Log in once with a staff account
```bash
uv run auth_setup.py
```
The helper prompts for the client ID and secret, plus a **staff username (email) and password**. It calls:

```
POST https://api.momence.com/api/v2/auth/token
Authorization: Basic base64(client_id:client_secret)
Content-Type: application/x-www-form-urlencoded

grant_type=password&username=<email>&password=<password>
```

It then writes `MOMENCE_CLIENT_ID`, `MOMENCE_CLIENT_SECRET`, `MOMENCE_ACCESS_TOKEN`, `MOMENCE_ACCESS_TOKEN_EXPIRES_AT` and `MOMENCE_REFRESH_TOKEN` to `.env`, with permissions set to `600`.

**Why a staff login is needed:** Momence's token endpoint only supports the `password`, `refresh_token` and `authorization_code` grants; there is no client-credentials-only grant. Host API calls always act *as a staff user*. The username and password are used **once** and are **never stored**. After that, only the refresh token is used.

> Tip: create a dedicated staff user (e.g. "Claude Assistant") with only the permissions you want Claude to have. Its actions then show clearly in Momence's activity history.

### 3. Automatic token refresh
On every call the server:
- uses the cached access token, refreshing it ~60 seconds before `accessTokenExpiresAt`
- on any `401`, calls `grant_type=refresh_token` (HTTP Basic client auth), retries the request once, and
- saves the new access and refresh tokens back to `.env`

If the refresh itself fails, the tool returns a clear message telling you to run `uv run auth_setup.py` again. Re-running it while the server is up works fine: the server picks up the new tokens from `.env` on its next refresh.

---

## Manual setup (any OS)

```bash
# 1. install uv: https://docs.astral.sh/uv/getting-started/installation/
curl -LsSf https://astral.sh/uv/install.sh | sh     # macOS / Linux
# 2. install deps
uv sync
# 3. log in
uv run auth_setup.py
# 4. sanity check
uv run python -c "import server"
```

### Register with Claude Code
```bash
claude mcp add momence --scope user -- uv --directory "$(pwd)" run server.py
```
(Use `--scope project` instead to share the registration via a `.mcp.json` in a repo. Omit `--scope` to register it for the current directory only.)

On Windows PowerShell:
```powershell
claude mcp add momence --scope user -- uv --directory "$PWD" run server.py
```

### Register with Claude Desktop
Edit `claude_desktop_config.json`:
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "momence": {
      "command": "/Users/YOU/.local/bin/uv",
      "args": ["--directory", "/Users/YOU/momence-mcp", "run", "server.py"]
    }
  }
}
```
Use **absolute paths**: Claude Desktop does not load your shell `PATH`. `which uv` shows the right `command` value. Restart Claude Desktop after editing.

---

## Configuration

| Variable | Required | Description |
|---|---|---|
| `MOMENCE_CLIENT_ID` | yes | API client ID |
| `MOMENCE_CLIENT_SECRET` | yes | API client secret |
| `MOMENCE_REFRESH_TOKEN` | yes | Written by `auth_setup.py`; rotated automatically |
| `MOMENCE_ACCESS_TOKEN` | auto | Cached access token |
| `MOMENCE_ACCESS_TOKEN_EXPIRES_AT` | auto | Expiry of the cached access token |
| `MOMENCE_BASE_URL` | no | Defaults to `https://api.momence.com/api/v2` |
| `MOMENCE_LOG_LEVEL` | no | `DEBUG` / `INFO` (default) / `WARNING` |

Logs go to **stderr only**, because stdout carries the MCP protocol. In Claude Code, run `claude --debug` to see them; in Claude Desktop, check `~/Library/Logs/Claude/mcp-server-momence.log`.

---

## How booking payment works

`book_member_into_session(session_id, member_id, payment=...)`:

- **`auto`** (default): checks which of the member's bought memberships or packages can pay for the session (`/host/checkout/compatible-memberships`). It uses the one you pass in `bought_membership_id`, or else the first compatible one. It then gets the exact price (`/host/checkout/prices`) and books via `/host/checkout`. If nothing is compatible, it stops and lists the reasons. It **never** silently books for free.
- **`membership`**: the same flow, but `bought_membership_id` is required.
- **`free`**: a complimentary booking (`/host/sessions/{id}/bookings/free`); no credits are used. Supports `create_recurring_booking=true`.

Card payments aren't supported. Momence's host checkout currently only accepts membership payment for sessions.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Momence is not authenticated…" | Run `uv run auth_setup.py` |
| "token refresh failed" | Refresh token expired or revoked: run `uv run auth_setup.py` again |
| `HTTP 403` | The staff user lacks permission for that action in Momence |
| `err-incompatible-membership`, `err-session-is-full`, … | A Momence business-rule error; the message explains what went wrong |
| Server not listed in `/mcp` | Re-run `install-mac.sh`, or check `claude mcp list` / `claude mcp get momence` |
| Claude Desktop shows "spawn uv ENOENT" | Use the absolute path to `uv` in `command` |

## Security notes
- `.env` holds live credentials. It is gitignored and created with `chmod 600`. Never commit or share it.
- Each install (each studio / client) should run `auth_setup.py` with its **own** credentials.
- To revoke access, remove the API client or staff user in Momence, or delete `.env`.

## Project layout
```
server.py         MCP server + tools (stdio)
momence_auth.py   shared OAuth token helpers
auth_setup.py     one-time login CLI
install-mac.sh    macOS one-shot installer
.env.example      config template
```
