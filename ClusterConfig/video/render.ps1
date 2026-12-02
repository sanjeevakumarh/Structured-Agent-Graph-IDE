[CmdletBinding()]
param(
    [Parameter(Mandatory, Position=0)][string]$Folder,
    [string]$Node,
    [switch]$Preview
)
$entry = Join-Path $PSScriptRoot 'project.py'
$arguments = @($entry, $Folder)
if ($Node) { $arguments += @('--node', $Node) }
if ($Preview) { $arguments += '--preview' }
if (Get-Command python -ErrorAction SilentlyContinue) {
    & python -c 'import yaml,sys; assert sys.version_info >= (3,9)' 2>$null
    if ($LASTEXITCODE -eq 0) { & python @arguments; exit $LASTEXITCODE }
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv run --offline --no-project --python 3.12 --with pyyaml==6.0.3 python @arguments
    exit $LASTEXITCODE
}
throw 'Use the Python + PyYAML or uv environment used by cluster-mode.ps1.'
