#!/usr/bin/env bash
# 停止图库查看器
cd "$(dirname "$0")"
# 找出正在跑的 server.py 进程。
# 不用 ps -eo：那是 GNU 专有语法，macOS/BSD 的 ps 不认。
# 先试 GNU 风格，失败再退到 BSD 风格，两边都拿不到就返回空（视为没有实例）。
_server_pids() {
  ps -eo pid,args 2>/dev/null | grep 'scripts/server\.py' | grep -v grep | awk '{print $1}' \
    || ps ax 2>/dev/null | grep 'scripts/server\.py' | grep -v grep | awk '{print $1}'
}

for p in $(_server_pids); do
  kill "$p" 2>/dev/null && echo "已停止 $p"
done
command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock
# 端口记录只描述「上次实际监听的端口」，服务停了就没意义了
rm -f .server-port
