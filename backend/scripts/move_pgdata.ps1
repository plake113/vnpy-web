#Requires -RunAsAdministrator
<#
.SYNOPSIS
把 PostgreSQL 17 的数据目录从 C 盘搬到 D 盘（保留服务名、端口、账户与所有数据库）。

.DESCRIPTION
默认安装把 data 目录放在 C:\Program Files\PostgreSQL\17\data，C 盘一旦被历史行情撑满，
导入就会报 DiskFullError。本脚本做四件事：

1. 停止服务；
2. 用 robocopy /COPYALL 复制数据目录到目标盘（保留 ACL，服务账户仍是 NetworkService）；
3. 改服务 ImagePath 指向新目录；
4. 启动服务并做连通性检查。

旧目录**不会自动删除**：确认新库可连接、数据完整后，再手动删掉旧目录释放 C 盘空间。

.EXAMPLE
powershell -ExecutionPolicy Bypass -File backend\scripts\move_pgdata.ps1
#>
param(
    [string]$Service = "postgresql-x64-17",
    [string]$PgBin = "C:\Program Files\PostgreSQL\17\bin",
    [string]$Source = "C:\Program Files\PostgreSQL\17\data",
    [string]$Target = "D:\pgdata"
)

$ErrorActionPreference = "Stop"

function Assert-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "需要管理员权限：请用管理员身份的 PowerShell 执行本脚本。"
    }
}

Assert-Admin

if (-not (Test-Path $Source)) { throw "找不到源数据目录：$Source" }
if (Test-Path $Target) { throw "目标目录已存在，请先确认是否已搬迁过：$Target" }

$sourceSize = (Get-ChildItem $Source -Recurse -File -ErrorAction SilentlyContinue |
    Measure-Object Length -Sum).Sum
$targetRoot = Split-Path $Target -Qualifier
$free = (Get-PSDrive ($targetRoot.TrimEnd(':'))).Free

Write-Host ("源目录：{0}（{1:N1} GB）" -f $Source, ($sourceSize / 1GB))
Write-Host ("目标盘：{0} 可用 {1:N1} GB" -f $targetRoot, ($free / 1GB))

if ($free -lt $sourceSize * 1.1) {
    throw "目标盘空间不足：需要至少 $([math]::Round($sourceSize * 1.1 / 1GB, 1)) GB"
}

$serviceInfo = Get-CimInstance Win32_Service -Filter "Name='$Service'"
if (-not $serviceInfo) { throw "找不到服务：$Service" }

$oldImagePath = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\$Service").ImagePath
$newImagePath = '"{0}\pg_ctl.exe" runservice -N "{1}" -D "{2}" -w' -f $PgBin, $Service, $Target

Write-Host "1/4 停止服务 $Service"
Stop-Service $Service -Force
(Get-Service $Service).WaitForStatus("Stopped", "00:01:00")

Write-Host "2/4 复制数据目录（robocopy /COPYALL，可能需要几分钟到几十分钟）"
$robocopyArgs = @(
    "`"$Source`"", "`"$Target`"",
    "/E", "/COPYALL", "/DCOPY:DAT", "/R:1", "/W:1", "/XJ",
    "/NFL", "/NDL", "/NP", "/NJH", "/NJS"
)
$copy = Start-Process -FilePath "$env:SystemRoot\System32\robocopy.exe" `
    -ArgumentList $robocopyArgs -PassThru -NoNewWindow

while (-not $copy.HasExited) {
    $copied = 0
    if (Test-Path $Target) {
        $copied = (Get-ChildItem $Target -Recurse -File -ErrorAction SilentlyContinue |
            Measure-Object Length -Sum).Sum
    }
    $percent = if ($sourceSize -gt 0) {
        [math]::Min(100, [math]::Round($copied / $sourceSize * 100, 1))
    } else { 0 }

    Write-Progress -Activity "复制 PostgreSQL 数据目录" `
        -Status ("{0:N1}% ({1:N1} / {2:N1} GB)" -f $percent, ($copied / 1GB), ($sourceSize / 1GB)) `
        -PercentComplete $percent
    Write-Host ("`r  复制中 {0,5:N1}%  {1,6:N1} / {2,6:N1} GB" -f $percent, ($copied / 1GB), ($sourceSize / 1GB)) -NoNewline
    Start-Sleep -Seconds 2
}

$copy.WaitForExit()
$robocopyExit = $copy.ExitCode
Write-Progress -Activity "复制 PostgreSQL 数据目录" -Completed
Write-Host ""
if ($robocopyExit -ge 8) {
    throw "robocopy 失败（退出码 $robocopyExit）。服务仍指向旧目录，可重新执行。"
}

Write-Host "3/4 更新服务启动参数"
Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\$Service" -Name ImagePath -Value $newImagePath
Write-Host "    ImagePath -> $newImagePath"

Write-Host "4/4 启动服务并检查"
try {
    Start-Service $Service
    (Get-Service $Service).WaitForStatus("Running", "00:01:00")
    Start-Sleep -Seconds 3

    & "$PgBin\pg_isready.exe" -h 127.0.0.1 -p 5432
    if ($LASTEXITCODE -ne 0) { throw "pg_isready 失败（退出码 $LASTEXITCODE）" }
}
catch {
    Write-Warning "新目录启动失败，回滚到旧目录：$_"
    Stop-Service $Service -Force -ErrorAction SilentlyContinue
    Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\$Service" -Name ImagePath -Value $oldImagePath
    Start-Service $Service
    throw
}

Write-Host ""
Write-Host "搬迁完成。下一步：" -ForegroundColor Green
Write-Host "  1) 连库确认数据与行数（backend 下）："
Write-Host "     .venv\Scripts\python.exe scripts\import_tdx.py --root ... --check"
Write-Host "  2) 确认无误后删除旧目录，释放 C 盘空间："
Write-Host "     Remove-Item -Recurse -Force '$Source'"
Write-Host "  3) 继续导入（脚本会按水位续跑）："
Write-Host "     .venv\Scripts\python.exe scripts\import_tdx.py --root ... --all --exchanges sh --workers 8"
