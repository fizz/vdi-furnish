# Print present, absent or unfinished for one program.
param(
    [Parameter(Mandatory)] [string] $Path,
    [string] $Command,
    [string] $Unfinished
)

# This session started before the installer changed PATH, so read the stored one again.
$stored = [Environment]::GetEnvironmentVariable('Path', 'Machine')
if ($stored) { $env:Path = $stored }

if ($Unfinished -and (Test-Path -LiteralPath $Unfinished)) { 'unfinished' }
elseif (Test-Path -LiteralPath $Path) { 'present' }
elseif ($Command -and (Get-Command $Command -ErrorAction SilentlyContinue)) { 'present' }
else { 'absent' }
