param([switch]$DesktopAudio)

$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'Attention.exe'
$silentNonce = [Guid]::NewGuid().ToString('N')
function Invoke-Probe([string]$Argument) {
    $spec = [Diagnostics.ProcessStartInfo]::new($exe)
    $spec.UseShellExecute = $false
    $spec.Environment['ATTENTION_SILENT_TEST'] = $silentNonce
    $spec.Environment['ATTENTION_TEST_VISIBLE'] = '0'
    $spec.CreateNoWindow = $true
    $spec.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
    $spec.ArgumentList.Add($Argument)
    $worker = $null
    try {
        $worker = [Diagnostics.Process]::Start($spec)
        if (!$worker.WaitForExit(12000)) {
            $worker.Kill()
            return 1
        }
        $worker.ExitCode
    } catch {
        return 1
    } finally {
        if ($null -ne $worker) { $worker.Dispose() }
    }
}
$stateResult = Invoke-Probe '--probe-state'
$results = [ordered]@{ stateDirectoryAccessExit = $stateResult }
$failed = $stateResult -ne 0
if ($DesktopAudio) {
    $desktopResult = Invoke-Probe '--test-desktop-audio'
    $results['hiddenWindowWavLoadAndMapperExit'] = $desktopResult
    $failed = $failed -or ($desktopResult -ne 0)
}
$results | ConvertTo-Json
if ($failed) { exit 1 }
