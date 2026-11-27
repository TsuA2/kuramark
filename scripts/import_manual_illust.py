#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 data/manual_illust.json 里的「tags.db 里没有的作品」补进 media.db。

为什么需要：
  media.db 不进 git（可重建），tags.db 进 git（pixiv API 抓取结果，被墙时无法重抓）。
  但 media.db 里有相当数量的作品是后期单独抓取入库的（pixiv_author_dl.py），
  以及早期手工补录的，tags.db 里都没有 —— 重建 media.db 时它们会消失。
  这个脚本把那份差额补回去。

用法：
  python3 scripts/import_manual_illust.py            # 写入
  python3 scripts/import_manual_illust.py --dry-run  # 只看会写什么
  python3 scripts/import_manual_illust.py --export   # 反算差集，重写 json

在 index_lib.py 之后运行即可。
抓到新作品后记得跑一次 --export，否则下次重建会丢。
"""
import json
import os
import sqlite3
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

DB  = CFG.media_db
TAGS_DB = CFG.tags_db
SRC = os.path.join(BASE, 'data', 'manual_illust.json')


def export():
    """
    从 media.db 反算差集，重写 data/manual_illust.json。

    每次用 pixiv_author_dl.py 抓到新作品后跑一次，否则重建 media.db 时
    这些作品会消失（它们只存在 media.db 里，tags.db 没有）。
    """
    if not os.path.exists(DB):
        print(f'数据库不存在: {DB}')
        return 1
    if not os.path.exists(TAGS_DB):
        print(f'tags.db 不存在: {TAGS_DB}  无法计算差集')
        return 1

    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    src = sqlite3.connect(TAGS_DB)
    in_src = {r[0] for r in src.execute('SELECT id FROM illust')}
    src.close()

    extra = [r['id'] for r in c.execute('SELECT id FROM illust ORDER BY id')
             if r['id'] not in in_src]
    out = []
    for iid in extra:
        r = c.execute('SELECT * FROM illust WHERE id=?', (iid,)).fetchone()
        tags = [x[0] for x in c.execute(
            '''SELECT t.name FROM illust_tag it JOIN tag t ON t.id=it.tag_id
                WHERE it.illust_id=? ORDER BY t.name''', (iid,))]
        out.append({
            'id': iid, 'user_name': r['user_name'], 'user_id': r['user_id'],
            'title': r['title'], 'x_restrict': r['x_restrict'],
            'page_count': r['page_count'], 'fetched_at': r['fetched_at'],
            'tags': tags,
        })
    c.close()

    n_tags = sum(len(x['tags']) for x in out)
    doc = {
        '_comment': [
            'media.db 里存在、但 tags.db 里没有的作品元数据。',
            'media.db 不进 git（可重建），tags.db 进 git（pixiv API 抓取，不可重建）。',
            '下面这些行重建 media.db 时会丢失，因此单独存一份，',
            '由 scripts/import_manual_illust.py 在 index_lib.py 之后补回去。',
            '来源：media.db 与 tags.db 的 illust 表差集（pixiv_author_dl.py 单独抓取的作品、',
            '      以及早期手工补录的作品）。',
            f'最后同步：{time.strftime("%Y-%m-%d %H:%M")}，共 {len(out)} 个作品 / '
            f'{n_tags} 条标签。',
            '重新生成：python3 scripts/import_manual_illust.py --export',
        ],
        'illusts': out,
    }
    os.makedirs(os.path.dirname(SRC), exist_ok=True)
    with open(SRC, 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print(f'已导出 {len(out)} 个作品 / {n_tags} 条标签 → {SRC}')
    print(f'文件大小 {os.path.getsize(SRC)} bytes')
    return 0


def main():
    dry = '--dry-run' in sys.argv
    if '--export' in sys.argv:
        return export()

    if not os.path.exists(DB):
        print(f'数据库不存在: {DB}  请先运行 scripts/index_lib.py')
        return 1
    if not os.path.exists(SRC):
        print(f'补充数据不存在: {SRC}')
        return 1

    with open(SRC, encoding='utf-8') as f:
        doc = json.load(f)
    illusts = doc.get('illusts') or []
    if not illusts:
        print('补充数据为空，无需导入')
        return 0

    c = sqlite3.connect(DB)
    c.execute('PRAGMA foreign_keys=OFF')

    n_i = n_t = n_skip = 0
    for it in illusts:
        iid = str(it['id'])
        exists = c.execute('SELECT 1 FROM illust WHERE id=?', (iid,)).fetchone()
        tags = it.get('tags') or []
        if exists:
            n_skip += 1
            print(f'  跳过 {iid}（已存在）')
            continue
        print(f'  + {iid}  {it.get("user_name") or "?"} — '
              f'{it.get("title") or "?"}  ({len(tags)} 标签)')
        if dry:
            n_i += 1
            n_t += len(tags)
            continue

        c.execute('''INSERT OR REPLACE INTO illust
                     (id, user_name, user_id, title, x_restrict, page_count, fetched_at)
                     VALUES (?,?,?,?,?,?,?)''',
                  (iid, it.get('user_name'), it.get('user_id'),
                   it.get('title'), it.get('x_restrict'), it.get('page_count'),
                   it.get('fetched_at')))
        n_i += 1

        for name in tags:
            row = c.execute('SELECT id FROM tag WHERE name=?', (name,)).fetchone()
            if row:
                tid = row[0]
            else:
                c.execute('INSERT INTO tag(name) VALUES(?)', (name,))
                tid = c.execute('SELECT id FROM tag WHERE name=?',
                                (name,)).fetchone()[0]
            c.execute('''INSERT OR IGNORE INTO illust_tag(illust_id, tag_id)
                         VALUES (?,?)''', (iid, tid))
            n_t += 1

    if not dry:
        c.commit()
    c.close()

    verb = '将写入' if dry else '已写入'
    print(f'\n{verb} {n_i} 个作品 / {n_t} 条标签关联'
          + (f'，跳过 {n_skip} 个已存在的' if n_skip else ''))
    if dry:
        print('（--dry-run，未实际修改数据库）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
