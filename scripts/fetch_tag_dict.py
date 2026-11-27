#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
下载并整理标签翻译词典 —— 生成 work/tag_zh.sqlite。

数据来源（社区维护，基于 pixiv 官方 wiki 词条）：
  https://github.com/ffdkj/Pixiv_Tag-Chinese-English-Translation-Table

上游仓库里是一个 tag.sqlite（约 16MB）。本脚本把它整理成项目需要的形状：
  work/tag_zh.sqlite
    pixiv_tags(name PRIMARY KEY, cn_name, en_name, posts, categories)

不需要这个脚本的情况：
  data/tag_zh.tsv.xz 已经存在（仓库自带一份压缩版，见 scripts/tagdict.py restore）。
  只有想更新词典、或那份文件丢了才需要联网重下。

用法：
  python3 scripts/fetch_tag_dict.py            # 下载并生成
  python3 scripts/fetch_tag_dict.py --check    # 只看现有词典状态
  python3 scripts/fetch_tag_dict.py --url URL  # 换镜像
"""
import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

DEFAULT_URL = ('https://raw.githubusercontent.com/'
               'ffdkj/Pixiv_Tag-Chinese-English-Translation-Table/main/tag.sqlite')

# 上游表结构在不同版本里叫法不一，按优先级探测
CANDIDATE_TABLES = ('pixiv_tags', 'tag', 'tags', 'translations')


def log(*a):
    print(*a, flush=True)


def _download(url, dst):
    log(f'下载 {url}')
    req = urllib.request.Request(url, headers={'User-Agent': 'gallery-viewer/1.0'})
    with urllib.request.urlopen(req, timeout=120) as r, open(dst, 'wb') as f:
        total = int(r.headers.get('Content-Length') or 0)
        got = 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total:
                pct = got * 100 // total
                print(f'\r  {got / 1048576:.1f} / {total / 1048576:.1f} MB ({pct}%)',
                      end='', flush=True)
    print()
    return got


def _pick_table(c):
    names = {r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    for t in CANDIDATE_TABLES:
        if t in names:
            return t
    return None


def _pick_cols(c, table):
    """在上游表里找出 name / 中文 / 英文 三列，返回 (name, cn, en)"""
    cols = [r[1] for r in c.execute(f'PRAGMA table_info({table})')]
    lower = {x.lower(): x for x in cols}

    def find(*cands):
        for cand in cands:
            if cand.lower() in lower:
                return lower[cand.lower()]
        return None

    name = find('name', 'tag', 'original', 'jp', 'ja')
    cn = find('cn_name', 'cn', 'zh', 'zh_cn', 'chinese', 'translation')
    en = find('en_name', 'en', 'english')
    return name, cn, en


def do_check():
    p = CFG.tag_zh_sqlite
    log(f'目标词典 {p}')
    if not os.path.exists(p):
        log('  不存在（先跑 scripts/fetch_tag_dict.py，或 scripts/tagdict.py restore）')
        return 1
    size = os.path.getsize(p) / 1048576
    c = sqlite3.connect(f'file:{p}?mode=ro', uri=True)
    t = _pick_table(c)
    if not t:
        log(f'  {size:.1f} MB，但里面没有可识别的标签表')
        c.close()
        return 1
    n = c.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
    c.close()
    log(f'  存在，{size:.1f} MB，{t} 表 {n} 行')
    return 0


def main():
    ap = argparse.ArgumentParser(description='下载并整理 pixiv 标签翻译词典')
    ap.add_argument('--url', default=DEFAULT_URL, help='上游 tag.sqlite 地址')
    ap.add_argument('--check', action='store_true', help='只看现有词典状态')
    ap.add_argument('--force', action='store_true', help='目标已存在也重新下载')
    a = ap.parse_args()

    if a.check:
        return do_check()

    dst = CFG.tag_zh_sqlite
    if os.path.exists(dst) and not a.force:
        log(f'已存在: {dst}（加 --force 重新下载）')
        return do_check()

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix='tagdict_')
    raw = os.path.join(tmpdir, 'upstream.sqlite')
    try:
        try:
            _download(a.url, raw)
        except Exception as e:
            log(f'下载失败: {type(e).__name__} {e}')
            log('这份词典只是「标签译名」的辅助数据，没有它也能跑：')
            log('  翻译会退化成「已是中文的标签自翻译」，覆盖率明显下降但功能不中断。')
            return 1

        src = sqlite3.connect(f'file:{raw}?mode=ro', uri=True)
        table = _pick_table(src)
        if not table:
            log('上游文件里没找到标签表，结构可能变了。')
            log(f'  可用表: {[r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type=\"table\"")]}')
            src.close()
            return 1
        name_c, cn_c, en_c = _pick_cols(src, table)
        if not name_c or not cn_c:
            log(f'{table} 表里找不到 name / cn 两列，结构可能变了')
            src.close()
            return 1
        log(f'上游表 {table}：name={name_c} cn={cn_c} en={en_c or "（无）"}')

        tmp = dst + '.tmp'
        if os.path.exists(tmp):
            os.unlink(tmp)
        d = sqlite3.connect(tmp)
        d.execute('''CREATE TABLE pixiv_tags(
            name      TEXT PRIMARY KEY,
            cn_name   TEXT,
            en_name   TEXT,
            posts     INTEGER,
            categories TEXT)''')
        sel = f'SELECT {name_c}, {cn_c}' + (f', {en_c}' if en_c else ', NULL')
        rows = src.execute(f'SELECT {sel} FROM {table}').fetchall()
        d.executemany(
            'INSERT OR REPLACE INTO pixiv_tags(name,cn_name,en_name) VALUES(?,?,?)',
            [(r[0], r[1], r[2]) for r in rows if r[0]])
        d.commit()
        n = d.execute('SELECT COUNT(*) FROM pixiv_tags').fetchone()[0]
        d.close()
        src.close()

        os.replace(tmp, dst)
        log(f'已生成 {dst}（{n} 行，{os.path.getsize(dst) / 1048576:.1f} MB）')
        log('')
        log('接着可以：python3 scripts/tagdict.py export   # 重新打包 data/tag_zh.tsv.xz')
        return 0
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
