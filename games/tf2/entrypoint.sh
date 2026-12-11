#!/usr/bin/env bash
set -euo pipefail

MAP="${SRCDS_MAP:-ctf_2fort}"
MAXPLAYERS="${SRCDS_MAXPLAYERS:-24}"
TICKRATE="${SRCDS_TICKRATE:-66}"
HOSTNAME_CFG="${SRCDS_HOSTNAME:-QuickStart TF2 Server}"

mkdir -p "$SRCDS"

if [ "${UPDATE_ON_START:-1}" = "1" ] || [ ! -x "$SRCDS/srcds_run" ]; then
  echo "[entrypoint] 检查/下载 TF2 专用服务器 (app 232250) ..."
  "$STEAMCMD" \
    +force_install_dir "$SRCDS" \
    +login anonymous \
    +app_update 232250 validate \
    +quit
fi

echo "[entrypoint] 启动：map=$MAP maxplayers=$MAXPLAYERS tickrate=$TICKRATE"

# exec 让 srcds 成为 PID 1，docker stop 时能收到 SIGTERM 正常存档退出
exec "$SRCDS/srcds_run" \
  -game tf \
  -console \
  -port 27015 \
  +maxplayers "$MAXPLAYERS" \
  -tickrate "$TICKRATE" \
  +map "$MAP" \
  +sv_lan 0 \
  +hostname "$HOSTNAME_CFG"
