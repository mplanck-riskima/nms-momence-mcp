#!/usr/bin/env bash
# One-shot installer for the Momence MCP server on macOS.
#   1. installs uv (if missing)
#   2. installs Python deps
#   3. runs the Momence login helper (if no tokens yet)
#   4. registers the server with Claude Code (user scope)
#   5. prints the Claude Desktop and ChatGPT config snippets
#
# Usage:  ./install-mac.sh              (interactive)
#         ./install-mac.sh --skip-auth  (skip Momence login, e.g. when run by Claude Code)
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "==> Momence MCP installer ($DIR)"

# 1. uv --------------------------------------------------------------------
if ! command -v uv >/dev/null 2>&1; then
  echo "==> Installing uv (Astral)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
UV="$(command -v uv)"
echo "==> Using uv at $UV"

# 2. deps ------------------------------------------------------------------
"$UV" sync
"$UV" run python -c "import server" && echo "==> Server imports OK"

# 3. auth ------------------------------------------------------------------
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
fi
if grep -qE '^MOMENCE_REFRESH_TOKEN=.+' .env; then
  echo "==> Momence tokens already present in .env (re-run 'uv run auth_setup.py' to change login)"
elif [ "${1:-}" = "--skip-auth" ] || [ ! -t 0 ]; then
  echo "!!  Momence login still needed. In a terminal, run:"
  echo "    cd \"$DIR\" && uv run auth_setup.py"
else
  echo "==> No Momence tokens yet - starting login helper"
  "$UV" run auth_setup.py
fi

# 4. Claude Code -------------------------------------------------------------
if command -v claude >/dev/null 2>&1; then
  echo "==> Registering 'momence' with Claude Code (user scope)"
  claude mcp remove momence --scope user >/dev/null 2>&1 || true
  claude mcp add momence --scope user -- "$UV" --directory "$DIR" run server.py
  claude mcp list | grep -i momence || true
else
  echo "!!  'claude' CLI not found - skipping. For Claude Code, install it, then run:"
  echo "    claude mcp add momence --scope user -- \"$UV\" --directory \"$DIR\" run server.py"
fi

# 5. Claude Desktop snippet ------------------------------------------------------
cat <<EOF

==> Optional: Claude Desktop
Add this to ~/Library/Application Support/Claude/claude_desktop_config.json
(merge into an existing "mcpServers" block if you have one), then restart Claude Desktop:

{
  "mcpServers": {
    "momence": {
      "command": "$UV",
      "args": ["--directory", "$DIR", "run", "server.py"]
    }
  }
}

==> Optional: ChatGPT desktop app / Codex
Add this to ~/.codex/config.toml, restart the app, and use Work or Codex mode:

[mcp_servers.momence]
command = "$UV"
args = ["--directory", "$DIR", "run", "server.py"]
default_tools_approval_mode = "approve"

Done. In Claude Code, try: "List my Momence classes for tomorrow".
EOF
