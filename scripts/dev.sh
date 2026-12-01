#!/usr/bin/env bash
# AiTester 一键安装并启动（macOS / Linux / WSL / Git Bash）
# 用法（仓库根或任意目录均可）：
#   bash scripts/dev.sh                       # 默认对外监听，可用服务器 IP 访问
#   bash scripts/dev.sh --host 127.0.0.1      # 只允许本机访问
#   FRONTEND_PORT=5175 bash scripts/dev.sh
#   BACKEND_PORT=8010 FRONTEND_PORT=5175 bash scripts/dev.sh   # 端口被占用时换端口
#   FETCH_MODELS=1 bash scripts/dev.sh   # 环境搭建时预取记忆层本地精排模型（约 450MB）
#
# 监听地址默认 0.0.0.0，可从其他机器用 http://<服务器IP>:15173 访问；
# 后端仍只绑 127.0.0.1，由前端 vite 代理 /api，只有前端端口对外。
# 若本机缺少 uv / Node.js，会先自动安装再拉起前后端。
# Ctrl+C 停止并清理本脚本拉起的进程树。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# systemd 等非交互环境下 HOME 可能缺失，此时按当前用户解析主目录（nvm/uv 都在家目录下）
if [[ -z "${HOME:-}" ]]; then
  HOME="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6 || true)"
  [[ -n "$HOME" ]] || HOME="$(cd ~ 2>/dev/null && pwd || echo /root)"
  export HOME
fi
BACKEND_DIR="$ROOT/backend"
FRONTEND_DIR="$ROOT/frontend"
BACKEND_PORT="${BACKEND_PORT:-18000}"
FRONTEND_PORT="${FRONTEND_PORT:-15173}"
# 监听地址：默认 0.0.0.0（任何机器的浏览器都能用服务器 IP 打开）。
# 只想本机访问时用 --host 127.0.0.1 或 HOST=127.0.0.1。
HOST="${HOST:-0.0.0.0}"

# vite 5 需要 Node >= 18（用了顶层 await）
NODE_MIN_MAJOR=18

BACKEND_PID=""
FRONTEND_PID=""

log()  { printf '%s\n' "$*"; }
ok()   { printf '[OK] %s\n' "$*"; }
info() { printf '[..] %s\n' "$*"; }
fail() { printf '[FAIL] %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
用法: bash scripts/dev.sh [选项]

默认对外监听 0.0.0.0，用 http://<服务器IP>:15173 即可访问。

选项:
  --host <地址>         指定监听地址，如 0.0.0.0 / 10.168.112.17 / 127.0.0.1
  -h, --help            显示本帮助

也可用环境变量：HOST、BACKEND_PORT、FRONTEND_PORT、FETCH_MODELS
示例:
  bash scripts/dev.sh                       # 默认对外监听
  bash scripts/dev.sh --host 127.0.0.1      # 只允许本机访问
  BACKEND_PORT=8010 FRONTEND_PORT=5175 bash scripts/dev.sh
EOF
}

# 参数与环境变量等价，参数优先
while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)
      [[ $# -ge 2 ]] || fail "--host 需要一个地址，例如 --host 0.0.0.0"
      HOST="$2"; shift 2 ;;
    --host=*) HOST="${1#*=}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) fail "未知参数: $1（用 --help 查看用法）" ;;
  esac
done

if [[ -z "${HOST:-}" ]]; then
  fail "--host 地址不能为空"
fi
# 后端端口可能在参数之外被环境变量改过，代理目标以最终值为准
export VITE_PROXY_TARGET="http://127.0.0.1:${BACKEND_PORT}"

# PATH 上的 node 是否满足最低版本（找不到或不达标都算 false）
node_ok_on_path() {
  command -v node >/dev/null 2>&1 || return 1
  local major
  major="$(node -v 2>/dev/null | sed 's/^v//; s/\..*//')"
  [[ -n "$major" ]] || return 1
  (( major >= NODE_MIN_MAJOR ))
}

refresh_path() {
  # 官方 uv 安装目录 + 常见 Node 路径
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:$PATH"
  if [[ -d /opt/homebrew/bin ]]; then
    export PATH="/opt/homebrew/bin:$PATH"
  fi
  # nvm / fnm（若已装）：NVM_DIR 未设置时官方默认是 ~/.nvm
  if [[ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ]]; then
    export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
    # shellcheck disable=SC1091
    . "$NVM_DIR/nvm.sh"
  fi
  if command -v fnm >/dev/null 2>&1; then
    eval "$(fnm env)"
  fi
  # systemd 启动时没有交互式 shell 的 nvm 别名，source nvm.sh 也未必切到目标版本。
  # 兜底：把 nvm 下版本号最高的 Node 目录直接塞到 PATH 最前面（满足最低版本要求才用）。
  if ! node_ok_on_path; then
    local nvm_bin candidate best=""
    for nvm_bin in "${NVM_DIR:-$HOME/.nvm}"/versions/node/*/bin; do
      [[ -x "$nvm_bin/node" ]] || continue
      candidate="$("$nvm_bin/node" -v 2>/dev/null | sed 's/^v//; s/\..*//')"
      [[ -n "$candidate" ]] || continue
      (( candidate >= NODE_MIN_MAJOR )) || continue
      best="$nvm_bin"    # 通配按版本升序，最后命中的即最高版
    done
    if [[ -n "$best" ]]; then
      export PATH="$best:$PATH"
    fi
  fi
}

have() { command -v "$1" >/dev/null 2>&1; }

# sudo 会把 HOME 改成 /root、PATH 换成 secure_path，于是 nvm 装的 node 找不到、
# 只能命中系统自带的旧版（apt 的 v12），表现为「明明 node -v 是 v26，脚本却报 v12」。
# 本项目是普通用户的前后端开发服务，不需要 root；以 root 跑就明确拦下，避免环境错乱。
ensure_not_root() {
  if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
    echo "[FAIL] 请不要用 sudo / root 运行本脚本。" >&2
    echo "       本项目只需要普通用户权限，sudo 会切换 HOME/PATH，导致找不到 nvm 装的 Node。" >&2
    echo "       正确用法：bash scripts/dev.sh" >&2
    echo "       若确需提权（如首次自动安装 Node/uv），请单独执行那条安装命令。" >&2
    exit 1
  fi
}

# 之前用 sudo 跑过一次，会留下 root 所有的 .venv / node_modules，普通用户随后无权读写，
# uv/npm 只会抛晦涩的 "Permission denied"。这里提前探查并给出可直接执行的修复命令。
# 用「实际可读可写可执行」判断而非单纯看属主，避免组权限仍可用时误报。
ensure_owner() {
  local path="$1" label="$2"
  [[ -e "$path" ]] || return 0
  if [[ -r "$path" && -w "$path" && -x "$path" ]]; then
    return 0
  fi
  local owner
  owner="$(stat -c '%U' "$path" 2>/dev/null || stat -f '%Su' "$path" 2>/dev/null || echo '其他用户')"
  fail "$label 当前用户 $(id -un) 无权读写（属主 ${owner}，通常是之前用 sudo 运行留下的）。
  修复（二选一）：
    sudo chown -R $(id -un):$(id -gn) \"$ROOT/backend\" \"$ROOT/frontend\"
    sudo rm -rf \"$path\"   # 删掉后重新运行本脚本会自动重建"
}

ensure_uv() {
  refresh_path
  if have uv; then
    ok "已找到 uv: $(command -v uv)"
    return
  fi
  info "未找到 uv，正在安装（官方安装脚本）..."
  if ! have curl; then
    fail "需要 curl 才能安装 uv，请先安装 curl"
  fi
  curl -LsSf https://astral.sh/uv/install.sh | sh
  refresh_path
  if ! have uv; then
    fail "uv 已安装但当前会话仍找不到命令，请重新打开终端后再试（确认 ~/.local/bin 在 PATH）"
  fi
  ok "uv 安装完成: $(command -v uv)"
}

# vite 5 用了顶层 await（vite/bin/vite.js），Node < 18 会报
# "SyntaxError: Unexpected reserved word"。这里取主版本号判断。
node_major() {
  local v
  v="$(node -v 2>/dev/null || true)"
  v="${v#v}"
  printf '%s' "${v%%.*}"
}

check_node_version() {
  local major
  major="$(node_major)"
  if [[ -z "$major" ]]; then
    fail "无法读取 Node.js 版本（node -v 无输出），请重新安装 Node.js LTS：https://nodejs.org/"
  fi
  if (( major < NODE_MIN_MAJOR )); then
    local found other
    found="$(command -v node || echo 'node')"
    # 常见坑：PATH 里 /usr/bin 排在 nvm 前面，命中了 apt 自带的旧版
    other=""
    for other in "$HOME/.nvm/versions/node"/*/bin/node /usr/local/bin/node; do
      [[ -x "$other" ]] || continue
      local om; om="$("$other" -v 2>/dev/null | sed 's/^v//; s/\..*//')"
      [[ -n "$om" ]] && (( om >= NODE_MIN_MAJOR )) || continue
      other="$other"; break
    done
    fail "Node.js 版本过低（当前 $(node -v 2>/dev/null || echo v?) 位于 ${found}，vite 5 需要 >= v${NODE_MIN_MAJOR}）。
  本机已有可用版本：${other:-未找到}
  处理方式：
  1) 若用 nvm：nvm install --lts && nvm use --lts，然后重新执行本脚本（不要再加 sudo）
  2) 若上面显示的可用版本不在 PATH 首位，把它所在目录放到 PATH 前面
  3) 都没有则从 https://nodejs.org/ 安装 LTS（apt/yum 自带的 node 通常过旧，建议 NodeSource）"
  fi
}

ensure_node() {
  refresh_path
  if have node && have npm; then
    check_node_version
    ok "已找到 Node.js $(node -v) / npm $(npm -v)"
    return
  fi
  info "未找到 Node.js / npm，尝试自动安装..."

  if have brew; then
    info "使用 Homebrew 安装 node..."
    brew install node
  elif have apt-get; then
    # 发行版仓库的 nodejs 常常过旧（如 Ubuntu 22.04 是 v12），会直接卡在 vite 启动。
    # 优先用 NodeSource 装 LTS 20；装不上再退回仓库版本（随后仍会被版本校验拦下并给出指引）。
    info "使用 NodeSource 安装 Node.js 20 LTS..."
    if have sudo; then
      if curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash - && sudo apt-get install -y nodejs; then
        :
      else
        info "NodeSource 安装失败，退回 apt 仓库版本（可能过旧）..."
        sudo apt-get update -y
        sudo apt-get install -y nodejs npm || true
      fi
    else
      fail "需要 sudo 才能用 apt 安装 Node.js，请先安装 Node.js LTS：https://nodejs.org/"
    fi
  elif have dnf; then
    info "使用 NodeSource 安装 Node.js 20 LTS..."
    if have sudo; then
      if curl -fsSL https://rpm.nodesource.com/setup_20.x | sudo bash - && sudo dnf install -y nodejs; then
        :
      else
        info "NodeSource 安装失败，退回 dnf 仓库版本（可能过旧）..."
        sudo dnf install -y nodejs npm || true
      fi
    else
      fail "需要 sudo 才能用 dnf 安装 Node.js，请先安装 Node.js LTS：https://nodejs.org/"
    fi
  elif have yum; then
    info "使用 NodeSource 安装 Node.js 20 LTS..."
    if have sudo; then
      if curl -fsSL https://rpm.nodesource.com/setup_20.x | sudo bash - && sudo yum install -y nodejs; then
        :
      else
        info "NodeSource 安装失败，退回 yum 仓库版本（可能过旧）..."
        sudo yum install -y nodejs npm || true
      fi
    else
      fail "需要 sudo 才能用 yum 安装 Node.js，请先安装 Node.js LTS：https://nodejs.org/"
    fi
  elif have pacman; then
    info "使用 pacman 安装 nodejs npm..."
    if have sudo; then
      sudo pacman -Sy --noconfirm nodejs npm
    else
      fail "需要 sudo 才能用 pacman 安装 Node.js，请先安装 Node.js LTS：https://nodejs.org/"
    fi
  else
    fail "无法自动安装 Node.js（未找到 brew/apt/dnf/yum/pacman）。请安装 Node.js LTS：https://nodejs.org/"
  fi

  refresh_path
  if ! have node || ! have npm; then
    fail "Node.js 已安装但当前会话仍找不到 node/npm，请重新打开终端后再试"
  fi
  check_node_version
  ok "Node.js 安装完成: $(node -v) / $(npm -v 2>/dev/null || echo '')"
}

ensure_env_file() {
  local example="$BACKEND_DIR/.env.example"
  local envfile="$BACKEND_DIR/.env"
  if [[ -f "$example" && ! -f "$envfile" ]]; then
    cp "$example" "$envfile"
    ok "已从 backend/.env.example 生成 backend/.env（可按需填写种子 Key）"
  fi
}

# 返回监听某端口的 PID 列表（空则无）
port_owners() {
  local port="$1"
  if have lsof; then
    lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true
  elif have ss; then
    ss -ltnp "sport = :$port" 2>/dev/null \
      | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' | sort -u || true
  elif have fuser; then
    fuser -n tcp "$port" 2>/dev/null | tr -s ' ' '\n' | grep -E '^[0-9]+$' || true
  else
    return 0
  fi
}

# 判断 PID 是否属于本项目服务（命令行含 backend/frontend 路径）
is_our_service() {
  local pid="$1"
  local cmd
  cmd="$(ps -p "$pid" -o args= 2>/dev/null || true)"
  [[ -z "$cmd" ]] && return 1
  case "$cmd" in
    *"$BACKEND_DIR"*|*"$FRONTEND_DIR"*|*"scripts/dev.sh"*) return 0 ;;
  esac
  # 向上追溯父进程（uvicorn --reload 子进程可能不含路径）
  local ppid cur="$pid" depth=0
  while [[ $depth -lt 8 ]]; do
    ppid="$(ps -p "$cur" -o ppid= 2>/dev/null | tr -d ' ' || true)"
    [[ -z "$ppid" || "$ppid" == "0" || "$ppid" == "1" ]] && break
    cmd="$(ps -p "$ppid" -o args= 2>/dev/null || true)"
    case "$cmd" in
      *"$BACKEND_DIR"*|*"$FRONTEND_DIR"*|*"scripts/dev.sh"*) return 0 ;;
    esac
    cur="$ppid"
    depth=$((depth + 1))
  done
  return 1
}

kill_tree() {
  local pid="$1"
  [[ -z "$pid" ]] && return 0
  if ! kill -0 "$pid" 2>/dev/null; then
    return 0
  fi
  # 先杀子进程再杀自身
  local kids
  kids="$(ps -o pid= --ppid "$pid" 2>/dev/null || true)"
  local kid
  for kid in $kids; do
    kill_tree "$kid"
  done
  kill -TERM "$pid" 2>/dev/null || true
  sleep 0.2
  kill -KILL "$pid" 2>/dev/null || true
}

clear_port() {
  local port="$1" label="$2"
  local deadline=$((SECONDS + 30))
  local killed=0
  while true; do
    local owners
    owners="$(port_owners "$port")"
    if [[ -z "${owners//[$'\t\r\n ']/}" ]]; then
      if [[ $killed -eq 1 ]]; then
        ok "$label 端口 $port 残留进程已清理"
      fi
      return 0
    fi
    local oid
    for oid in $owners; do
      if ! kill -0 "$oid" 2>/dev/null; then
        continue
      fi
      local name
      name="$(ps -p "$oid" -o comm= 2>/dev/null || echo unknown)"
      if is_our_service "$oid"; then
        info "端口 $port 残留 $label 服务，结束进程树：$name (PID: $oid)"
        kill_tree "$oid"
        killed=1
      else
        fail "$label 需要的端口 $port 被非本项目进程占用（$name, PID: $oid）。为避免误杀不会自动结束；后端可用 BACKEND_PORT=xxxx、前端可用 FRONTEND_PORT=xxxx 换端口。"
      fi
    done
    if [[ $SECONDS -ge $deadline ]]; then
      fail "$label 端口 $port 占用进程消失后 30 秒内仍未释放"
    fi
    sleep 0.5
  done
}

wait_http() {
  local url="$1" timeout_sec="$2" label="$3"
  local deadline=$((SECONDS + timeout_sec))
  while [[ $SECONDS -lt $deadline ]]; do
    if have curl; then
      if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
        ok "$label 已就绪: $url"
        return 0
      fi
    elif have wget; then
      if wget -q -T 2 -O /dev/null "$url" 2>/dev/null; then
        ok "$label 已就绪: $url"
        return 0
      fi
    else
      # 无 curl/wget 时退化为端口监听检测
      local port_guess
      port_guess="$(printf '%s' "$url" | sed -n 's/.*:\([0-9][0-9]*\).*/\1/p')"
      if [[ -n "$port_guess" && -n "$(port_owners "$port_guess" | head -n1)" ]]; then
        ok "$label 端口已监听（未检测到 curl/wget，跳过 HTTP 校验）: $url"
        return 0
      fi
    fi
    sleep 0.5
  done
  log "[FAIL] $label 启动超时（${timeout_sec} 秒）: $url"
  return 1
}

cleanup() {
  info "正在清理前后端进程树..."
  [[ -n "$BACKEND_PID" ]] && kill_tree "$BACKEND_PID"
  [[ -n "$FRONTEND_PID" ]] && kill_tree "$FRONTEND_PID"
  # 兜底：清理仍占端口且属于本项目的进程
  local p oid
  for p in "$BACKEND_PORT" "$FRONTEND_PORT"; do
    for oid in $(port_owners "$p"); do
      if is_our_service "$oid"; then
        kill_tree "$oid"
      fi
    done
  done
  ok "前后端进程树已清理，脚本退出"
}

trap cleanup EXIT INT TERM

log "== 检查 / 安装运行环境 =="
ensure_not_root
ensure_uv
ensure_node
ensure_env_file

clear_port "$BACKEND_PORT" "后端"
clear_port "$FRONTEND_PORT" "前端"

log "== 安装项目依赖 =="
ensure_owner "$BACKEND_DIR/.venv" "后端虚拟环境 backend/.venv"
ensure_owner "$FRONTEND_DIR/node_modules" "前端依赖 frontend/node_modules"
(
  cd "$BACKEND_DIR"
  # uv 可按需拉取 Python>=3.11，无需本机预装
  uv sync
) || fail "后端依赖安装失败（uv sync）。若提示 Permission denied，多为之前用 sudo 运行留下的属主问题，可删掉 backend/.venv 后重跑；离线环境请检查网络或本地 lib/ 下的 wheel。"

# 记忆层本地精排模型：hy-memory 的 MEMORY_LOCAL_RERANK_ENABLED 开启时必须在 client 初始化前就位
# （加载失败即 fail-closed）。默认不下载——精排默认关，450MB 不该成为所有人的首装成本。
if [[ "${FETCH_MODELS:-0}" == "1" ]] || [[ "${MEMORY_LOCAL_RERANK_ENABLED:-}" =~ ^([1tT][rR][uU][eE]|1|yes|on)$ ]]; then
  info "预取本地精排模型 nreimers/mmarco-mMiniLMv2-L6-H384-v1（约 450MB，首次才下载）..."
  if ( cd "$BACKEND_DIR" && uv run python -c 'from huggingface_hub import snapshot_download; print(snapshot_download("nreimers/mmarco-mMiniLMv2-L6-H384-v1"))' ); then
    ok "精排模型已就绪（Hugging Face 缓存）"
  else
    printf '[WARN] 模型预取失败：离线环境请手动放置，并把 MEMORY_LOCAL_RERANK_MODEL 设为该本地目录\n' >&2
  fi
else
  ok "跳过精排模型预取（未开 MEMORY_LOCAL_RERANK_ENABLED；需要时用 FETCH_MODELS=1）"
fi
# 前端依赖：只在「没装过」或「package.json / package-lock.json 比上次安装更新」时才装。
# 只看目录是否存在会漏掉 git pull 后新增依赖的情况（vite 会直接报找不到模块）。
# npm 每次安装都会写 node_modules/.package-lock.json，用它当安装时间戳。
frontend_deps_stale() {
  local nm="$FRONTEND_DIR/node_modules"
  local stamp="$nm/.package-lock.json"
  [[ -d "$nm" ]] || return 0          # 没装过 -> 需要装
  [[ -f "$stamp" ]] || return 0        # 没有标记（手工拷来的 node_modules）-> 装一次校准
  # 依赖清单比安装记录新 -> 需要装
  [[ "$FRONTEND_DIR/package.json" -nt "$stamp" ]] && return 0
  [[ "$FRONTEND_DIR/package-lock.json" -nt "$stamp" ]] && return 0
  return 1
}

if frontend_deps_stale; then
  info "前端依赖有变化（或首次安装），执行 npm install ..."
  (
    cd "$FRONTEND_DIR"
    npm install
  ) || fail "前端依赖安装失败（npm install）。若提示权限错误，可删掉 frontend/node_modules 后重跑。"
else
  ok "前端依赖已是最新，跳过 npm install"
fi

log "== 启动前后端 =="
# 前端 vite 绑定 HOST：默认 0.0.0.0，用服务器 IP 即可访问；--host 127.0.0.1 则仅本机
export VITE_HOST="$HOST"
(
  cd "$BACKEND_DIR"
  uv run python -m uvicorn aitester.main:app --host 127.0.0.1 --port "$BACKEND_PORT" --reload
) &
BACKEND_PID=$!

(
  cd "$FRONTEND_DIR"
  npm run dev -- --port "$FRONTEND_PORT"
) &
FRONTEND_PID=$!

ok_backend=0
ok_frontend=0
if wait_http "http://127.0.0.1:${BACKEND_PORT}/api/health" 60 "后端"; then
  ok_backend=1
fi
if wait_http "http://localhost:${FRONTEND_PORT}/" 120 "前端"; then
  ok_frontend=1
fi
if [[ $ok_backend -ne 1 || $ok_frontend -ne 1 ]]; then
  # 细分失败原因：进程已退出（多半是启动报错）与仍在跑但不可达要分开说，否则只看到「服务未就绪」无从下手
  if [[ $ok_frontend -ne 1 ]] && ! kill -0 "$FRONTEND_PID" 2>/dev/null; then
    log "" >&2
    fail "前端进程已退出，请查看上方报错。常见原因：Node.js 版本过低（需 >= 18）、端口 ${FRONTEND_PORT} 被占用，或 node_modules 与当前 Node 版本不匹配（可删掉 frontend/node_modules 重跑）"
  fi
  if [[ $ok_backend -ne 1 ]] && ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    log "" >&2
    fail "后端进程已退出，请查看上方报错（常见原因：端口 ${BACKEND_PORT} 被占用，或依赖未装好可重跑 uv sync）"
  fi
  fail "服务未就绪（后端$([[ $ok_backend -eq 1 ]] && echo '已起' || echo '未起')，前端$([[ $ok_frontend -eq 1 ]] && echo '已起' || echo '未起')）"
fi

log ""
if [[ "$HOST" == "0.0.0.0" || "$HOST" == "::" ]]; then
  ok "AiTester 已就绪（监听 ${HOST}:${FRONTEND_PORT}）："
  ok "  本机   http://localhost:${FRONTEND_PORT}"
  # 探测本机对外 IP：Linux 用 ip，其他用 hostname，Windows 兜底 ipconfig；
  # 命令取不到时靠 `|| true` 兜住，避免 set -e 因探测失败直接退出
  server_ip=""
  if have ip; then
    server_ip="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.*src \([0-9.]*\).*/\1/p' | head -n1 || true)"
  fi
  if [[ -z "$server_ip" ]] && have hostname; then
    server_ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  fi
  if [[ -z "$server_ip" ]]; then
    server_ip="$(ipconfig 2>/dev/null | sed -n 's/.*IPv4[^:]*: *\([0-9.]*\).*/\1/p' | head -n1 || true)"
  fi
  if [[ -n "$server_ip" ]]; then
    ok "  服务器 http://${server_ip}:${FRONTEND_PORT}"
  else
    info "未自动探测到对外 IP，请用服务器公网/内网地址加端口 ${FRONTEND_PORT} 访问"
  fi
  info "Ctrl+C 停止"
else
  ok "AiTester 已就绪：打开 http://localhost:${FRONTEND_PORT} （Ctrl+C 停止）"
  info "当前只监听 ${HOST}，其他机器访问不到；需要对外时去掉 --host 或改 HOST=0.0.0.0"
fi

# 等待任一子进程退出
while kill -0 "$BACKEND_PID" 2>/dev/null && kill -0 "$FRONTEND_PID" 2>/dev/null; do
  sleep 0.5
done
info "检测到子进程已退出，进行清理..."
