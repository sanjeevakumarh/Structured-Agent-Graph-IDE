# Run from Windows PowerShell or pwsh, without Bash or WSL.
[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [string]$Mode = 'status',
    [ValidateSet('smoketest','calibrate')][string]$Suite,
    [Alias('dry-run','-dry-run')][switch]$DryRun,
    [Alias('-node')][string]$Node
)
$action = if ($Suite) { $Suite } else { 'mode' }
& (Join-Path $PSScriptRoot 'cluster.ps1') $action $Mode -OnlyNode $Node -DryRun:$DryRun
exit $LASTEXITCODE
