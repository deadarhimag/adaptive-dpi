param(
    [Parameter(Mandatory = $true)][string]$KotlinLib,
    [Parameter(Mandatory = $true)][string]$OutputDir
)

$ErrorActionPreference = 'Stop'
$java = (Get-Command java -CommandType Application | Select-Object -First 1).Source
$jarNames = @(
    'kotlin-compiler-embeddable-2.3.21.jar',
    'kotlin-stdlib-2.3.21.jar',
    'kotlin-script-runtime-2.3.21.jar',
    'kotlin-reflect-2.3.21.jar',
    'kotlinx-coroutines-core-jvm-1.10.2.jar',
    'annotations-24.0.1.jar'
)
$jars = $jarNames | ForEach-Object { (Resolve-Path -LiteralPath (Join-Path $KotlinLib $_)).Path }
$compilerClassPath = $jars -join [IO.Path]::PathSeparator
$stdlib = $jars[1]
$source = Join-Path $PSScriptRoot 'BudgetWindow.kt'
$control = Join-Path $PSScriptRoot 'BudgetWindowControl.kt'
New-Item -ItemType Directory -Path $OutputDir | Out-Null
$out = (Resolve-Path -LiteralPath $OutputDir).Path

Get-FileHash -Algorithm SHA256 -LiteralPath (@($java, $source, $control, $PSCommandPath) + $jars) |
    ForEach-Object { "$($_.Hash.ToLowerInvariant())  $([IO.Path]::GetFileName($_.Path))" } |
    Set-Content -Encoding ascii -LiteralPath (Join-Path $out 'inputs.sha256')

function Invoke-Logged([string]$name, [string[]]$arguments) {
    $stdout = Join-Path $out "$name.stdout.log"
    $stderr = Join-Path $out "$name.stderr.log"
    & $java @arguments 1> $stdout 2> $stderr
    $code = $LASTEXITCODE
    "$name exit=$code" | Add-Content -Encoding ascii -LiteralPath (Join-Path $out 'exits.log')
    return $code
}

if ((Invoke-Logged 'java' @('-version')) -ne 0) { throw 'Java version check failed' }
if ((Invoke-Logged 'kotlin' @('-cp', $compilerClassPath, 'org.jetbrains.kotlin.cli.jvm.K2JVMCompiler', '-version')) -ne 0) {
    throw 'Kotlin version check failed'
}

function Test-Source([string]$name, [string]$candidate, [string]$expectedFailure) {
    $classes = Join-Path $out "$name-classes"
    $compileArgs = @(
        '-cp', $compilerClassPath, 'org.jetbrains.kotlin.cli.jvm.K2JVMCompiler',
        '-no-stdlib', '-no-reflect', '-classpath', $stdlib,
        '-jvm-target', '17', '-d', $classes, $candidate, $control
    )
    if ((Invoke-Logged "$name-compile" $compileArgs) -ne 0) { throw "$name compilation failed" }
    $runtimeClassPath = @($classes, $stdlib) -join [IO.Path]::PathSeparator
    $exitCode = Invoke-Logged "$name-run" @('-cp', $runtimeClassPath, 'research.budget.BudgetWindowControlKt')
    if ($expectedFailure) {
        $errorOutput = Get-Content -Raw -LiteralPath (Join-Path $out "$name-run.stderr.log")
        if ($exitCode -ne 1 -or -not $errorOutput.Contains("IllegalStateException: $expectedFailure")) {
            throw "$name did not fail at the expected assertion"
        }
    } elseif ($exitCode -ne 0) {
        throw "$name control failed"
    }
}

function Test-Mutation([string]$name, [string]$before, [string]$after, [string]$assertion) {
    $candidate = Join-Path $out "$name.kt"
    $original = [IO.File]::ReadAllText($source)
    if ([regex]::Matches($original, [regex]::Escape($before)).Count -ne 1) {
        throw "$name expected exactly one matching line"
    }
    [IO.File]::WriteAllText($candidate, $original.Replace($before, $after))
    Test-Source $name $candidate $assertion
}

Test-Source 'candidate' $source ''
Test-Mutation 'drop-future' 'if (charge.atEpochMs > nowEpochMs) 0L' 'if (charge.atEpochMs > nowEpochMs) return@mapNotNull null' 'P10-ROLLBACK: future charge lost'
Test-Mutation 'late-expiry' 'sinceRestoreMs < charge.remainingAtRestoreMs' 'sinceRestoreMs <= charge.remainingAtRestoreMs' 'P10-BOUNDARY: expired charge retained'
Get-Content -LiteralPath (Join-Path $out 'candidate-run.stdout.log'), (Join-Path $out 'exits.log')
