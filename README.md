# Momence MCP Server

A local [Model Context Protocol](https://modelcontextprotocol.io) server that lets Claude (Claude Code or Claude Desktop) or ChatGPT (desktop app or Codex) manage a Momence studio through the **Momence v2 host API** (`https://api.momence.com/api/v2`).

It runs on your machine over **stdio**: nothing is hosted, and your Momence credentials stay in local `.env` files. It works on **macOS and Windows**, and can connect to **one or several studios** (see [Multiple studios](#multiple-studios)).

**Setup:** Claude Code ([Option A](#option-a-let-claude-code-install-it-easiest) or [B](#option-b-install-by-hand)) · [Claude Desktop](#claude-desktop-optional) · [ChatGPT](#chatgpt)

## What it can do

The server covers **every staff-side ("host") operation in the Momence v2 API** (42 of 43; the only one left out is `logout`, which would revoke the server's own login). It does not include Momence's customer-side "member" endpoints. Those act as a logged-in *customer* and can't be used with a staff login.

**Classes & bookings**

| Tool | Momence endpoint(s) | Purpose |
|---|---|---|
| `list_sessions` | `GET /host/sessions` | Classes by date range, type, teacher, location (upcoming by default) |
| `get_session_details` | `GET /host/sessions/{id}` + `/bookings` | Session info plus the full roster, with booking IDs and check-in status |
| `book_member_into_session` | `POST /host/checkout/compatible-memberships` → `/prices` → `/checkout`, or `POST /host/sessions/{id}/bookings/free` | Book using a membership or credits (auto-picks a compatible one), or a free/comp booking |
| `add_member_to_waitlist` | `POST /host/sessions/{id}/waitlist/bookings` | Waitlist a member for a full class |
| `cancel_session_booking` | `DELETE /host/session-bookings/{id}` | Cancel, with refund, late-cancel and notification options |
| `cancel_recurring_booking` | `DELETE /host/session-recurring-bookings/{id}` | Cancel a standing booking (optionally only after a given session) |
| `check_in_member` | `POST` / `DELETE /host/session-bookings/{id}/check-in` | Check in, or undo a check-in |
| `list_semesters` | `GET /host/semesters` | Semesters (groups of recurring classes) |

**Members**

| Tool | Momence endpoint(s) | Purpose |
|---|---|---|
| `search_members` | `POST /host/members/list` | Search by name, email or phone, or list or segment with advanced filters (visits, joined date, membership state, tags, custom fields…) |
| `get_member_details` | `GET /host/members/{id}` + `/bought-memberships/active` | Profile, visit counts, custom fields, tags, plus active memberships, packs and credits |
| `get_member_session_history` | `GET /host/members/{id}/sessions` | A member's past and future class bookings and attendance |
| `get_member_appointments` | `GET /host/members/{id}/appointments` | A member's appointments |
| `get_member_notes` | `GET /host/members/{id}/notes` | Staff notes on a member |
| `create_member` | `POST /host/members` | Add a new customer |
| `update_member` | `PUT /host/members/{id}/name`, `/email`, `/phone-number`; `DELETE …/phone-number` | Change name, email or phone |
| `list_tags` / `tag_member` | `GET /host/tags`; `POST` / `DELETE /host/members/{id}/tags/{tagId}` | List tags; assign or remove a tag |

**Memberships**

| Tool | Momence endpoint(s) | Purpose |
|---|---|---|
| `list_memberships` | `GET /host/memberships` | The studio's catalog: prices, credits, duration, renewals, limits |
| `update_membership_credits` | `PUT …/bought-memberships/{id}/credits` | Set a pack's remaining class or money credits |
| `manage_membership_freeze` | `PUT` / `DELETE …/membership-freeze`, `-schedule-freeze`, `-schedule-unfreeze` | Freeze now or on a schedule, unfreeze, schedule or cancel an unfreeze |

**Appointments, money & reporting**

| Tool | Momence endpoint(s) | Purpose |
|---|---|---|
| `list_appointments` | `GET /host/appointments/reservations` | All appointments with attendees and paid status |
| `list_sales` | `GET /host/sales` | Sales line items and payment methods (*experimental in Momence; may need enabling by Momence support*) |
| `get_payment_transaction` | `GET /host/payment-transactions/{id}` | One payment: amounts, fees, methods, refunds, failure reason |
| `run_report` / `get_report` | `POST /host/reports`, `GET /host/reports/{id}` | **Total sales**, **payroll** and **franchise gift-card reconciliation** reports for a date range. Limited to 100 runs a day; needs `MOMENCE_HOST_ID` |
| `list_customer_leads` | `GET /host/customer-leads` + `-lead-sources` + `-lead-stages` | Leads, with their source, stage and conversion |
| `get_my_profile` | `GET /auth/profile` | Which staff account this server is logged in as |

Bookings can be identified either by `booking_id` or by `session_id` + `member_id`.

> **Heads-up:** booking, waitlisting, cancelling, check-in, member edits, tags, credits and freezes all change live studio data. The assistant is told to confirm with you when your intent is unclear.

---

## Before you start

You need:
- **An AI app:** [Claude Code](https://claude.com/claude-code) (so `claude` works in a terminal), Claude Desktop, the ChatGPT desktop app, or Codex CLI.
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
5. Confirm the server is registered with `claude mcp get momence`. (For several studios, follow "Multiple studios" in the README after the install instead.)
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

## ChatGPT

The **ChatGPT desktop app** (and Codex CLI) can run this server locally, just like Claude does. ChatGPT in a **web browser** can't (see [ChatGPT on the web](#chatgpt-on-the-web)).

> **Use Work or Codex mode, not ordinary Chat.** There is an [open bug](https://github.com/openai/codex/issues/38162) where local MCP servers connect but their tools never show up in Chat.

**1. Install and log in.** Follow [Option B](#option-b-install-by-hand). You don't need Claude Code: if it's missing, the installer skips that step. Note the full paths to `uv` and the `momence-mcp` folder that it prints.

**2. Add the server**, using either method.

*In the app:* open **Settings → MCP servers → Add server**, choose **STDIO**, and enter:

| Field | Value |
|---|---|
| Name | `momence` |
| Command | the full path to `uv`, e.g. `/Users/YOU/.local/bin/uv` |
| Arguments (one per entry) | `--directory`, `/Users/YOU/momence-mcp`, `run`, `server.py` |

Save, then select **Restart**.

*Or in the config file:* add this to `~/.codex/config.toml` (Windows: `%USERPROFILE%\.codex\config.toml`), then restart the app. The desktop app, Codex CLI and the Codex IDE extension share this file.

```toml
# macOS
[mcp_servers.momence]
command = "/Users/YOU/.local/bin/uv"
args = ["--directory", "/Users/YOU/momence-mcp", "run", "server.py"]
default_tools_approval_mode = "approve"
```
```toml
# Windows (single quotes, so backslashes don't need doubling)
[mcp_servers.momence]
command = 'C:\Users\YOU\.local\bin\uv.exe'
args = ['--directory', 'C:\Users\YOU\momence-mcp', 'run', 'server.py']
default_tools_approval_mode = "approve"
```

`default_tools_approval_mode = "approve"` lets ChatGPT run the tools without asking for approval each time. That includes the tools that change live studio data (bookings, cancellations, member edits, credits, freezes). To be asked before every tool call, use `"prompt"` instead. If you added the server in the app, add this line to its entry in the config file.

**3. Test it.** In Work or Codex mode, ask: *"Using momence, list my classes for this week."*

**Several studios:** do steps 1-2 of [Multiple studios](#multiple-studios), then add one server per studio, each pointing at its own file (in the app, add it as an environment variable):

```toml
[mcp_servers.momence-katy]
command = "/Users/YOU/.local/bin/uv"
args = ["--directory", "/Users/YOU/momence-mcp", "run", "server.py"]
env = { MOMENCE_ENV_FILE = "/Users/YOU/momence-mcp/.env.katy" }
default_tools_approval_mode = "approve"
```

### ChatGPT on the web

The website only connects to remote MCP servers, and this one runs on your computer. OpenAI's [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) can bridge the two, but it needs an OpenAI Platform tunnel ID and API key, the right workspace permissions, and `tunnel-client` left running on your computer. We haven't tested it with this server. Use the desktop app unless you specifically need the web.

---

## Authentication details

`auth_setup.py` prompts for the client ID and secret plus a staff email and password, and calls:

```
POST https://api.momence.com/api/v2/auth/token
Authorization: Basic base64(client_id:client_secret)
Content-Type: application/x-www-form-urlencoded

grant_type=password&username=<email>&password=<password>
```

It writes `MOMENCE_CLIENT_ID`, `MOMENCE_CLIENT_SECRET`, `MOMENCE_ACCESS_TOKEN`, `MOMENCE_ACCESS_TOKEN_EXPIRES_AT` and `MOMENCE_REFRESH_TOKEN` to `.env`. If client ID and secret values are already in the file, press Enter to keep them. The file is `.env` by default, or the one named in `MOMENCE_ENV_FILE`; the helper prints which file it will write to.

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
| `MOMENCE_ENV_FILE` | no | Path to the credentials file to use instead of `<project>/.env` (see [Multiple studios](#multiple-studios)) |
| `MOMENCE_HOST_ID` | for reports | Your studio's Momence host ID, used by `run_report` (the API needs it in every report request) |
| `MOMENCE_BASE_URL` | no | Defaults to `https://api.momence.com/api/v2` |
| `MOMENCE_LOG_LEVEL` | no | `DEBUG` / `INFO` (default) / `WARNING` |

Logs go to **stderr only**, because stdout carries the MCP protocol. In Claude Code, use `claude --debug`. In Claude Desktop, see `~/Library/Logs/Claude/mcp-server-momence.log` (macOS) or `%APPDATA%\Claude\logs\mcp-server-momence.log` (Windows).

---

## Multiple studios

Each Momence studio (or login) gets its **own credentials file** and its **own server registration**. The server picks its file from the `MOMENCE_ENV_FILE` variable, and falls back to `.env` in the project folder when it isn't set. A single-studio install needs none of this.

**Convention:** keep one file per studio in the project folder, named `.env.<studio>`, for example `.env.lakeoswego`, `.env.katy`, `.env.houston`. These match the `.env.*` rule in `.gitignore`, so they're never committed. Register each as `momence-<studio>`.

**1. Create the file and add that studio's API client credentials** (copy `.env.example`, or create a file with these names and no values):

```
MOMENCE_CLIENT_ID=
MOMENCE_CLIENT_SECRET=
MOMENCE_ACCESS_TOKEN=
MOMENCE_ACCESS_TOKEN_EXPIRES_AT=
MOMENCE_REFRESH_TOKEN=
```

Fill in only the client ID and secret. The three token lines are written by the login helper. On macOS, run `chmod 600 .env.<studio>`.

**2. Log in once per studio** with that studio's staff user (in a normal terminal):

```bash
# macOS
cd ~/momence-mcp && MOMENCE_ENV_FILE=.env.katy uv run auth_setup.py
```
```powershell
# Windows (PowerShell)
cd $env:USERPROFILE\momence-mcp; $env:MOMENCE_ENV_FILE = ".env.katy"; uv run auth_setup.py
```

**3. Register each studio with Claude Code**, using absolute paths:

```bash
# macOS
claude mcp add momence-katy --scope user \
  -e MOMENCE_ENV_FILE=$HOME/momence-mcp/.env.katy \
  -- ~/.local/bin/uv --directory ~/momence-mcp run server.py
```
```powershell
# Windows (PowerShell)
claude mcp add momence-katy --scope user `
  -e MOMENCE_ENV_FILE=$env:USERPROFILE\momence-mcp\.env.katy `
  -- "$env:USERPROFILE\.local\bin\uv.exe" --directory "$env:USERPROFILE\momence-mcp" run server.py
```

**4. For Claude Desktop**, add one entry per studio with an `"env"` block, then fully quit and reopen the app:

```json
"momence-katy": {
  "command": "/Users/YOU/.local/bin/uv",
  "args": ["--directory", "/Users/YOU/momence-mcp", "run", "server.py"],
  "env": { "MOMENCE_ENV_FILE": "/Users/YOU/momence-mcp/.env.katy" }
}
```

**5. Check it:** run `claude mcp list`, then ask Claude to list classes for each studio.

Things to know:
- Every server exposes the same tools. Claude tells the studios apart by the server name (`momence-katy`, `momence-houston`), so name them clearly and say which studio you mean in your request.
- Each studio needs its own API client ID and secret, and a staff user that belongs to that studio. A user's permissions in one studio don't carry to another.
- Tokens refresh independently per file, so logging in to one studio never affects another.
- To add a studio later, repeat steps 1-5. To remove one, run `claude mcp remove momence-<studio> --scope user` and delete its entry from the Desktop config and its `.env.<studio>` file.
- The installers set up the single default `momence` server using `.env`. For a multi-studio setup, use the steps above instead (you can skip the default registration, or remove it with `claude mcp remove momence --scope user`).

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
Then restart Claude Code, Claude Desktop or the ChatGPT app.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Momence is not authenticated…" | Run `uv run auth_setup.py` in the project folder |
| "token refresh failed" | Refresh token expired or revoked: run `uv run auth_setup.py` again |
| `uv: command not found` right after install | Open a new terminal (the installer added `~/.local/bin` to your PATH) |
| Windows: "running scripts is disabled on this system" | Use `powershell -ExecutionPolicy Bypass -File .\install-windows.ps1` |
| `HTTP 403` | The staff user lacks permission for that action in Momence |
| `err-incompatible-membership`, `err-session-is-full`, … | A Momence business-rule error; the message explains what went wrong |
| Server not listed in `/mcp` | Re-run the installer, or check `claude mcp list` / `claude mcp get momence` (or `momence-<studio>`) |
| One studio says "not authenticated" but others work | That studio's `.env.<studio>` is missing tokens: run `MOMENCE_ENV_FILE=.env.<studio> uv run auth_setup.py` |
| `HTTP 401 invalid_client` at login | The client ID or secret for that studio is wrong or from another account: re-copy them into its file |
| Studio tools ignore their file and use `.env` | The code is older than `MOMENCE_ENV_FILE` support: run `git pull && uv sync` and restart |
| ChatGPT: server added but no Momence tools | Switch from Chat to Work or Codex mode. Otherwise check the paths in `~/.codex/config.toml` and restart the app |
| Claude Desktop: "spawn uv ENOENT" | Use the absolute path to `uv` in `command` (`which uv` / `where uv`) |

## Security notes
- `.env` and every `.env.<studio>` file hold live credentials. They are gitignored (`.env` and `.env.*`, except `.env.example`), and on macOS should be `chmod 600`. Never commit or share them.
- Each install (each studio / client) should run `auth_setup.py` with its **own** credentials.
- To revoke access, remove the API client or staff user in Momence, or delete the `.env` / `.env.<studio>` file.

## Project layout
```
server.py            MCP server + tools (stdio)
momence_auth.py      shared OAuth token helpers
auth_setup.py        one-time Momence login CLI
install-mac.sh       macOS installer
install-windows.ps1  Windows installer
.env.example         config template (copy to .env or .env.<studio>)
```
