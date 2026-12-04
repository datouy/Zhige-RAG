param([string]$Url = "http://127.0.0.1:8000")
$ErrorActionPreference = "Stop"
$candidates = @(
    (Join-Path ${env:ProgramFiles(x86)} "Microsoft\Edge\Application\msedge.exe"),
    (Join-Path $env:ProgramFiles "Microsoft\Edge\Application\msedge.exe")
)
$edge = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
if (-not $edge) {
    throw "Microsoft Edge was not found. Install Electron or open $Url in a browser."
}
Start-Process -FilePath $edge -ArgumentList @("--app=$Url", "--window-size=1360,900")
