#!/usr/bin/env bash
# Health Finwealth — bật dịch vụ (web + MCP, cổng MCP_PORT trong mcp/.env) sau khi khởi động máy.
#   ./start.sh        bật (hoặc khởi động lại)
#   ./start.sh stop   dừng
# Dữ liệu: mcp/data/family.db (mã hoá bằng HF_DB_KEY trong mcp/.env — mất khoá là mất dữ liệu).
# AI đọc phiếu trên máy: mở LM Studio, nạp model đọc ảnh, bật Developer → Start Server (không bắt buộc).
set -euo pipefail
cd "$(dirname "$0")"

WEB_LOG=run-local/web.log
PID_FILE=run-local/web.pid
mkdir -p run-local

stop_web() {
  if [[ -f $PID_FILE ]] && kill -0 "$(cat $PID_FILE)" 2>/dev/null; then
    kill "$(cat $PID_FILE)" && echo "Đã dừng Health Finwealth."
  fi
  rm -f "$PID_FILE"
}

if [[ ${1:-} == stop || ${1:-} == stop-web ]]; then
  stop_web
  exit 0
fi

stop_web
cd mcp
setsid nohup .venv/bin/python -m health_finwealth.web >"../$WEB_LOG" 2>&1 </dev/null &
echo $! >"../$PID_FILE"
cd ..
host=$(grep '^MCP_HOST=' mcp/.env | cut -d= -f2); port=$(grep '^MCP_PORT=' mcp/.env | cut -d= -f2)
for _ in $(seq 1 20); do
  curl -s -o /dev/null "http://$host:$port/dang-nhap" && { echo "Health Finwealth: http://$host:$port  (MCP: /mcp)"; exit 0; }
  sleep 1
done
echo "Health Finwealth chưa lên — xem $WEB_LOG"; exit 1
