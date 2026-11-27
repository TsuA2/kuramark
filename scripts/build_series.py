#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
图集（系列）聚合器

定义：同一图集 = 文件名「前缀」相同，仅尾部序号不同。
例：
  Alcientia_137142017_00.png
  Alcientia_137142017_01.png
  ...
  → 图集 key = "Alcientia_137142017"

前缀取法（从文件名剥掉尾部序号）：
  _00 / _0 / _p0 / _01_2 / -1 等结尾的序号段剥掉
  剩余部分作为系列键
"""
import os, re, sys, sqlite3, hashlib, collections

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

DB = CFG.media_db

# 尾部序号模式：从最具体到最宽松
TAIL_PATTERNS = [
    re.compile(r'^(.*?)[_-]p?(\d{1,3})[_-]\d{13}[_-]\d+$'),   # xxx_p0_1670418408252_56
    re.compile(r'^(.*?)[_-]p?(\d{1,3})$'),                      # xxx_00 / xxx_p0
    re.compile(r'^(.*?)[_-](\d{1,3})[_-](\d{1,3})$'),           # xxx_00_01
    re.compile(r'^(.*?)[_-](\d{1,3})[_-]\d+$'),                 # xxx_0_1752373023399
]

def series_key(name):
    """从文件名提取系列键；无法识别时返回 None"""
    stem = os.path.splitext(name)[0]
    for rx in TAIL_PATTERNS:
        m = rx.match(stem)
        if m:
            base = m.group(1).rstrip('_-')
            if len(base) >= 2:
                return base
    return None

def init(conn):
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS series(
        id        INTEGER PRIMARY KEY,
        key       TEXT UNIQUE,      -- 系列键（文件名前缀）
        n         INTEGER DEFAULT 0, -- 图片数
        cover_id  INTEGER,          -- 封面文件id
        illust_id TEXT,             -- 若系列对应单个作品
        volume_id INTEGER
    );
    CREATE INDEX IF NOT EXISTS idx_series_key ON series(key);

    CREATE TABLE IF NOT EXISTS file_series(
        file_id  INTEGER PRIMARY KEY,
        series_id INTEGER NOT NULL,
        seq      INTEGER            -- 系列内序号
    );
    CREATE INDEX IF NOT EXISTS idx_fs_series ON file_series(series_id);
    ''')
    conn.commit()

def rebuild(conn):
    init(conn)
    conn.execute('DELETE FROM file_series')
    conn.execute('DELETE FROM series')
    conn.commit()

    # 按 (volume, dir, series_key) 分组，避免不同目录同名合到一起
    groups = collections.defaultdict(list)
    # 不受 present 限制：卷暂时离线时系列关系仍应保留
    rows = conn.execute('''SELECT f.id, f.name, f.dir_path, f.volume_id
                           FROM file f JOIN volume v ON v.id=f.volume_id''').fetchall()

    no_key = 0
    for fid, name, d, vid in rows:
        k = series_key(name)
        if not k:
            no_key += 1
            continue
        groups[(vid, d, k)].append((fid, name))

    # 单文件也建系列（便于前端统一展示），但标记 n=1
    made = 0
    for (vid, d, k), files in groups.items():
        if len(files) == 1:
            # 只有一个文件时，系列键其实就是它自身，价值不大，仍建以便统一
            pass
        files.sort(key=lambda x: x[1])
        # key 必须全局唯一：不同卷/不同目录下的同名系列是两回事
        uniq_key = f'{vid}|{d}|{k}' if d != '.' else f'{vid}||{k}'
        cur = conn.execute('''INSERT INTO series(key,n,volume_id) VALUES(?,?,?)''',
                           (uniq_key, len(files), vid))
        sid = cur.lastrowid
        for seq, (fid, name) in enumerate(files):
            conn.execute('INSERT OR REPLACE INTO file_series(file_id,series_id,seq) VALUES(?,?,?)',
                         (fid, sid, seq))
        made += 1

    # 回填封面/作品ID
    conn.execute('''UPDATE series SET cover_id=(
        SELECT fs.file_id FROM file_series fs WHERE fs.series_id=series.id
        ORDER BY fs.seq LIMIT 1)''')
    conn.execute('''UPDATE series SET illust_id=(
        SELECT f.illust_id FROM file f WHERE f.id=series.cover_id)''')
    conn.commit()

    tot = conn.execute('SELECT COUNT(*) FROM series').fetchone()[0]
    multi = conn.execute('SELECT COUNT(*) FROM series WHERE n>1').fetchone()[0]
    print(f'  系列 {tot} 个，其中多图系列 {multi} 个（单图 {tot-multi}）')
    print(f'  无系列键 {no_key} 个')
    return tot, multi

def main():
    conn = sqlite3.connect(DB)
    print('[系列聚合]')
    rebuild(conn)
    conn.close()

if __name__ == '__main__':
    main()
