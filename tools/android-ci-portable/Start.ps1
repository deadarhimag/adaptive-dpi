#requires -Version 5.1
param(
    [string] $Python = $env:ADPI_PYTHON,
    [string] $Repo = $env:ADPI_REPO,
    [string] $Jdk = $env:ADPI_JDK,
    [string] $Sdk = $env:ANDROID_HOME,
    [ValidateSet('host','dev','both')] [string] $Profile = 'host'
)
$ErrorActionPreference = 'Stop'
if (-not $Python) {
    $choices = @(Get-Command -Name python.exe,python3.exe -CommandType Application -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch '\\WindowsApps\\' })
    if ($choices.Count -eq 0) { throw 'Set -Python to the path of a real Python 3.11+ executable.' }
    $Python = $choices[0].Source
}
& $Python -I -B -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)"
if ($LASTEXITCODE -ne 0) { throw 'Python 3.11+ required.' }
& $Python -B -X utf8 (Join-Path $PSScriptRoot 'selftest.py')
if ($LASTEXITCODE -ne 0) { throw 'Self-test failed.' }
$checks = @('doctor','--profile',$Profile,'--strict')
if ($Repo) { $checks += @('--repo',$Repo) }
if ($Jdk) { $checks += @('--jdk',$Jdk) }
if ($Sdk) { $checks += @('--sdk',$Sdk) }
& $Python -I -B -X utf8 (Join-Path $PSScriptRoot 'portable.py') @checks
if ($LASTEXITCODE -eq 2) { throw 'Review differences against baseline.json.' }
if ($LASTEXITCODE -ne 0) { throw 'Environment check failed.' }
