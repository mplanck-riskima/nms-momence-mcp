# One-shot installer for the Momence MCP server on Windows.
#   1. installs uv (if missing)
#   2. installs Python deps
#   3. runs the Momence login helper (if no tokens yet and the console is interactive)
#   4. registers the server with Claude Code (user scope)
#   5. prints the Claude Desktop and ChatGPT config snippets
#
# Run from the project folder:
#   powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
# Add -SkipAuth to skip the interactive Momence login (e.g. when run by Claude Code).
param([switch]$SkipAuth)

$ErrorActionPreference = 'Stop'
$Dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Dir
Write-Host "==> Momence MCP installer ($Dir)"

# 1. uv ----------------------------------------------------------------------
$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uvCmd) {
    Write-Host "==> Installing uv (Astral)..."
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    $uvCmd = Get-Command uv -ErrorAction Stop
}
$UV = $uvCmd.Source
Write-Host "==> Using uv at $UV"

# 2. deps ----------------------------------------------------------------------
& $UV sync
if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
& $UV run python -c "import server"
if ($LASTEXITCODE -ne 0) { throw "Server import check failed" }
Write-Host "==> Server imports OK"

# 3. auth ----------------------------------------------------------------------
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$hasToken = Select-String -Path .env -Pattern '^MOMENCE_REFRESH_TOKEN=.+' -Quiet
$interactive = -not [Console]::IsInputRedirected
if ($hasToken) {
    Write-Host "==> Momence tokens already present in .env (re-run 'uv run auth_setup.py' to change login)"
} elseif ($SkipAuth -or -not $interactive) {
    Write-Host "!!  Momence login still needed. In a terminal, run:"
    Write-Host "    cd `"$Dir`"; uv run auth_setup.py"
} else {
    Write-Host "==> No Momence tokens yet - starting login helper"
    & $UV run auth_setup.py
}

# 4. Claude Code -----------------------------------------------------------------
if (Get-Command claude -ErrorAction SilentlyContinue) {
    Write-Host "==> Registering 'momence' with Claude Code (user scope)"
    & claude mcp remove momence --scope user *> $null
    & claude mcp add momence --scope user -- $UV --directory $Dir run server.py
    & claude mcp get momence
} else {
    Write-Host "!!  'claude' CLI not found - skipping. For Claude Code, install it, then run:"
    Write-Host "    claude mcp add momence --scope user -- `"$UV`" --directory `"$Dir`" run server.py"
}

# 5. Claude Desktop snippet ----------------------------------------------------------
$snippet = [ordered]@{ mcpServers = [ordered]@{ momence = [ordered]@{
    command = $UV; args = @('--directory', $Dir, 'run', 'server.py') } } } | ConvertTo-Json -Depth 5
Write-Host ""
Write-Host "==> Optional: Claude Desktop"
Write-Host "Add this to %APPDATA%\Claude\claude_desktop_config.json (merge into an existing"
Write-Host "`"mcpServers`" block if present), then fully quit and restart Claude Desktop:"
Write-Host ""
Write-Host $snippet
Write-Host ""
Write-Host "==> Optional: ChatGPT desktop app / Codex"
Write-Host "Add this to %USERPROFILE%\.codex\config.toml, restart the app, and use Work or Codex mode:"
Write-Host ""
Write-Host "[mcp_servers.momence]"
Write-Host "command = '$UV'"
Write-Host "args = ['--directory', '$Dir', 'run', 'server.py']"
Write-Host "default_tools_approval_mode = `"approve`""
Write-Host ""
Write-Host "Done. In Claude Code, try: `"List my Momence classes for tomorrow`"."
