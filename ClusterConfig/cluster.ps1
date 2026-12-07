# Manage the same ClusterConfig checkout on all nodes using passwordless SSH.
# Usage: .\cluster.ps1 health | validate | setup | benchmark | calibrate
# Local settings: config/cluster.local.json (Git-ignored).
# Copy config/cluster.example.json to that path and set SSH targets and checkout path.
# SSH targets may be configured SSH aliases or user@host; no credentials in Git.
param(
    [Parameter(Position=0)]
    [ValidateSet('health','validate','setup','benchmark','calibrate','SmokeTest','mode','render')]
    [string]$Action = 'health',
    [Parameter(Position=1)][Alias('Mode')][string]$Value,
    [switch]$DryRun,
    [switch]$Yes,
    [switch]$SyncCatalog,
    [switch]$Pull,
    [Alias('Node')][string]$OnlyNode
)
if (($SyncCatalog -or $Pull) -and $Action -ne 'setup') { throw '-SyncCatalog and -Pull apply to setup.' }
if ($Action -in @('mode','SmokeTest','validate','benchmark','calibrate')) {
    $entry = Join-Path $PSScriptRoot 'common/modes.py'
    $arguments = @($entry, 'cluster', '--parallel')
    if ($Action -ne 'mode') {
        if (-not $Value -or $Value -eq 'status') { throw "$Action requires a mode." }
        $suite = if ($Action -in @('SmokeTest','validate')) { 'smoketest' } else { 'calibrate' }
        $arguments += @('--suite', $suite)
    }
    if ($Value -and $Value -ne 'status') { $arguments += @('--profile', $Value) }
    if ($DryRun) { $arguments += '--dry-run' }
} elseif ($Action -eq 'render') {
    if (-not $Value) { throw 'render requires a project folder.' }
    $entry = Join-Path $PSScriptRoot 'video/project.py'
    $arguments = @($entry, $Value)
    if ($DryRun) { $arguments += '--preview' }
} else {
    if ($Value -or $DryRun) { throw 'Mode and -DryRun apply to mode switches, render previews, and test suites.' }
    $entry = Join-Path $PSScriptRoot 'common/cluster_admin.py'
    $arguments = @($entry, $Action)
    if ($Yes) { $arguments += '--yes' }
    if ($SyncCatalog) { $arguments += '--sync-catalog' }
    if ($Pull) { $arguments += '--pull' }
}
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
