#!/usr/bin/env bash
# 标记目录：bash mark.sh <目录> [名称]
# 之后 index_lib.py 会把该目录（含子目录的标记语义见 README）纳入索引
cd "$(dirname "$0")"
exec "${PYTHON:-python3}" scripts/discover.py mark "$@"
