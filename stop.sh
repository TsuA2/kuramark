#!/usr/bin/env bash
# 停止图库查看器
cd "$(dirname "$0")"
for p in $(ps -eo pid,args 2>/dev/null | grep 'scripts/server\.py' | grep -v grep | awk '{print $1}'); do
  kill "$p" 2>/dev/null && echo "已停止 $p"
done
command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock
# 端口记录只描述「上次实际监听的端口」，服务停了就没意义了
rm -f .server-port
