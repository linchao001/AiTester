#Requires -Version 5.1
<#
    AiTester 一键安装并启动（Windows PowerShell）
    用法：在仓库根执行
      powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev.ps1
    若本机缺少 uv / Node.js，会先自动安装再拉起前后端。
    同时启动后端(uvicorn :18000，可用 -BackendPort 改)与前端(vite)，Ctrl+C 或按任意键停止，退出时清理整棵进程树。
    端口上若残留本项目上一次启动的服务进程，会先结束其进程树再启动；
    被非本项目进程占用时不自动结束（避免误杀第三方程序），此时用 -FrontendPort 换端口：
      powershell ... -File scripts\dev.ps1 -FrontendPort 5175
      powershell ... -File scripts\dev.ps1 -BackendPort 8010 -FrontendPort 5175

    服务器部署（默认已对外，用服务器 IP 从其他机器访问）：
      powershell ... -File scripts\dev.ps1
      powershell ... -File scripts\dev.ps1 -ListenHost 127.0.0.1   # 只允许本机访问
    默认监听 0.0.0.0，可从其他机器用 http://<服务器IP>:15173 访问；
    后端仍只绑 127.0.0.1，由前端 vite 代理 /api，只有前端端口对外。
    环境搭建阶段可顺带预取记忆层本地精排模型（约 450MB，仅首次下载）；
    它也由 MEMORY_LOCAL_RERANK_ENABLED=1 自动触发：
      powershell ... -File scripts\dev.ps1 -FetchModels
#>

param(
    [int]$FrontendPort = 15173,
    [int]$BackendPort = 18000,
    [string]$ListenHost = '0.0.0.0',
    [switch]$FetchModels
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $root 'backend'
$frontendDir = Join-Path $root 'frontend'
$backendPort = $BackendPort
$frontendPort = $FrontendPort
# 监听地址：默认 0.0.0.0，可用服务器 IP 访问；只想本机用 -ListenHost 127.0.0.1
$listenHost = $ListenHost
# 前端 vite 的 /api 代理默认指向 127.0.0.1:18000；后端换端口时必须同步告知，否则前端仍打旧端口
$env:VITE_PROXY_TARGET = "http://127.0.0.1:$backendPort"
# vite 绑定地址：非回环时允许用域名访问（纯 IP 访问 vite 本身已放行）
$env:VITE_HOST = $listenHost
# 只认本项目「服务」的路径：backend/ 与 frontend/ 下的进程、以及 dev.ps1 自身派生的进程树。
# 故意不含仓库根，避免把 prototype\serve.js（8899 走查用原型服务）等本项目其它进程误杀。
$ownMarkers = @(
    $backendDir,
    $frontendDir,
    (Join-Path (Join-Path $root 'scripts') 'dev.ps1')
) | ForEach-Object { [string]$_ } | Where-Object { $_ } |
    ForEach-Object { $_.ToLower().Replace('/', '\') }

function Refresh-Path {
    $machine = [System.Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [System.Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = @($machine, $user) -join ';'
    foreach ($extra in @(
            (Join-Path $env:USERPROFILE '.local\bin'),
            (Join-Path $env:USERPROFILE '.cargo\bin'),
            (Join-Path $env:LOCALAPPDATA 'Programs\nodejs'),
            'C:\Program Files\nodejs'
        )) {
        if ((Test-Path $extra) -and ($env:Path -notlike "*$extra*")) {
            $env:Path = "$extra;$env:Path"
        }
    }
}

function Test-Cmd([string]$Name) {
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Test-Truthy([string]$Value) {
    return @('1', 'true', 'yes', 'on') -contains (("$Value").Trim().ToLower())
}

function Ensure-Uv {
    Refresh-Path
    if (Test-Cmd 'uv') {
        Write-Host "[OK] 已找到 uv: $((Get-Command uv).Source)" -ForegroundColor Green
        return
    }
    Write-Host '[..] 未找到 uv，正在安装（官方安装脚本）...' -ForegroundColor Yellow
    try {
        Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    } catch {
        Write-Host "[FAIL] uv 自动安装失败：$($_.Exception.Message)" -ForegroundColor Red
        Write-Host '       请手动安装：https://docs.astral.sh/uv/getting-started/installation/' -ForegroundColor Yellow
        exit 1
    }
    Refresh-Path
    if (-not (Test-Cmd 'uv')) {
        Write-Host '[FAIL] uv 已安装但当前会话仍找不到命令，请重新打开终端后再试' -ForegroundColor Red
        exit 1
    }
    Write-Host "[OK] uv 安装完成: $((Get-Command uv).Source)" -ForegroundColor Green
}

function Test-NodeVersion {
    # vite 5 用了顶层 await（vite/bin/vite.js），Node < 18 会报
    # "SyntaxError: Unexpected reserved word"。
    $raw = "$(node -v 2>$null)".Trim()
    if (-not $raw) {
        Write-Host '[FAIL] 无法读取 Node.js 版本（node -v 无输出）' -ForegroundColor Red
        Write-Host '       请重新安装 Node.js LTS：https://nodejs.org/' -ForegroundColor Yellow
        exit 1
    }
    $major = 0
    if (-not [int]::TryParse(($raw.TrimStart('v') -split '\.')[0], [ref]$major)) { $major = 0 }
    if ($major -lt 18) {
        Write-Host "[FAIL] Node.js 版本过低（当前 $raw，vite 5 需要 >= v18）" -ForegroundColor Red
        Write-Host '       请升级 Node.js LTS 后再运行（winget upgrade OpenJS.NodeJS.LTS 或 https://nodejs.org/）' -ForegroundColor Yellow
        exit 1
    }
}

function Ensure-Node {
    Refresh-Path
    if ((Test-Cmd 'node') -and (Test-Cmd 'npm')) {
        Test-NodeVersion
        Write-Host "[OK] 已找到 Node.js $($(node -v)) / npm $($(npm -v))" -ForegroundColor Green
        return
    }
    Write-Host '[..] 未找到 Node.js / npm，尝试自动安装...' -ForegroundColor Yellow

    if (Test-Cmd 'winget') {
        Write-Host '[..] 使用 winget 安装 OpenJS.NodeJS.LTS ...' -ForegroundColor Cyan
        & winget install --id OpenJS.NodeJS.LTS -e --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[FAIL] winget 安装 Node.js 失败' -ForegroundColor Red
            exit 1
        }
    } elseif (Test-Cmd 'choco') {
        Write-Host '[..] 使用 Chocolatey 安装 nodejs-lts ...' -ForegroundColor Cyan
        & choco install nodejs-lts -y
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[FAIL] Chocolatey 安装 Node.js 失败' -ForegroundColor Red
            exit 1
        }
    } else {
        Write-Host '[FAIL] 未找到 winget / choco，无法自动安装 Node.js' -ForegroundColor Red
        Write-Host '       请安装 Node.js LTS：https://nodejs.org/ 后再运行本脚本' -ForegroundColor Yellow
        exit 1
    }

    Refresh-Path
    # winget 安装后偶发 PATH 未立刻可见，短暂重试
    for ($i = 0; $i -lt 10; $i++) {
        if ((Test-Cmd 'node') -and (Test-Cmd 'npm')) { break }
        Start-Sleep -Milliseconds 500
        Refresh-Path
    }
    if (-not ((Test-Cmd 'node') -and (Test-Cmd 'npm'))) {
        Write-Host '[FAIL] Node.js 已安装但当前会话仍找不到 node/npm，请重新打开终端后再试' -ForegroundColor Red
        exit 1
    }
    Test-NodeVersion
    Write-Host "[OK] Node.js 安装完成: $($(node -v)) / npm $($(npm -v))" -ForegroundColor Green
}

function Ensure-EnvFile {
    $example = Join-Path $backendDir '.env.example'
    $envFile = Join-Path $backendDir '.env'
    if ((Test-Path $example) -and -not (Test-Path $envFile)) {
        Copy-Item $example $envFile
        Write-Host '[OK] 已从 backend/.env.example 生成 backend/.env（可按需填写种子 Key）' -ForegroundColor Green
    }
}

function Get-PortOwner([int]$Port) {
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique |
        ForEach-Object { [int]$_ }
}

function Get-ProcSnapshot {
    $map = @{}
    # CIM 的 ProcessId/ParentProcessId 是 UInt32，必须归一为 Int32 才能用 int 键查到。
    foreach ($p in @(Get-CimInstance -ClassName Win32_Process -ErrorAction SilentlyContinue)) {
        $key = [int]$p.ProcessId
        if (-not $map.ContainsKey($key)) {
            $map[$key] = [pscustomobject]@{ ProcessId = $key; ParentProcessId = [int]$p.ParentProcessId; Name = $p.Name; CommandLine = $p.CommandLine }
        }
    }
    return $map
}

# 端口持有者可能是 uvicorn --reload 派生的子 python（其命令行不含项目路径），故向上追溯祖先进程。
function Test-OurService([int]$ProcId, $ByPid) {
    $cur = $ByPid[$ProcId]
    for ($depth = 0; $depth -lt 8 -and $null -ne $cur; $depth++) {
        $cl = [string]$cur.CommandLine
        $cl = $cl.ToLower().Replace('/', '\')
        foreach ($marker in $ownMarkers) {
            if ($cl.Contains($marker)) { return $true }
        }
        $cur = $ByPid[$cur.ParentProcessId]
    }
    return $false
}

# PID 会被 Windows 复用，退出清理时不能按记录 PID 直接杀（可能已是新实例的进程）。
# 以「本 dev.ps1 实例的后代」为准，从当前进程快照的父子关系向下遍历。
function Get-MyProcessIds {
    $kids = @{}
    foreach ($p in @(Get-CimInstance -ClassName Win32_Process -ErrorAction SilentlyContinue)) {
        $parentKey = [int]$p.ParentProcessId
        if (-not $kids.ContainsKey($parentKey)) { $kids[$parentKey] = New-Object System.Collections.ArrayList }
        [void]$kids[$parentKey].Add([int]$p.ProcessId)
    }
    $mine = New-Object System.Collections.ArrayList
    $queue = New-Object System.Collections.Queue
    $queue.Enqueue($PID)
    while ($queue.Count -gt 0) {
        foreach ($kid in $kids[[int]$queue.Dequeue()]) {
            [void]$mine.Add($kid)
            $queue.Enqueue($kid)
        }
    }
    return $mine.ToArray()
}

# 循环判定，直到端口空闲。上一轮 dev.ps1 的看门狗可能正在并发拆树，
# 会出现「套接字仍 Listen 但属主 PID 已退出」的瞬时状态，故每轮重取快照。
function Clear-Port([int]$Port, [string]$Label) {
    $deadline = (Get-Date).AddSeconds(30)
    $killed = $false
    while ($true) {
        $owners = @(Get-PortOwner -Port $Port)
        if ($owners.Count -eq 0) {
            if ($killed) { Write-Host "[OK] $Label 端口 $Port 残留进程已清理" -ForegroundColor Green }
            return
        }
        $byPid = Get-ProcSnapshot
        foreach ($ownerId in $owners) {
            $proc = $byPid[$ownerId]
            if ($null -eq $proc -or -not (Get-Process -Id $ownerId -ErrorAction SilentlyContinue)) { continue }
            if (Test-OurService -ProcId $ownerId -ByPid $byPid) {
                Write-Host "[..] 端口 $Port 残留 $Label 服务，结束进程树：$($proc.Name) (PID: $ownerId)" -ForegroundColor Yellow
                Stop-ProcessTree $ownerId
                $killed = $true
            } else {
                Write-Host "[FAIL] $Label 需要的端口 $Port 被非本项目进程占用（$($proc.Name), PID: $ownerId）" -ForegroundColor Red
                if ($Label -eq '前端') {
                    Write-Host '       为避免误杀第三方程序不会自动结束它，可用 -FrontendPort 指定其他端口。' -ForegroundColor Yellow
                } else {
                    Write-Host '       为避免误杀第三方程序不会自动结束它，可用 -BackendPort 指定其他端口。' -ForegroundColor Yellow
                }
                exit 1
            }
        }
        if ((Get-Date) -ge $deadline) {
            Write-Host "[FAIL] $Label 端口 $Port 占用进程消失后 30 秒内仍未释放" -ForegroundColor Red
            exit 1
        }
        Start-Sleep -Milliseconds 500
    }
}

function Stop-ProcessTree([int]$ProcId) {
    if ($ProcId -and (Get-Process -Id $ProcId -ErrorAction SilentlyContinue)) {
        & taskkill.exe /PID $ProcId /T /F 2>$null | Out-Null
    }
}

# 退出清理：只结束本实例派生的进程。记录的包装进程若已被复用则跳过，
# 改由「仍由本实例持有的端口属主」兜底（taskkill /T 会带走整棵子树）。
function Stop-OwnServices {
    $mine = @(Get-MyProcessIds)
    $targets = @()
    foreach ($rec in @($backend, $frontend)) {
        if ($null -ne $rec) {
            $recId = [int]$rec.Id
            if ($mine -contains $recId) { $targets += $recId }
        }
    }
    foreach ($port in @($backendPort, $frontendPort)) {
        foreach ($owner in @(Get-PortOwner -Port $port)) {
            if ($mine -contains $owner) { $targets += $owner }
        }
    }
    foreach ($target in ($targets | Select-Object -Unique)) { Stop-ProcessTree $target }
}

function Wait-Http([string]$Url, [int]$TimeoutSec, [string]$Label) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 2 | Out-Null
            Write-Host "[OK] $Label 已就绪: $Url" -ForegroundColor Green
            return $true
        } catch { Start-Sleep -Milliseconds 500 }
    }
    Write-Host "[FAIL] $Label 启动超时（$TimeoutSec 秒）: $Url" -ForegroundColor Red
    return $false
}

Write-Host '== 检查 / 安装运行环境 ==' -ForegroundColor Cyan
Ensure-Uv
Ensure-Node
Ensure-EnvFile

Clear-Port -Port $backendPort -Label '后端'
Clear-Port -Port $frontendPort -Label '前端'

Write-Host '== 安装项目依赖 ==' -ForegroundColor Cyan
Push-Location $backendDir
try {
    # uv 可按需拉取 Python>=3.11，无需本机预装
    & uv sync
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[FAIL] uv sync 失败' -ForegroundColor Red
        Write-Host '       若提示 Permission denied / 拒绝访问，多为 backend\.venv 被其他权限的进程占用或属主异常；可删掉 backend\.venv 后重跑。' -ForegroundColor Yellow
        Write-Host '       离线环境请检查网络与本地 lib\ 下的 wheel。' -ForegroundColor Yellow
        exit 1
    }
} finally {
    Pop-Location
}

# 记忆层本地精排模型：hy-memory 的 MEMORY_LOCAL_RERANK_ENABLED 开启时必须在 client 初始化前就位
# （加载失败即 fail-closed）。默认不下载——精排默认关，450MB 不该成为所有人的首装成本。
if ($FetchModels -or (Test-Truthy $env:MEMORY_LOCAL_RERANK_ENABLED)) {
    Write-Host '[..] 预取本地精排模型 nreimers/mmarco-mMiniLMv2-L6-H384-v1（约 450MB，首次才下载）...' -ForegroundColor Yellow
    Push-Location $backendDir
    try {
        & uv run python -c 'from huggingface_hub import snapshot_download; print(snapshot_download("nreimers/mmarco-mMiniLMv2-L6-H384-v1"))'
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[WARN] 模型预取失败：离线环境请手动放置，并把 MEMORY_LOCAL_RERANK_MODEL 设为该本地目录' -ForegroundColor Yellow
        } else {
            Write-Host '[OK] 精排模型已就绪（Hugging Face 缓存）' -ForegroundColor Green
        }
    } finally {
        Pop-Location
    }
} else {
    Write-Host '[OK] 跳过精排模型预取（未开 MEMORY_LOCAL_RERANK_ENABLED；需要时加 -FetchModels）' -ForegroundColor Green
}
if (-not (Test-Path (Join-Path $frontendDir 'node_modules'))) {
    Push-Location $frontendDir
    try {
        & npm install
        if ($LASTEXITCODE -ne 0) { Write-Host '[FAIL] npm install 失败' -ForegroundColor Red; exit 1 }
    } finally {
        Pop-Location
    }
} else {
    Write-Host '[OK] 前端 node_modules 已存在，跳过 npm install' -ForegroundColor Green
}

Write-Host '== 启动前后端 ==' -ForegroundColor Cyan
$uvPath = (Get-Command uv).Source
$backend = Start-Process -FilePath $uvPath `
    -ArgumentList 'run', 'python', '-m', 'uvicorn', 'aitester.main:app', '--host', '127.0.0.1', '--port', $backendPort, '--reload' `
    -WorkingDirectory $backendDir -NoNewWindow -PassThru
$npmCmd = if (Test-Cmd 'npm.cmd') { (Get-Command npm.cmd).Source } else { (Get-Command npm).Source }
$frontend = Start-Process -FilePath $npmCmd `
    -ArgumentList 'run', 'dev', '--', '--port', $frontendPort `
    -WorkingDirectory $frontendDir -NoNewWindow -PassThru

try {
    $okBackend = Wait-Http -Url "http://127.0.0.1:$backendPort/api/health" -TimeoutSec 60 -Label '后端'
    $okFrontend = Wait-Http -Url "http://localhost:$frontendPort/" -TimeoutSec 120 -Label '前端'
    if (-not ($okBackend -and $okFrontend)) { throw '服务未就绪' }

    Write-Host ''
    if ($listenHost -eq '0.0.0.0' -or $listenHost -eq '::') {
        Write-Host "AiTester 已就绪（监听 ${listenHost}:$frontendPort）：" -ForegroundColor Green
        Write-Host "  本机   http://localhost:$frontendPort" -ForegroundColor Green
        $localIp = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
            Select-Object -ExpandProperty IPAddress -First 1)
        if ($localIp) {
            Write-Host "  服务器 http://$($localIp[0]):$frontendPort" -ForegroundColor Green
        }
        Write-Host '  Ctrl+C 或按任意键停止' -ForegroundColor DarkGray
    } else {
        Write-Host "AiTester 已就绪：打开 http://localhost:$frontendPort （Ctrl+C 或按任意键停止）" -ForegroundColor Green
        Write-Host "       当前只监听 $listenHost，其他机器访问不到；需要对外时去掉 -ListenHost。" -ForegroundColor Yellow
    }
    $keyPolling = $true
    while ($true) {
        if ($keyPolling) {
            try {
                if ([Console]::KeyAvailable) { [Console]::ReadKey($true) | Out-Null; break }
            } catch { $keyPolling = $false }
        }
        $alive = @(Get-Process -Id $backend.Id, $frontend.Id -ErrorAction SilentlyContinue)
        if ($alive.Count -lt 2) {
            Write-Host '检测到子进程已退出，进行清理...' -ForegroundColor Yellow
            break
        }
        Start-Sleep -Milliseconds 500
    }
} finally {
    Stop-OwnServices
    Write-Host '前后端进程树已清理，脚本退出' -ForegroundColor Cyan
}
