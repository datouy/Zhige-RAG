param(
    [ValidateSet("install", "start", "stop", "status", "restart")]
    [string]$Action = "start",
    [int]$Port = 7000
)

$ErrorActionPreference = "Stop"
$Version = if ($env:OPENSERP_VERSION) { $env:OPENSERP_VERSION } else { "0.8.22" }
$Root = Split-Path $PSScriptRoot -Parent
$ToolRoot = Join-Path $Root ".openserp"
$VersionRoot = Join-Path $ToolRoot "v$Version"
$PidFile = Join-Path $ToolRoot "openserp.pid"
$OutLog = Join-Path $ToolRoot "openserp.out.log"
$ErrLog = Join-Path $ToolRoot "openserp.err.log"
$ExpectedSha256 = if ($env:OPENSERP_SHA256) {
    $env:OPENSERP_SHA256.Trim().ToLowerInvariant()
} elseif ($Version -eq "0.8.22") {
    "d2c3bb48e5df2b71c557061a60d626f77ab7ae9c8e8d40a514927219ec9e0c76"
} else {
    $null
}

function Get-OpenserpBinary {
    $binary = Get-ChildItem -LiteralPath $VersionRoot -Recurse -Filter "openserp.exe" -File -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($binary) { return $binary.FullName }
    return $null
}

function Install-Openserp {
    $binary = Get-OpenserpBinary
    if ($binary) { return $binary }

    if ($env:PROCESSOR_ARCHITECTURE -ne "AMD64") {
        throw "Current OpenSERP helper supports Windows AMD64; detected $env:PROCESSOR_ARCHITECTURE"
    }
    New-Item -ItemType Directory -Force -Path $VersionRoot | Out-Null
    $archive = Join-Path $ToolRoot "openserp-windows-amd64-$Version.tgz"
    $url = "https://github.com/karust/openserp/releases/download/v$Version/openserp-windows-amd64-$Version.tgz"
    Write-Host "[OpenSERP] downloading v$Version ..."
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive
    if (-not $ExpectedSha256) {
        Remove-Item -LiteralPath $archive -Force
        throw "OPENSERP_SHA256 must be set when installing OpenSERP $Version"
    }
    $actualSha256 = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualSha256 -ne $ExpectedSha256) {
        Remove-Item -LiteralPath $archive -Force
        throw "OpenSERP SHA256 mismatch: expected $ExpectedSha256, got $actualSha256"
    }
    tar -xzf $archive -C $VersionRoot
    $binary = Get-OpenserpBinary
    if (-not $binary) { throw "OpenSERP archive did not contain openserp.exe" }
    Write-Host "[OpenSERP] installed: $binary"
    return $binary
}

function Test-Healthy {
    try {
        $health = Invoke-RestMethod -UseBasicParsing -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 3
        return [bool]$health.status
    } catch {
        return $false
    }
}

function Stop-Openserp {
    if (-not (Test-Path -LiteralPath $PidFile)) {
        Write-Host "[OpenSERP] not running (no pid file)"
        return
    }
    $savedPid = 0
    $text = (Get-Content -LiteralPath $PidFile -Raw).Trim()
    if (-not [int]::TryParse($text, [ref]$savedPid)) {
        Remove-Item -LiteralPath $PidFile -Force
        Write-Host "[OpenSERP] removed invalid pid file"
        return
    }
    $process = Get-Process -Id $savedPid -ErrorAction SilentlyContinue
    if ($process) {
        $cmd = Get-CimInstance Win32_Process -Filter "ProcessId = $savedPid" -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.CommandLine -notmatch "openserp(?:\.exe)?") {
            throw "PID $savedPid no longer belongs to OpenSERP; refusing to stop it"
        }
        Stop-Process -Id $savedPid -Force
        Write-Host "[OpenSERP] stopped pid $savedPid"
    }
    Remove-Item -LiteralPath $PidFile -Force
}

function Start-Openserp {
    $binary = Install-Openserp
    if (Test-Healthy) {
        Write-Host "[OpenSERP] already healthy at http://127.0.0.1:$Port"
        return
    }
    New-Item -ItemType Directory -Force -Path $ToolRoot | Out-Null
    $process = Start-Process -FilePath $binary `
        -ArgumentList @("serve", "-a", "127.0.0.1", "-p", "$Port") `
        -WorkingDirectory $VersionRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $OutLog `
        -RedirectStandardError $ErrLog `
        -PassThru
    Set-Content -LiteralPath $PidFile -Value $process.Id -Encoding ascii

    for ($attempt = 1; $attempt -le 30; $attempt++) {
        if (Test-Healthy) {
            Write-Host "[OpenSERP] ready at http://127.0.0.1:$Port (pid $($process.Id))"
            return
        }
        if ($process.HasExited) {
            $tail = if (Test-Path -LiteralPath $ErrLog) { Get-Content -LiteralPath $ErrLog -Tail 20 } else { @() }
            throw "OpenSERP exited early. $($tail -join [Environment]::NewLine)"
        }
        Start-Sleep -Seconds 1
    }
    throw "OpenSERP did not become healthy within 30 seconds; see $ErrLog"
}

switch ($Action) {
    "install" { [void](Install-Openserp) }
    "start" { Start-Openserp }
    "stop" { Stop-Openserp }
    "restart" { Stop-Openserp; Start-Sleep -Milliseconds 500; Start-Openserp }
    "status" {
        if (Test-Healthy) {
            Write-Host "[OpenSERP] healthy at http://127.0.0.1:$Port"
        } else {
            Write-Host "[OpenSERP] unavailable at http://127.0.0.1:$Port"
            exit 1
        }
    }
}
