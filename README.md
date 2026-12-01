# Momence MCP Server

A local [Model Context Protocol](https://modelcontextprotocol.io) server that lets Claude (Claude Code or Claude Desktop) manage a Momence studio through the **Momence v2 host API** (`https://api.momence.com/api/v2`).

It runs on your machine over **stdio**: nothing is hosted, and your Momence credentials stay in a local `.env` file. It works on **macOS and Windows**.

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

## Before you start

You need:
- **[Claude Code](https://claude.com/claude-code)** installed, so `claude` works in a terminal. Claude Desktop is optional.
- **Momence API client credentials**: a `client_id` and `client_secret`. Create them in the Momence dashboard's API / developer settings, or ask Momence support.
- **A Momence staff login** (email and password) that the server will act as. A dedicated user such as "Claude Assistant", with only the permissions you want Claude to have, is recommended.

You do **not** need to install Python. The installer sets up [`uv`](https://docs.astral.sh/uv/), which downloads the right Python automatically.

---

## Option A: let Claude Code install it (easiest)

Open a terminal, run `claude`, and paste this prompt:

````text
Install the Momence MCP server from https://github.com/mplanck-riskima/nms-momence-mcp on this computer.

1. Detect whether this is macOS or Windows.
2. Make sure git is available. On macOS, run `xcode-select --install` if git is missing. On Windows, run
   `winget install --id Git.Git -e`. If git can't be installed, download
   https://github.com/mplanck-riskima/nms-momence-mcp/archive/refs/heads/main.zip and unzip it instead.
3. Get the code into my home folder as `momence-mcp`. On macOS that's ~/momence-mcp; on Windows it's
   %USERPROFILE%\momence-mcp. If the folder already exists, run `git pull` there instead of cloning.
4. Run the installer non-interactively:
   - macOS:   cd ~/momence-mcp && chmod +x install-mac.sh && ./install-mac.sh --skip-auth
   - Windows: powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\momence-mcp\install-windows.ps1" -SkipAuth
5. Confirm the server is registered with `claude mcp get momence`.
6. Show me the Claude Desktop JSON snippet the installer printed and where that config file lives.
7. Then STOP. Tell me to open a NEW terminal window and run `uv run auth_setup.py` inside the
   momence-mcp folder myself. It asks for the Momence client ID, client secret, staff email and
   password, which I must type there. Never ask me to paste those values into this chat.
8. After I've done that, tell me to restart Claude Code and test with:
   "List my Momence classes for this week".
````

Then do the one step Claude can't do for you: **log in to Momence** in a separate terminal.

```bash
# macOS
cd ~/momence-mcp && uv run auth_setup.py
```
```powershell
# Windows (PowerShell)
cd $env:USERPROFILE\momence-mcp; uv run auth_setup.py
```

Restart Claude Code, run `/mcp` to confirm `momence` is connected, and ask: *"List my Momence classes for this week."*

---

## Option B: install by hand

### macOS
```bash
git clone https://github.com/mplanck-riskima/nms-momence-mcp.git ~/momence-mcp
cd ~/momence-mcp
chmod +x install-mac.sh
./install-mac.sh
```

### Windows (PowerShell)
```powershell
git clone https://github.com/mplanck-riskima/nms-momence-mcp.git $env:USERPROFILE\momence-mcp
cd $env:USERPROFILE\momence-mcp
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
```

No git? Download the [ZIP](https://github.com/mplanck-riskima/nms-momence-mcp/archive/refs/heads/main.zip), unzip it to the folder above, and run the same installer command.

Both installers:
1. install `uv` if it's missing
2. install dependencies (`uv sync`) and check that the server imports
3. run the Momence login helper (`auth_setup.py`) if `.env` has no tokens yet
4. register the server with Claude Code: `claude mcp add momence --scope user -- <uv> --directory <folder> run server.py`
5. print a ready-to-paste Claude Desktop config snippet

Re-running an installer is safe. It updates dependencies and the registration, and keeps your existing login.

---

## Claude Desktop (optional)

Claude Desktop uses the same local server. Add the snippet the installer printed to:

| OS | Config file |
|---|---|
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |

The easiest way to open the file is in Claude Desktop: **Settings → Developer → Edit Config**.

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

On Windows, the paths look like `"C:\\Users\\YOU\\.local\\bin\\uv.exe"` and `"C:\\Users\\YOU\\momence-mcp"`. Backslashes must be doubled in JSON.

Use **absolute paths**: Claude Desktop doesn't load your shell `PATH`. If you already have an `"mcpServers"` block, add `"momence"` inside it. Then **fully quit** Claude Desktop (from the tray or menu bar, not just the window) and reopen it. The Momence tools appear under the tools (🔨) menu.

---

## Authentication details

`auth_setup.py` prompts for the client ID and secret plus a staff email and password, and calls:

```
POST https://api.momence.com/api/v2/auth/token
Authorization: Basic base64(client_id:client_secret)
Content-Type: application/x-www-form-urlencoded

grant_type=password&username=<email>&password=<password>
```

It writes `MOMENCE_CLIENT_ID`, `MOMENCE_CLIENT_SECRET`, `MOMENCE_ACCESS_TOKEN`, `MOMENCE_ACCESS_TOKEN_EXPIRES_AT` and `MOMENCE_REFRESH_TOKEN` to `.env`. If client ID and secret values are already in `.env`, press Enter to keep them.

**Why a staff login is needed:** Momence's token endpoint only supports the `password`, `refresh_token` and `authorization_code` grants; there is no client-credentials-only grant. Host API calls always act *as a staff user*. The email and password are used **once** and are **never stored**. After that, only the refresh token is used.

**Automatic refresh:** the server refreshes the access token ~60 seconds before it expires, and on any `401`. It retries the request once and saves the rotated tokens to `.env`. If the refresh fails (for example, the refresh token expired or was revoked), the tool tells you to run `uv run auth_setup.py` again. The running server picks up the new login automatically.

---

## Configuration

| Variable | Required | Description |
|---|---|---|
| `MOMENCE_CLIENT_ID` | yes | API client ID |
| `MOMENCE_CLIENT_SECRET` | yes | API client secret |
| `MOMENCE_REFRESH_TOKEN` | yes | Written by `auth_setup.py`; rotated automatically |
| `MOMENCE_ACCESS_TOKEN` | auto | Cached access token |
| `MOMENCE_ACCESS_TOKEN_EXPIRES_AT` | auto | Expiry of the cached access token |
| `MOMENCE_ENV_FILE` | no | Path to the credentials file to use instead of `<project>/.env` (see [Multiple accounts](#multiple-accounts)) |
| `MOMENCE_BASE_URL` | no | Defaults to `https://api.momence.com/api/v2` |
| `MOMENCE_LOG_LEVEL` | no | `DEBUG` / `INFO` (default) / `WARNING` |

Logs go to **stderr only**, because stdout carries the MCP protocol. In Claude Code, use `claude --debug`. In Claude Desktop, see `~/Library/Logs/Claude/mcp-server-momence.log` (macOS) or `%APPDATA%\Claude\logs\mcp-server-momence.log` (Windows).

---

## Multiple accounts

To connect more than one Momence login or API client (for example one per studio), give each its own credentials file with `MOMENCE_ENV_FILE` and register the server once per account under a different name.

```bash
# 1. Log in once per account (creates the file; the folder is created if needed)
MOMENCE_ENV_FILE=~/.momence/studio-b.env uv run auth_setup.py

# 2. Register each account with Claude Code under its own name
claude mcp add momence-studio-b --scope user \
  -e MOMENCE_ENV_FILE=$HOME/.momence/studio-b.env \
  -- ~/.local/bin/uv --directory ~/momence-mcp run server.py
```

For Claude Desktop, add one entry per account with an `"env"` block:

```json
"momence-studio-b": {
  "command": "/Users/YOU/.local/bin/uv",
  "args": ["--directory", "/Users/YOU/momence-mcp", "run", "server.py"],
  "env": { "MOMENCE_ENV_FILE": "/Users/YOU/.momence/studio-b.env" }
}
```

Each server exposes the same tools, so Claude tells the accounts apart by server name. Use absolute paths, and keep these files private: they hold credentials. Without `MOMENCE_ENV_FILE`, nothing changes and `.env` in the project folder is used.

---

## How booking payment works

`book_member_into_session(session_id, member_id, payment=...)`:

- **`auto`** (default): checks which of the member's bought memberships or packages can pay for the session (`/host/checkout/compatible-memberships`). It uses the one you pass in `bought_membership_id`, or else the first compatible one. It then gets the exact price (`/host/checkout/prices`) and books via `/host/checkout`. If nothing is compatible, it stops and lists the reasons. It **never** silently books for free.
- **`membership`**: the same flow, but `bought_membership_id` is required.
- **`free`**: a complimentary booking (`/host/sessions/{id}/bookings/free`); no credits are used. Supports `create_recurring_booking=true`.

Card payments aren't supported. Momence's host checkout currently only accepts membership payment for sessions.

---

## Updating

```bash
cd ~/momence-mcp && git pull && uv sync          # macOS
```
```powershell
cd $env:USERPROFILE\momence-mcp; git pull; uv sync   # Windows
```
Then restart Claude Code or Claude Desktop.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Momence is not authenticated…" | Run `uv run auth_setup.py` in the project folder |
| "token refresh failed" | Refresh token expired or revoked: run `uv run auth_setup.py` again |
| `uv: command not found` right after install | Open a new terminal (the installer added `~/.local/bin` to your PATH) |
| Windows: "running scripts is disabled on this system" | Use `powershell -ExecutionPolicy Bypass -File .\install-windows.ps1` |
| `HTTP 403` | The staff user lacks permission for that action in Momence |
| `err-incompatible-membership`, `err-session-is-full`, … | A Momence business-rule error; the message explains what went wrong |
| Server not listed in `/mcp` | Re-run the installer, or check `claude mcp list` / `claude mcp get momence` |
| Claude Desktop: "spawn uv ENOENT" | Use the absolute path to `uv` in `command` (`which uv` / `where uv`) |

## Security notes
- `.env` holds live credentials. It is gitignored, and on macOS it is created with `chmod 600`. Never commit or share it.
- Each install (each studio / client) should run `auth_setup.py` with its **own** credentials.
- To revoke access, remove the API client or staff user in Momence, or delete `.env`.

## Project layout
```
server.py            MCP server + tools (stdio)
momence_auth.py      shared OAuth token helpers
auth_setup.py        one-time Momence login CLI
install-mac.sh       macOS installer
install-windows.ps1  Windows installer
.env.example         config template
```
