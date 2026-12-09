#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Configuration,
    [Parameter(Mandatory)][string]$DeviceProfile
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

try {
    $catalog = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot '../docs/stage1-test-catalog.json') | ConvertFrom-Json
    if ($DeviceProfile -cnotin @($catalog.testProfiles | Where-Object kind -eq 'physical-device' | Select-Object -ExpandProperty id)) {
        throw 'Unknown physical profile.'
    }
    $localProfile = Get-Content -Raw -LiteralPath $Configuration | ConvertFrom-Json
    if (($localProfile.schemaVersion -isnot [int] -and $localProfile.schemaVersion -isnot [long]) -or $localProfile.schemaVersion -ne 1) { throw 'Unsupported test profile schema.' }
    $selection = $localProfile.profiles.PSObject.Properties[$DeviceProfile].Value
    if ($selection.expectedModel -isnot [string] -or [string]::IsNullOrWhiteSpace($selection.expectedModel)) {
        throw 'Expected device model is required.'
    }
    $serial = if ($selection.PSObject.Properties['adbSerial']) { $selection.adbSerial } else { '' }
    $target = if ($selection.PSObject.Properties['transportTarget']) { $selection.transportTarget } else { '' }
    if ($serial -isnot [string] -or ($serial -and $serial -notmatch '^[a-zA-Z0-9_.:%\[\]-]{1,128}$')) {
        throw 'Invalid ADB selector.'
    }
    if ($target -isnot [string] -or ($target -and
            ($target -notmatch '^\d{1,3}(?:\.\d{1,3}){3}$' -or @($target.Split('.') | Where-Object { [int]$_ -gt 255 }).Count))) {
        throw 'Invalid fixture address.'
    }
    [pscustomobject]@{ Model = $selection.expectedModel; Serial = $serial; Target = $target }
} catch {
    throw 'Не удалось прочитать разрешённый локальный профиль физического тестирования.'
}
