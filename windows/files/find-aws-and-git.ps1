# Print two lines: the AWS CLI's version and Git's folder. A missing one is none.

# This session started before the installers changed PATH, so read the stored one again.
$stored = [Environment]::GetEnvironmentVariable('Path', 'Machine')
if ($stored) { $env:PATH = $stored }

$version = 'none'
if (Get-Command aws -ErrorAction SilentlyContinue) {
    if ("$(aws --version 2>&1)" -match 'aws-cli/([0-9.]+)') { $version = $Matches[1] }
}

# git.exe can be in cmd, bin or mingw64\bin, so go up to the folder that has Git Bash.
$folder = 'none'
$git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($git) {
    $parent = Split-Path -Parent $git.Source
    while ($parent -and -not (Test-Path -LiteralPath (Join-Path $parent 'bin/bash.exe'))) {
        $parent = Split-Path -Parent $parent
    }
    if ($parent) { $folder = $parent }
}

$version
$folder
