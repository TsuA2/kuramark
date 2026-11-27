#!/usr/bin/env bash
# 增量刷新：按标记文件扫描 + 标签翻译归一 + 补缩略图
set -u
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"

echo "== 1/5 查看当前标记目录 =="
"$PY" scripts/discover.py list

echo "== 2/5 扫描索引 =="
"$PY" scripts/index_lib.py "$@"

# 重要：index_lib.py 会从 tags.db 重新导入标签，把归一一过的别名又写回来，
# 所以翻译归一必须在它之后跑。顺序错了别名（多语言写法）就会重新出现，
# 界面上表现为同一个标签出现两三条。
echo "== 3/5 标签翻译 + 同义归一 =="
"$PY" scripts/import_translations.py

echo "== 4/5 补回 tags.db 里没有的作品 =="
"$PY" scripts/import_manual_illust.py

echo "== 5/5 补缩略图 =="
"$PY" scripts/make_thumbs.py
