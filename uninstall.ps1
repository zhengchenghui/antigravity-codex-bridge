param(
    [switch]$PurgeData
)

$ErrorActionPreference = "Stop"
$PluginDest = Join-Path $HOME ".gemini\config\plugins\codex-bridge"

if (Test-Path $PluginDest) {
    Remove-Item -Path $PluginDest -Recurse -Force
    Write-Host "Removed Antigravity plugin directory: $PluginDest" -ForegroundColor Yellow
} else {
    Write-Host "Plugin directory not found (already uninstalled): $PluginDest"
}

if ($PurgeData) {
    $DataDir = Join-Path $env:LOCALAPPDATA "antigravity-codex-bridge"
    if (Test-Path $DataDir) {
        Remove-Item -Path $DataDir -Recurse -Force
        Write-Host "Removed local runtime data & backups: $DataDir" -ForegroundColor Yellow
    }
} else {
    Write-Host "Kept runtime history & backups under %LOCALAPPDATA%\antigravity-codex-bridge (pass -PurgeData to delete)."
}
