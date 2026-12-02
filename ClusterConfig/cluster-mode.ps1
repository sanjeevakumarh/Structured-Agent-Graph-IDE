# Run from Windows PowerShell or pwsh, without Bash or WSL.
[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [string]$Mode = 'status',
    [ValidateSet('smoketest','calibrate')][string]$Suite,
    [Alias('dry-run','-dry-run')][switch]$DryRun,
    [Alias('-node')][string]$Node
)
$entry = Join-Path $PSScriptRoot 'common/modes.py'
$arguments = @($entry, 'cluster', '--parallel')
if ($Mode -ne 'status') { $arguments += @('--profile', $Mode) }
if ($Suite) { $arguments += @('--suite', $Suite.ToLowerInvariant()) }
if ($Node) { $arguments += @('--node', $Node) }
if ($DryRun) { $arguments += '--dry-run' }
if (Get-Command python -ErrorAction SilentlyContinue) {
    & python -c 'import yaml,sys; assert sys.version_info >= (3,9)' 2>$null
    if ($LASTEXITCODE -eq 0) { & python @arguments; exit $LASTEXITCODE }
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv run --offline --no-project --python 3.12 --with pyyaml==6.0.3 python @arguments
    exit $LASTEXITCODE
}
throw 'Install Python with PyYAML or prepare the uv Python 3.12 + PyYAML environment.'
