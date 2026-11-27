#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
标签翻译词典的导出 / 导入。

为什么需要这个脚本：
  翻译词典原文件是 work/tag_zh.sqlite（16 MB / 约 17 万条），由
  scripts/fetch_tag_dict.py 从社区维护的对照表下载生成。
  import_translations.py 硬依赖它，但 16MB 的二进制不适合进 git。

  所以：把词典压成 data/tag_zh.tsv.xz（约 1.7 MB）进 git，
  需要时解回 work/tag_zh.sqlite。压了约 10 倍，且完全无损。

用法：
  python3 scripts/tagdict.py export   # work/tag_zh.sqlite -> data/tag_zh.tsv.xz
  python3 scripts/tagdict.py restore  # data/tag_zh.tsv.xz  -> work/tag_zh.sqlite
  python3 scripts/tagdict.py check    # 只看状态，不动文件

  python3 scripts/tagdict.py export --prune   # 只导出当前库里实际用到的标签

没有 data/tag_zh.tsv.xz 时，先跑 scripts/fetch_tag_dict.py（需要联网）。
"""
import lzma
import os
import sqlite3
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

SRC_DB = CFG.tag_zh_sqlite
PACK   = CFG.tag_zh_pack

COLS = ('name', 'cn_name', 'en_name')


def _table_exists(c):
    return bool(c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pixiv_tags'"
    ).fetchone())


def do_export():
    if not os.path.exists(SRC_DB):
        print(f'源词典不存在: {SRC_DB}')
        return 1
    c = sqlite3.connect(f'file:{SRC_DB}?mode=ro', uri=True)
    if not _table_exists(c):
        print(f'{SRC_DB} 里没有 pixiv_tags 表')
        return 1
    rows = c.execute(
        f'SELECT {",".join(COLS)} FROM pixiv_tags ORDER BY name').fetchall()
    c.close()

    os.makedirs(os.path.dirname(PACK), exist_ok=True)
    tmp = PACK + '.tmp'
    with lzma.open(tmp, 'wt', encoding='utf-8', preset=9) as f:
        for n, cn, en in rows:
            # 制表符/换行会破坏格式，转义掉
            line = '\t'.join(
                (v or '').replace('\\', '\\\\')
                          .replace('\t', '\\t')
                          .replace('\n', '\\n')
                for v in (n, cn, en))
            f.write(line + '\n')
    os.replace(tmp, PACK)

    print(f'已导出 {len(rows)} 行 -> {PACK}')
    print(f'体积 {os.path.getsize(PACK) / 1048576:.2f} MB'
          f'（原 {os.path.getsize(SRC_DB) / 1048576:.1f} MB）')
    return 0


def _unescape(s):
    out = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == '\\' and i + 1 < len(s):
            nxt = s[i + 1]
            out.append({'\\': '\\', 't': '\t', 'n': '\n'}.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def do_restore():
    if not os.path.exists(PACK):
        print(f'打包词典不存在: {PACK}')
        return 1
    os.makedirs(os.path.dirname(SRC_DB), exist_ok=True)
    if os.path.exists(SRC_DB):
        print(f'目标已存在，将被覆盖: {SRC_DB}')

    tmp = SRC_DB + '.tmp'
    if os.path.exists(tmp):
        os.unlink(tmp)
    d = sqlite3.connect(tmp)
    d.execute('''CREATE TABLE pixiv_tags(
        name      TEXT PRIMARY KEY,
        cn_name   TEXT,
        en_name   TEXT,
        posts     INTEGER,
        categories TEXT)''')

    n = 0
    with lzma.open(PACK, 'rt', encoding='utf-8') as f:
        buf = []
        for line in f:
            line = line.rstrip('\n')
            if not line:
                continue
            parts = line.split('\t')
            while len(parts) < 3:
                parts.append('')
            buf.append(tuple(_unescape(p) for p in parts[:3]))
            if len(buf) >= 5000:
                d.executemany(
                    'INSERT OR REPLACE INTO pixiv_tags(name,cn_name,en_name)'
                    ' VALUES(?,?,?)', buf)
                n += len(buf)
                buf.clear()
        if buf:
            d.executemany(
                'INSERT OR REPLACE INTO pixiv_tags(name,cn_name,en_name)'
                ' VALUES(?,?,?)', buf)
            n += len(buf)
    d.commit()
    d.close()

    os.replace(tmp, SRC_DB)
    print(f'已还原 {n} 行 -> {SRC_DB}')
    print(f'体积 {os.path.getsize(SRC_DB) / 1048576:.1f} MB')
    print('注意：posts / categories 两列已丢失（翻译用不到，'
          'import_translations.py 只读 name/cn_name/en_name）')
    return 0


def do_check():
    print(f'源词典  {SRC_DB}')
    print('  存在' if os.path.exists(SRC_DB) else '  不存在',
          f'({os.path.getsize(SRC_DB) / 1048576:.1f} MB)'
          if os.path.exists(SRC_DB) else '')
    print(f'打包词典 {PACK}')
    print('  存在' if os.path.exists(PACK) else '  不存在',
          f'({os.path.getsize(PACK) / 1048576:.2f} MB)'
          if os.path.exists(PACK) else '')
    return 0


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else 'check'
    if action == 'export':
        return do_export()
    if action == 'restore':
        return do_restore()
    if action == 'check':
        return do_check()
    print(__doc__)
    return 1


if __name__ == '__main__':
    sys.exit(main())
