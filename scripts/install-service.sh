#!/usr/bin/env bash
# 将 AiTester 安装为 systemd 服务：开机自启、后台常驻、关掉 SSH/终端不影响。
#
# 用法（普通用户执行，脚本内部需要 sudo 时才提权）：
#   sudo bash scripts/install-service.sh                 # 安装并立即启动
#   sudo bash scripts/install-service.sh --uninstall     # 停止并移除
#   sudo bash scripts/install-service.sh --user qf       # 指定运行用户（默认 sudo 的发起者）
#   sudo bash scripts/install-service.sh --port 15173    # 指定前端端口（默认 15173）
#
# 其余可调项用环境变量：BACKEND_PORT、FRONTEND_PORT、HOST。
#
# 说明：服务以普通用户身份运行（本项目不需要 root）。systemd 用的是干净环境，
# 脚本里的 HOME/PATH/nvm 探测会自动兜底，不需要在服务文件里写死 nvm 路径。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="aitester"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

info() { printf '[..] %s\n' "$*"; }
ok()   { printf '[OK] %s\n' "$*"; }
fail() { printf '[FAIL] %s\n' "$*" >&2; exit 1; }

RUN_USER="${SUDO_USER:-$(id -un)}"
UNINSTALL=0
FRONTEND_PORT="${FRONTEND_PORT:-15173}"
BACKEND_PORT="${BACKEND_PORT:-18000}"
LISTEN_HOST="${HOST:-0.0.0.0}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --uninstall) UNINSTALL=1; shift ;;
    --user) [[ $# -ge 2 ]] || fail "--user 需要一个用户名"; RUN_USER="$2"; shift 2 ;;
    --port) [[ $# -ge 2 ]] || fail "--port 需要一个端口号"; FRONTEND_PORT="$2"; shift 2 ;;
    -h|--help)
      awk 'NR>1 && /^#/ { sub(/^# ?/, ""); print; next } NR>1 { exit }' "${BASH_SOURCE[0]}"
      exit 0 ;;
    *) fail "未知参数: $1" ;;
  esac
done

# 需要 root 才能写 /etc/systemd/system 并操作 systemctl
if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  fail "需要 root 权限写 systemd 配置，请用：sudo bash scripts/install-service.sh"
fi

if [[ "$UNINSTALL" -eq 1 ]]; then
  if [[ -f "$SERVICE_FILE" ]]; then
    systemctl stop "$SERVICE_NAME" 2>/dev/null || true
    systemctl disable "$SERVICE_NAME" 2>/dev/null || true
    rm -f "$SERVICE_FILE"
    systemctl daemon-reload
    ok "已移除 ${SERVICE_NAME} 服务"
  else
    info "未找到 ${SERVICE_FILE}，无需移除"
  fi
  exit 0
fi

command -v systemctl >/dev/null 2>&1 || fail "未找到 systemctl，本机可能不是 systemd 系统（如容器）。请改用 nohup/screen 方式后台运行。"

id "$RUN_USER" >/dev/null 2>&1 || fail "用户不存在：${RUN_USER}"
USER_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
[[ -n "$USER_HOME" && -d "$USER_HOME" ]] || fail "无法确定用户 ${RUN_USER} 的主目录"

# 端口/项目目录写进服务文件；监听地址用 --host 传给 dev.sh
info "项目目录：${ROOT}"
info "运行用户：${RUN_USER}（HOME=${USER_HOME}）"
info "监听：${LISTEN_HOST}，前端端口 ${FRONTEND_PORT}，后端端口 ${BACKEND_PORT}"

cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=AiTester (frontend + backend dev services)
After=network-online.target
Wants=network-online.target
# 配置错误（如 Node 版本过低）时别无限重启：5 分钟内超过 6 次就停下，强制人工介入
StartLimitIntervalSec=300
StartLimitBurst=6

[Service]
Type=simple
# 以普通用户运行：本项目不需要 root，也能避免 root 属主污染 .venv/node_modules
User=${RUN_USER}
Group=$(id -gn "$RUN_USER")
WorkingDirectory=${ROOT}
# 显式给出 HOME 与 PATH：systemd 不读 .bashrc，nvm 装的 node 需要靠脚本自行探测，
# 这里把常见位置先垫上，脚本内部还会再兜底一次
Environment=HOME=${USER_HOME}
Environment=PATH=${USER_HOME}/.local/bin:${USER_HOME}/.cargo/bin:/usr/local/bin:/usr/bin:/bin
Environment=BACKEND_PORT=${BACKEND_PORT}
Environment=FRONTEND_PORT=${FRONTEND_PORT}
Environment=HOST=${LISTEN_HOST}
# dev.sh 是前台进程（同时管理前后端两个子进程），交给 systemd 托管
# 用 bash 显式调用，避免文件缺可执行位时 203/EXEC
ExecStart=/bin/bash ${ROOT}/scripts/dev.sh
# 停止时向整个进程组发信号，确保前后端都被带走
KillMode=control-group
KillSignal=SIGINT
TimeoutStopSec=30
# 子进程异常退出后继续拉起（systemctl stop 属于主动停止，不会触发重启）
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

chmod 644 "$SERVICE_FILE"
systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null
ok "已安装并设置开机自启：${SERVICE_FILE}"
systemctl restart "$SERVICE_NAME"
sleep 3

if systemctl is-active --quiet "$SERVICE_NAME"; then
  ok "服务已启动"
else
  printf '[WARN] 服务未处于活动状态，查看日志：\n' >&2
  journalctl -u "$SERVICE_NAME" -n 40 --no-pager >&2 || true
fi

IP=""
if command -v ip >/dev/null 2>&1; then
  IP="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.*src \([0-9.]*\).*/\1/p' | head -n1 || true)"
fi
printf '\n查看状态：systemctl status %s\n' "$SERVICE_NAME"
printf '实时日志：journalctl -u %s -f\n' "$SERVICE_NAME"
printf '重启：    systemctl restart %s\n' "$SERVICE_NAME"
printf '停止：    systemctl stop %s\n' "$SERVICE_NAME"
printf '卸载：    sudo bash scripts/install-service.sh --uninstall\n'
[[ -n "$IP" ]] && printf '访问地址：http://%s:%s\n' "$IP" "$FRONTEND_PORT"
