param(
    [ValidateSet("start", "stop", "status")]
    [string]$Action = "status"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Runtime = Join-Path $ProjectRoot "models\xiaomi-ocr-runtime"
$LogDir = Join-Path $Runtime "logs"
$Llama = Join-Path $Runtime "llama.cpp\llama-server.exe"
$Model = Join-Path $Runtime "models\Xiaomi-OCR-0-GGUF\Xiaomi-OCR-0.Q4_K_M.gguf"
$Mmproj = Join-Path $Runtime "models\Xiaomi-OCR-0-GGUF\Xiaomi-OCR-0.mmproj-bf16.gguf"
$Any2Md = Join-Path $Runtime ".venv2\Scripts\any2md-server.exe"
$Any2MdWorkdir = Join-Path $Runtime "Any2Markdown"
$LlamaPidFile = Join-Path $LogDir "llama-server.pid"
$Any2MdPidFile = Join-Path $LogDir "any2md-server.pid"

function Test-Listening([int]$Port) {
    return $null -ne (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

function Wait-Health([string]$Url, [int]$TimeoutSeconds = 120) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-RestMethod -Uri $Url -TimeoutSec 3
            if ($response) { return $true }
        } catch {}
        Start-Sleep -Milliseconds 800
    }
    return $false
}

function Stop-Port([int]$Port) {
    Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique |
        ForEach-Object {
            try { Stop-Process -Id $_ -Force -ErrorAction Stop } catch {}
        }
}

function Show-Status {
    $llamaUp = Test-Listening 8089
    $any2mdUp = Test-Listening 8088
    [pscustomobject]@{
        llama_server = $llamaUp
        any2md_server = $any2mdUp
        model_endpoint = "http://127.0.0.1:8089/v1"
        convert_endpoint = "http://127.0.0.1:8088"
        model = "xiaomi-ocr-0"
    } | ConvertTo-Json -Depth 4
}

if ($Action -eq "status") {
    Show-Status
    exit 0
}

if ($Action -eq "stop") {
    foreach ($pidFile in @($Any2MdPidFile, $LlamaPidFile)) {
        if (Test-Path $pidFile) {
            $processId = [int](Get-Content -LiteralPath $pidFile -Raw).Trim()
            if (Get-Process -Id $processId -ErrorAction SilentlyContinue) {
                Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
            }
            Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        }
    }
    Stop-Port 8088
    Stop-Port 8089
    Show-Status
    exit 0
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
foreach ($required in @($Llama, $Model, $Mmproj, $Any2Md)) {
    if (-not (Test-Path $required)) {
        throw "Xiaomi OCR runtime file is missing: $required"
    }
}

if (-not (Test-Listening 8089)) {
    $llamaArgs = @(
        "-m", $Model,
        "-mm", $Mmproj,
        "--host", "127.0.0.1",
        "--port", "8089",
        "--alias", "xiaomi-ocr-0",
        "-c", "16384",
        "-ngl", "all",
        "-np", "1"
    )
    $llamaProcess = Start-Process -FilePath $Llama -ArgumentList $llamaArgs -WorkingDirectory $Runtime -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $LogDir "llama-server.log") -RedirectStandardError (Join-Path $LogDir "llama-server.err.log")
    Set-Content -LiteralPath $LlamaPidFile -Value $llamaProcess.Id
}

if (-not (Wait-Health "http://127.0.0.1:8089/v1/models" 120)) {
    throw "Xiaomi OCR model server did not become ready on port 8089"
}

if (-not (Test-Listening 8088)) {
    $env:ANY2MD_BASE_URL = "http://127.0.0.1:8089/v1"
    $env:ANY2MD_MODEL = "xiaomi-ocr-0"
    $env:ANY2MD_PARSE_MODE = "ocr"
    # OCR requests do not need the direct PDF worker pool. Keeping this at 1
    # avoids an unnecessary pymupdf4llm dependency in the worker processes.
    $env:ANY2MD_PDF_WORKERS = "1"
    $any2mdProcess = Start-Process -FilePath $Any2Md -WorkingDirectory $Any2MdWorkdir -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $LogDir "any2md-server.log") -RedirectStandardError (Join-Path $LogDir "any2md-server.err.log")
    Set-Content -LiteralPath $Any2MdPidFile -Value $any2mdProcess.Id
}

if (-not (Wait-Health "http://127.0.0.1:8088/health" 60)) {
    throw "Any2Markdown did not become ready on port 8088"
}

Show-Status | Write-Output
