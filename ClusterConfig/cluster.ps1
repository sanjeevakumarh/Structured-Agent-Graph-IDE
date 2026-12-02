# Manage the same ClusterConfig checkout on all nodes using passwordless SSH.
# Usage: .\cluster.ps1 health | validate | setup | benchmark | calibrate
# Local settings: config/cluster.local.json (Git-ignored).
# Copy config/cluster.example.json to that path and set SSH targets and checkout path.
# SSH targets may be configured SSH aliases or user@host; no credentials in Git.
param(
    [Parameter(Position=0)]
    [ValidateSet('health','validate','setup','benchmark','calibrate','SmokeTest')]
    [string]$Action = 'health',
    [Parameter(Position=1)][string]$Mode,
    [switch]$DryRun,
    [switch]$Yes,
    [switch]$SyncCatalog,
    [string]$OnlyNode
)
if ($SyncCatalog -and $Action -ne 'setup') { throw '-SyncCatalog requires setup.' }
if ($Action -in @('SmokeTest','validate','benchmark','calibrate')) {
    if (-not $Mode) { throw "$Action requires a mode. Example: .\cluster.ps1 $Action general" }
    $Suite = if ($Action -in @('SmokeTest','validate')) { 'smoketest' } else { 'calibrate' }
    & (Join-Path $PSScriptRoot 'cluster-mode.ps1') -Mode $Mode -Suite $Suite -Node $OnlyNode -DryRun:$DryRun
    exit $LASTEXITCODE
}
if ($Mode -or $DryRun) { throw 'Mode and -DryRun apply to test suites.' }
$entry = Join-Path $PSScriptRoot 'common/cluster_admin.py'
$arguments = @($entry, $Action)
if ($Yes) { $arguments += '--yes' }
if ($SyncCatalog) { $arguments += '--sync-catalog' }
if ($OnlyNode) { $arguments += @('--node', $OnlyNode) }
if (Get-Command python -ErrorAction SilentlyContinue) {
    & python -c 'import yaml,sys; assert sys.version_info >= (3,9)' 2>$null
    if ($LASTEXITCODE -eq 0) { & python @arguments; exit $LASTEXITCODE }
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv run --offline --no-project --python 3.12 --with pyyaml==6.0.3 python @arguments
    exit $LASTEXITCODE
}
throw 'Install Python with PyYAML or prepare the uv Python 3.12 + PyYAML environment.'
