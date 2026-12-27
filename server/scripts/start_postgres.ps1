param([switch]$OpenBrowser)

$ErrorActionPreference = 'Stop'
$server = Split-Path -Parent $PSScriptRoot
$web = Join-Path (Split-Path -Parent $server) 'web'
$apiPort = 8010
$webPort = 5174
$api = "http://127.0.0.1:$apiPort"
$studio = "http://127.0.0.1:$webPort"
$logs = Join-Path $server 'var\postgres-logs'
$processes = @()

function Test-PostgresEndpoint($origin) {
    try {
        $health = Invoke-RestMethod "$origin/health" -TimeoutSec 2
        return $health.database -eq 'postgresql' -and $health.api_version -eq '0.2.0'
    } catch {
        return $false
    }
}

function Assert-PortAvailable($port) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $port)
    try {
        $listener.Start()
    } catch {
        throw "Port $port is already in use. Close the process using it and retry."
    } finally {
        $listener.Stop()
    }
}

function Start-LocalProcess($name, $file, $arguments, $directory) {
    Start-Process -FilePath $file -ArgumentList $arguments -WorkingDirectory $directory `
        -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logs "$name.out.log") `
        -RedirectStandardError (Join-Path $logs "$name.err.log")
}

function Assert-ProcessesRunning {
    foreach ($process in $processes) {
        $process.Handle | Out-Null
        if ($process.HasExited) { throw "A service exited. See logs in $logs" }
    }
}

function Wait-PostgresEndpoint($origin) {
    $timeout = [Diagnostics.Stopwatch]::StartNew()
    while (-not (Test-PostgresEndpoint $origin)) {
        Assert-ProcessesRunning
        if ($timeout.Elapsed.TotalSeconds -ge 30) { throw "$origin did not become ready. See logs in $logs" }
        Start-Sleep -Milliseconds 500
    }
    Assert-ProcessesRunning
}

try {
    if ((Test-PostgresEndpoint $studio) -and (Test-PostgresEndpoint $api)) {
        if ($OpenBrowser) { Start-Process $studio }
        exit 0
    }

    try { $running = Invoke-RestMethod "$api/health" -TimeoutSec 2 } catch { $running = $null }
    if ($running.database -eq 'postgresql' -and $running.api_version -ne '0.2.0') {
        throw 'An older API is running. Press Ctrl+C in the original studio window, then run start.bat again.'
    }
    Assert-PortAvailable $apiPort
    Assert-PortAvailable $webPort
    $env:PYTHONDONTWRITEBYTECODE = '1'

    Push-Location $server
    try {
        $python = Join-Path $server '.venv\Scripts\python.exe'
        if (-not (Test-Path $python)) {
            & uv sync --locked
            if ($LASTEXITCODE) { throw 'Python dependency installation failed.' }
        }
        & $python -m app.migrate
        if ($LASTEXITCODE) { throw 'Database migration failed. Check DATABASE_URL in server\.env and start your local PostgreSQL server.' }
    } finally {
        Pop-Location
    }

    if (-not (Test-Path (Join-Path $web 'node_modules\vite\bin\vite.js'))) {
        & npm.cmd --prefix $web ci
        if ($LASTEXITCODE) { throw 'Frontend dependency installation failed.' }
    }

    New-Item -ItemType Directory -Force -Path $logs | Out-Null
    $env:VITE_API_ORIGIN = $api
    $processes += Start-LocalProcess 'api' $python @('scripts\run_api.py', '--port', $apiPort) $server
    Wait-PostgresEndpoint $api
    $processes += Start-LocalProcess 'worker' $python @('-m', 'app.worker') $server
    $processes += Start-LocalProcess 'web' (Get-Command node.exe).Source `
        @('node_modules\vite\bin\vite.js', '--port', $webPort, '--strictPort') $web
    Wait-PostgresEndpoint $studio
    Write-Host "PostgreSQL studio: $studio/"
    Write-Host "API, Worker, and frontend logs: $logs"
    Write-Host 'Keep this window open. Ctrl+C stops the local studio.'
    if ($OpenBrowser) { Start-Process $studio }

    while ($true) {
        Start-Sleep -Seconds 1
        Assert-ProcessesRunning
    }
} finally {
    foreach ($process in $processes) {
        if (-not $process.HasExited) { Stop-Process -InputObject $process -ErrorAction SilentlyContinue }
    }
}
