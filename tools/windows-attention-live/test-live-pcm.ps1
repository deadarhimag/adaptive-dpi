$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'Attention.exe'
$attention = [Reflection.Assembly]::LoadFile($exe).GetType('Attention', $true)
$flags = [Reflection.BindingFlags]'Static,NonPublic'
$wave = $attention.GetMethod('Wave', $flags)
$cycleMs = $attention.GetField('LiveCycleMs', $flags).GetRawConstantValue()
if ($cycleMs -ne 2400) { throw 'Loop does not use a whole accepted cycle' }
$acceptedHashes = @{
    55000 = '93a7bdd94bddcfbeffc6ba1a68abbc7bce07644c1defd565ee8c919344792836'
    3500 = '1bd91ea0b531445358a87f70a545c3ddbc5de6e2223c8d5839eb6a257add1bff'
}
foreach ($ms in 55000,3500) {
    $wav = $wave.Invoke($null, @([int]$ms))
    $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($wav)).ToLowerInvariant()
    if ($hash -ne $acceptedHashes[$ms]) { throw "Accepted PCM changed: $ms ms" }
    "PASS finite_pcm_ms=$ms byte_identical=True"
}
$loop = $wave.Invoke($null, @([int]$cycleMs))
$frames = 52920
if ($loop.Length -ne (44 + 2 * $frames) -or [BitConverter]::ToInt32($loop,40) -ne (2 * $frames)) {
    throw 'Wrong live WAV length'
}
for ($index = 44; $index -lt $loop.Length; $index++) {
    if ($loop[$index] -ne $wav[$index]) { throw 'Live PCM differs from the accepted first cycle' }
}
if ([BitConverter]::ToInt16($loop,44) -ne 0 -or [BitConverter]::ToInt16($loop,$loop.Length - 2) -ne 0) {
    throw 'Loop boundary is not zero'
}
"PASS live_cycle_ms=$cycleMs frames=$frames first_cycle_byte_identical=True seam_zero=True"
