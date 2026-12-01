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
$ReleaseAsset = "https://github.com/karust/openserp/releases/download/v$Version/openserp-windows-amd64-$Version.tgz"
# GitHub Release assets are intermittently reset or blocked on some networks.
# Mirrors are only used as transport; the downloaded archive must still match
# the pinned upstream SHA-256 before it is extracted.
$DownloadUrls = @(
    $env:OPENSERP_DOWNLOAD_URL,
    $ReleaseAsset,
    "https://gh-proxy.com/$ReleaseAsset",
    "https://ghproxy.net/$ReleaseAsset"
) | Where-Object { $_ } | Select-Object -Unique

function Get-OpenserpBinary {
    $binary = Get-ChildItem -LiteralPath $VersionRoot -Recurse -Filter "openserp.exe" -File -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($binary) { return $binary.FullName }
    return $null
}

function Download-OpenserpArchive {
    param([string]$Destination)

    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    foreach ($url in $DownloadUrls) {
        Remove-Item -LiteralPath $Destination -Force -ErrorAction SilentlyContinue
        Write-Host "[OpenSERP] downloading v$Version from $url ..."
        try {
            if ($curl) {
                & $curl.Source --location --fail --silent --show-error `
                    --retry 1 --retry-all-errors --connect-timeout 15 --max-time 180 `
                    --output $Destination $url
                if ($LASTEXITCODE -ne 0) {
                    throw "curl exited with code $LASTEXITCODE"
                }
            } else {
                Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $Destination
            }
            if (-not (Test-Path -LiteralPath $Destination) -or
                (Get-Item -LiteralPath $Destination).Length -eq 0) {
                throw "downloaded archive is empty"
            }
            $actual = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($ExpectedSha256 -and $actual -ne $ExpectedSha256) {
                throw "SHA256 mismatch: expected $ExpectedSha256, got $actual"
            }
            return
        } catch {
            Write-Warning "[OpenSERP] download failed: $($_.Exception.Message)"
            Remove-Item -LiteralPath $Destination -Force -ErrorAction SilentlyContinue
        }
    }
    throw "OpenSERP could not be downloaded from any configured source"
}

function Install-Openserp {
    $binary = Get-OpenserpBinary
    if ($binary) { return $binary }

    if ($env:PROCESSOR_ARCHITECTURE -ne "AMD64") {
        throw "Current OpenSERP helper supports Windows AMD64; detected $env:PROCESSOR_ARCHITECTURE"
    }
    New-Item -ItemType Directory -Force -Path $VersionRoot | Out-Null
    $archive = Join-Path $ToolRoot "openserp-windows-amd64-$Version.tgz"
    if (-not $ExpectedSha256) {
        throw "OPENSERP_SHA256 must be set when installing OpenSERP $Version"
    }
    Download-OpenserpArchive -Destination $archive
    tar -xzf $archive -C $VersionRoot
    if ($LASTEXITCODE -ne 0) {
        throw "OpenSERP archive extraction failed (tar exited with code $LASTEXITCODE)"
    }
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
