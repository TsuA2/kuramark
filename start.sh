#!/usr/bin/env bash
# 图库查看器启动脚本（唯一入口）
#
# 不做任何环境假设：Python 解释器、端口、监听地址都从 gallery.conf / 环境变量来。
# 原来的版本写死了 Termux 的 shebang 和 LD_LIBRARY_PATH，换台机器就跑不起来。
set -u
cd "$(dirname "$0")"

# 找出正在跑的 server.py 进程。
# 不用 ps -eo：那是 GNU 专有语法，macOS/BSD 的 ps 不认。
# 先试 GNU 风格，失败再退到 BSD 风格，两边都拿不到就返回空（视为没有实例）。
_server_pids() {
  ps -eo pid,args 2>/dev/null | grep 'scripts/server\.py' | grep -v grep | awk '{print $1}' \
    || ps ax 2>/dev/null | grep 'scripts/server\.py' | grep -v grep | awk '{print $1}'
}

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "找不到 $PY，请装 Python 3.8+ 或用 PYTHON=/path/to/python3 指定"
  exit 1
fi

# 首次运行：生成 gallery.conf（已存在则不覆盖）
"$PY" scripts/config.py --init >/dev/null 2>&1 || true

PORT="${PORT:-$("$PY" - <<'EOF'
import sys, os
sys.path.insert(0, os.path.join(os.getcwd(), 'scripts'))
try:
    from config import CFG
    print(CFG.port)
except Exception:
    print(8080)
EOF
)}"
HOST="${HOST:-$("$PY" - <<'EOF'
import sys, os
sys.path.insert(0, os.path.join(os.getcwd(), 'scripts'))
try:
    from config import CFG
    print(CFG.host)
except Exception:
    print('0.0.0.0')
EOF
)}"
PORT_TRIES="${PORT_TRIES:-20}"   # 顺延多少个端口就放弃
export PORT HOST

# 已有实例则先停掉
for p in $(_server_pids); do
  kill "$p" 2>/dev/null
done
sleep 1

# 端口被占用不退出，往后顺延找一个能用的。
# 顺延而不是报错退出：8080 经常被其他调试服务占着，每次手动指定端口太麻烦。
PICKED="$("$PY" - "$PORT" "$PORT_TRIES" <<'EOF'
import socket, sys
start, tries = int(sys.argv[1]), int(sys.argv[2])
for port in range(start, start + tries):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(('0.0.0.0', port))
    except OSError:
        continue
    finally:
        s.close()
    print(port)
    sys.exit(0)
sys.exit(1)
EOF
)" || PICKED=""

if [ -z "$PICKED" ]; then
  echo "❌ 端口 $PORT ~ $((PORT + PORT_TRIES - 1)) 全部被占用"
  echo "   看看是谁占的： ss -tlnp | grep -E ':(80[0-9][0-9])'"
  echo "   或指定别的起始端口： PORT=9000 bash start.sh"
  exit 1
fi

if [ "$PICKED" != "$PORT" ]; then
  echo "⚠️ 端口 $PORT 被占用，顺延到 $PICKED"
fi
PORT="$PICKED"
export PORT HOST
echo "$PORT" > .server-port

# Android/Termux 保活（没有这个命令就跳过，其它平台不受影响）
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock 2>/dev/null

echo "启动服务 http://127.0.0.1:$PORT"

# 动态枚举本机地址（WiFi 换网段、开热点、连 VPN 都会变，不写死）
"$PY" - "$PORT" <<'EOF' 2>/dev/null || true
import sys, os
sys.path.insert(0, os.path.join(os.getcwd(), 'scripts'))
try:
    import lanip
except Exception:
    sys.exit(0)
port = sys.argv[1]
urls = lanip.urls(int(port))
nonloop = [u for u in urls if not u.split('//')[1].startswith('127.')]
if nonloop:
    print('局域网访问（同一 WiFi 下用这些地址）:')
    for u in nonloop:
        print(f'  {u}')
else:
    print('⚠️ 没有检测到局域网地址，只能本机访问')
EOF

exec "$PY" scripts/server.py
