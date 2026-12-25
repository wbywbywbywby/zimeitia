param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("init", "start", "stop", "status")]
    [string]$Action
)
$ErrorActionPreference = "Stop"
$base = Join-Path $env:USERPROFILE ".cache\zimeitiai"
$bin = Join-Path $base "pgsql-16.10\pgsql\bin"
$data = Join-Path $base "pgdata"

switch ($Action) {
    "init" {
        if (-not (Test-Path "$bin\postgres.exe")) {
            New-Item -ItemType Directory -Force -Path $base | Out-Null
            $zip = Join-Path $base "postgresql-16.10.zip"
            if (-not (Test-Path $zip)) {
                Write-Host "下载 PostgreSQL 16.10 免安装包（约 300MB）..."
                curl.exe -L --fail --retry 2 -o $zip "https://get.enterprisedb.com/postgresql/postgresql-16.10-1-windows-x64-binaries.zip"
                if ($LASTEXITCODE -ne 0) { throw "下载失败" }
            }
            Expand-Archive -Path $zip -DestinationPath (Join-Path $base "pgsql-16.10") -Force
        }
        if (-not (Test-Path "$data\PG_VERSION")) {
            & "$bin\initdb.exe" -D $data -U postgres --auth=trust --encoding=UTF8 --locale=C
        }
        Write-Host "初始化完成：$bin"
    }
    "start" {
        if (-not (Test-Path "$data\PG_VERSION")) { throw "尚未初始化，请先运行 init" }
        Start-Process -FilePath "$bin\postgres.exe" -ArgumentList '-D', $data, '-p', '5432' -WindowStyle Hidden
        Start-Sleep -Seconds 3
        & "$bin\pg_isready.exe" -h 127.0.0.1 -p 5432
        $exists = & "$bin\psql.exe" -h 127.0.0.1 -U postgres -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname='zimeitiai'"
        if ($LASTEXITCODE -ne 0) { throw "无法查询数据库" }
        if ($exists -ne "1") {
            & "$bin\createdb.exe" -h 127.0.0.1 -U postgres zimeitiai
            if ($LASTEXITCODE -ne 0) { throw "创建数据库失败" }
        }
    }
    "stop" {
        & "$bin\pg_ctl.exe" -D $data stop -m fast
    }
    "status" {
        & "$bin\pg_isready.exe" -h 127.0.0.1 -p 5432
    }
}
