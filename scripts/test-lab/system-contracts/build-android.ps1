param(
    [Parameter(Mandatory)][string]$Sdk,
    [Parameter(Mandatory)][string]$Output
)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $Output) { throw 'Output must be a new directory' }
$Output = [System.IO.Path]::GetFullPath($Output)
New-Item -ItemType Directory -Path $Output, "$Output/classes", "$Output/dex" | Out-Null
$platform = Join-Path $Sdk 'platforms/android-34/android.jar'
$tools = Join-Path $Sdk 'build-tools/34.0.0'
if (-not (Test-Path -LiteralPath $platform -PathType Leaf)) { throw 'Android 34 SDK is required' }

function Invoke-Step([string]$Tool, [string[]]$Arguments) {
    & $Tool @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$([System.IO.Path]::GetFileName($Tool)) failed with exit $LASTEXITCODE" }
}

Invoke-Step 'javac' @('-Xlint:-options','-source','8','-target','8','-classpath',$platform,
    '-d',"$Output/classes",(Join-Path $PSScriptRoot 'ContractProbe.java'))
$classes = @(Get-ChildItem -LiteralPath "$Output/classes" -Recurse -Filter '*.class' |
    Sort-Object Name | ForEach-Object FullName)
Invoke-Step "$tools/d8.bat" (@('--min-api','34','--lib',$platform,'--output',"$Output/dex") + $classes)

# Every compiled class must be in DEX before packaging.
$dex = Invoke-Step "$tools/dexdump.exe" @("$Output/dex/classes.dex")
$descriptors = @($dex | Select-String 'Class descriptor\s*:\s*''(.*)''' | ForEach-Object {
    $_.Matches[0].Groups[1].Value
})
$base = (Resolve-Path -LiteralPath "$Output/classes").Path
foreach ($classFile in $classes) {
    $relative = [System.IO.Path]::GetRelativePath($base, $classFile).Replace('\','/')
    $descriptor = 'L' + ($relative -replace '\.class$','') + ';'
    if ($descriptors -cnotcontains $descriptor) { throw "Missing compiled class in DEX: $descriptor" }
}
$descriptors | Set-Content -LiteralPath "$Output/dex-inventory.txt" -Encoding utf8NoBOM

Invoke-Step "$tools/aapt2.exe" @('link','-I',$platform,'--manifest',
    (Join-Path $PSScriptRoot 'AndroidManifest.xml'),'-o',"$Output/shell.apk")
Push-Location -LiteralPath "$Output/dex"
try { Invoke-Step "$tools/aapt.exe" @('add',"$Output/shell.apk",'classes.dex') }
finally { Pop-Location }
Invoke-Step "$tools/zipalign.exe" @('-f','4',"$Output/shell.apk","$Output/aligned.apk")

$privateKey = Join-Path $Output 'ephemeral-signing.p12'
$env:ART_TEST_SIGN_ONETIME_PASS = [guid]::NewGuid().ToString()
try {
    Invoke-Step 'keytool' @('-genkeypair','-keystore',$privateKey,'-storetype','PKCS12',
        '-storepass:env','ART_TEST_SIGN_ONETIME_PASS','-alias','test-fixture',
        '-keyalg','RSA','-keysize','2048','-validity','15','-dname','CN=Local automated contract fixture')
    Invoke-Step "$tools/apksigner.bat" @('sign','--ks',$privateKey,'--ks-pass','env:ART_TEST_SIGN_ONETIME_PASS',
        '--out',"$Output/contract-probe.apk","$Output/aligned.apk")
} finally {
    Remove-Item Env:ART_TEST_SIGN_ONETIME_PASS
    if (Test-Path -LiteralPath $privateKey) { Remove-Item -LiteralPath $privateKey }
}
Invoke-Step "$tools/apksigner.bat" @('verify','--print-certs',"$Output/contract-probe.apk") |
    Set-Content -LiteralPath "$Output/cert.txt" -Encoding utf8NoBOM
$permissions = Invoke-Step "$tools/aapt.exe" @('dump','permissions',"$Output/contract-probe.apk")
if (($permissions -join "`n") -cne 'package: org.adaptivedpi.contractprobe') {
    throw 'Probe must request no Android permissions'
}
$permissions | Set-Content -LiteralPath "$Output/permissions.txt" -Encoding utf8NoBOM
'APK built and verified'
