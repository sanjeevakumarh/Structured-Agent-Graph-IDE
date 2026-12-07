[CmdletBinding()]
param(
    [Parameter(Mandatory, Position=0)][string]$Folder,
    [string]$Node,
    [switch]$Preview
)
& (Join-Path $PSScriptRoot '../cluster.ps1') render $Folder -OnlyNode $Node -DryRun:$Preview
exit $LASTEXITCODE
