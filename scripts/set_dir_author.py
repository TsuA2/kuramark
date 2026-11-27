#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按目录批量指定作者 —— 给「pixiv 作品已删除」或「本地图集根本没有 pixiv ID」的收藏兜底。

什么时候需要它：
  文件名里带 pixiv ID，但作品在 pixiv 上已经 404（作者删号/删作品），
  抓不到真实作者名；或者整批是本地图集（没有 ID），连作品都没有。
  这类目录的作者只能人工指定，而「作者」不该混进「标签」列表，
  所以要单独一条路。

两种落点（按有没有 illust_id 分开）：
  1. 有 illust_id → 补 illust.user_name（作者从 illust.user_name 关联）
  2. 无 illust_id → 写 file_author 覆盖表
     —— 不复用 file_tag_manual，否则「作者」会混进「标签」列表

定位目录：按卷的显示名（volume.label）匹配，默认是精确匹配。

用法：
  python3 scripts/set_dir_author.py <目录显示名> <作者名>
  python3 scripts/set_dir_author.py JM JM
  python3 scripts/set_dir_author.py "某个目录" "作者名" --dry-run

幂等，可重复跑。
"""
import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

DB = CFG.media_db


def find_volume(c, label):
    """按显示名找卷，找不到再按 root_path 结尾兜底"""
    row = c.execute('SELECT id, root_path FROM volume WHERE label=?', (label,)).fetchone()
    if row:
        return row
    rows = c.execute('SELECT id, root_path FROM volume').fetchall()
    hit = [r for r in rows if (r['root_path'] or '').rstrip('/').endswith('/' + label)]
    return hit[0] if len(hit) == 1 else None


def main():
    ap = argparse.ArgumentParser(
        description='把某个目录（卷）下所有图片的作者统一标成一个名字')
    ap.add_argument('label', help='卷的显示名（侧栏「存储卷」里看到的那个）')
    ap.add_argument('author', help='要写入的作者名')
    ap.add_argument('--note', default=None, help='备注（写进 file_author.note）')
    ap.add_argument('--dry-run', action='store_true', help='只看会改多少行')
    a = ap.parse_args()

    if not os.path.exists(DB):
        print(f'数据库不存在: {DB}  请先运行 scripts/index_lib.py')
        return 1

    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row

    v = find_volume(c, a.label)
    if not v:
        print(f'找不到卷: {a.label}')
        print('可用的卷：')
        for r in c.execute('SELECT label FROM volume ORDER BY label'):
            print(f'  {r["label"]}')
        return 1
    vid = v['id']
    total = c.execute('SELECT COUNT(*) FROM file WHERE volume_id=?', (vid,)).fetchone()[0]
    print(f'卷 {a.label}（id={vid}，{v["root_path"]}），文件 {total} 个')

    now = int(time.time())
    note = a.note or f'{a.label} 目录作品，作者按人工指定记为 {a.author}。'

    # ---- 1. 有 illust_id 的：补 illust.user_name ----
    ids = [r[0] for r in c.execute(
        'SELECT DISTINCT illust_id FROM file WHERE volume_id=? AND illust_id IS NOT NULL',
        (vid,))]
    new = upd = 0
    for iid in ids:
        row = c.execute('SELECT user_name FROM illust WHERE id=?', (iid,)).fetchone()
        if row is None:
            new += 1
        elif row['user_name'] != a.author:
            upd += 1
    print(f'  illust：{len(ids)} 个作品，将新增 {new} 行、改写 {upd} 行')

    # ---- 2. 无 illust_id 的：写 file_author ----
    noid = [r[0] for r in c.execute(
        'SELECT id FROM file WHERE volume_id=? AND illust_id IS NULL', (vid,))]
    print(f'  file_author：{len(noid)} 个文件')

    if a.dry_run:
        print('\n[dry-run] 未写入任何改动')
        c.close()
        return 0

    for iid in ids:
        row = c.execute('SELECT user_name FROM illust WHERE id=?', (iid,)).fetchone()
        if row is None:
            c.execute('INSERT INTO illust(id,user_name,fetched_at) VALUES(?,?,?)',
                      (iid, a.author, now))
        elif row['user_name'] != a.author:
            c.execute('UPDATE illust SET user_name=? WHERE id=?', (a.author, iid))
    c.commit()

    if noid:
        c.executemany('''INSERT OR REPLACE INTO file_author
                         (file_id, author, source, note, added_at) VALUES (?,?,?,?,?)''',
                      [(fid, a.author, 'manual', note, now) for fid in noid])
        c.commit()

    # ---- 3. 重建 artist（与 index_lib.rebuild_artist 同一套逻辑）----
    c.execute('DELETE FROM artist')
    c.execute('''INSERT INTO artist(name,cnt)
        SELECT u, COUNT(*) FROM (
            SELECT i.user_name u FROM file f JOIN illust i ON i.id=f.illust_id
              JOIN volume v ON v.id=f.volume_id WHERE v.present=1
              AND i.user_name IS NOT NULL AND i.user_name<>''
            UNION ALL
            SELECT fa.author u FROM file f JOIN file_author fa ON fa.file_id=f.id
              JOIN volume v ON v.id=f.volume_id WHERE v.present=1
        ) GROUP BY u''')
    c.commit()

    # ---- 4. 校验 ----
    x = c.execute('''SELECT COUNT(*) FROM file f JOIN illust i ON i.id=f.illust_id
        WHERE f.volume_id=? AND i.user_name=?''', (vid, a.author)).fetchone()[0]
    y = c.execute('''SELECT COUNT(*) FROM file f JOIN file_author fa ON fa.file_id=f.id
        WHERE f.volume_id=? AND fa.author=?''', (vid, a.author)).fetchone()[0]
    row = c.execute('SELECT cnt FROM artist WHERE name=?', (a.author,)).fetchone()
    print(f'\n校验：illust 作者 {x} + file_author {y} = {x + y} / {total}')
    print(f'  artist 表中 {a.author} → {row["cnt"] if row else 0} 个文件')
    c.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
