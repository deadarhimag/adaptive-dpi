$ErrorActionPreference = 'Stop'
$csc = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
if (!(Test-Path -LiteralPath $csc)) {
    $csc = Join-Path $env:WINDIR 'Microsoft.NET/Framework/v4.0.30319/csc.exe'
}
if (!(Test-Path -LiteralPath $csc)) { throw 'The .NET Framework compiler was not found.' }
$output = Join-Path $PSScriptRoot 'Attention.exe'
$source = Join-Path $PSScriptRoot 'Attention.cs'
$arguments = @('/nologo','/target:winexe','/platform:anycpu','/optimize+','/warnaserror+','/codepage:65001',
  "/out:$output",'/reference:System.Windows.Forms.dll','/reference:System.Drawing.dll',$source)
& $csc @arguments
if ($LASTEXITCODE) { exit $LASTEXITCODE }
"Built $output"
