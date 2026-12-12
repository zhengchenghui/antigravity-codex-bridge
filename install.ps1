$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvDir  = Join-Path $RepoRoot ".venv"
$VenvPy   = Join-Path $VenvDir "Scripts\python.exe"

Write-Host "==> [1/3] Preparing Python virtual environment..." -ForegroundColor Cyan
if (-not (Test-Path $VenvPy)) {
    $PyCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $PyCmd) {
        throw "Python 3.11+ was not found in PATH. Please install Python 3.11+ first."
    }
    & $PyCmd.Source -m venv $VenvDir
}

Write-Host "==> [2/3] Installing antigravity-codex-bridge package..." -ForegroundColor Cyan
& $VenvPy -m pip install --upgrade pip --quiet
& $VenvPy -m pip install -e $RepoRoot --quiet

Write-Host "==> [3/3] Installing Codex Bridge plugin into Antigravity..." -ForegroundColor Cyan
$PluginDest = Join-Path $HOME ".gemini\config\plugins\codex-bridge"
New-Item -ItemType Directory -Force -Path $PluginDest | Out-Null

$PluginSrc = Join-Path $RepoRoot "plugin"
Copy-Item -Path (Join-Path $PluginSrc "*") -Destination $PluginDest -Recurse -Force
Copy-Item -Path (Join-Path $RepoRoot "README.md") -Destination (Join-Path $PluginDest "README.md") -Force

$McpConfig = @{
    mcpServers = @{
        "codex-bridge" = @{
            command = $VenvPy
            args    = @("-m", "ag_codex_bridge.server")
            env     = @{
                PYTHONUTF8       = "1"
                PYTHONIOENCODING = "utf-8"
            }
        }
    }
}
$McpJsonPath = Join-Path $PluginDest "mcp_config.json"
$McpConfig | ConvertTo-Json -Depth 6 | Set-Content -Path $McpJsonPath -Encoding UTF8

Write-Host ""
Write-Host "Codex Bridge v2.0.0 installed successfully!" -ForegroundColor Green
Write-Host "Plugin location : $PluginDest"
Write-Host "Next step       : Open Antigravity -> Plugins -> ensure 'Codex Bridge' is enabled."
