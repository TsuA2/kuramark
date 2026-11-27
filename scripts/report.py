#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成两份清单：已删除作品 / 哈希重复图片
用法：python3 scripts/report.py [deleted|dup|all]
"""
import os, sys, json, time, sqlite3, collections, re

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

DB = CFG.media_db

def seq_key(name):
    m = re.search(r'[_-](\d{1,3})(?:\.[A-Za-z0-9]+)?$', name)
    return (int(m.group(1)) if m else 999, name)

def build_deleted():
    c = sqlite3.connect(DB)
    try:
        # 有 illust_id 但在 illust 表里查不到 = 作品已删除/非公开
        rows = c.execute('''SELECT f.id,f.name,f.rel_path,f.size,f.illust_id,
                                   v.label,v.root_path
            FROM file f JOIN volume v ON v.id=f.volume_id
            WHERE v.present=1 AND f.illust_id IS NOT NULL
              AND f.illust_id NOT IN (SELECT id FROM illust)''').fetchall()
    finally:
        c.close()
    byid = collections.defaultdict(list)
    for r in rows:
        byid[r[4]].append({'id': r[0], 'name': r[1], 'rel': r[2], 'size': r[3],
                           'volume': r[5], 'full': os.path.join(r[6], r[2])})
    data = {
        'generated': int(time.time()),
        'deleted_ids': sorted(byid),
        'affected_files': len(rows),
        'affected_bytes': sum(r[3] for r in rows),
        'by_volume': dict(collections.Counter(r[5] for r in rows)),
        'groups': [{'illust_id': k,
                    'count': len(v),
                    'files': sorted(v, key=lambda x: seq_key(x['name']))}
                   for k, v in sorted(byid.items(), key=lambda kv: (-len(kv[1]), kv[0]))],
    }
    with open(os.path.join(BASE, 'deleted_report.json'), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    return data

def build_dup():
    c = sqlite3.connect(DB)
    try:
        rows = c.execute('''SELECT f.id,f.name,f.rel_path,f.size,f.hash,f.illust_id,
                                   v.label,v.root_path
            FROM file f JOIN volume v ON v.id=f.volume_id
            WHERE v.present=1 AND f.hash IS NOT NULL''').fetchall()
    finally:
        c.close()
    by = collections.defaultdict(list)
    for r in rows:
        by[r[4]].append({'id': r[0], 'name': r[1], 'rel': r[2], 'size': r[3],
                         'volume': r[6], 'illust_id': r[5],
                         'full': os.path.join(r[7], r[2])})
    dup = {h: v for h, v in by.items() if len(v) > 1}
    data = {
        'generated': int(time.time()),
        'total_files': len(rows),
        'unique_content': len(by),
        'dup_groups': len(dup),
        'dup_files': sum(len(v) for v in dup.values()),
        'reclaimable_bytes': sum(sum(x['size'] for x in v[1:]) for v in dup.values()),
        'groups': [{'hash': h, 'count': len(v), 'size': v[0]['size'],
                    'files': sorted(v, key=lambda x: x['rel'])}
                   for h, v in sorted(dup.items(), key=lambda kv: -sum(x['size'] for x in kv[1]))],
    }
    with open(os.path.join(BASE, 'dup_report.json'), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    return data

def write_deleted_md(d):
    L = [f"# 已删除作品清单", "",
         f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(d['generated']))}",
         f"已删除作品：**{len(d['deleted_ids'])}** 个",
         f"受影响文件：**{d['affected_files']}** 个",
         f"占用空间：**{d['affected_bytes']/1024/1024/1024:.2f} GB**", "",
         "这些文件的 pixiv 作品已被作者删除或转为非公开，API 返回 404，",
         "无法再获取标签。**图片本身仍在本地，可以正常浏览，只是没有标签。**", "",
         "## 按目录分布", "", "| 目录 | 文件数 |", "|---|---|"]
    for vol, n in sorted(d['by_volume'].items(), key=lambda kv: -kv[1]):
        L.append(f"| {vol} | {n} |")
    L += ["", "## 明细（按作品分组，文件数多的在前）", ""]
    for g in d['groups']:
        L.append(f"### `{g['illust_id']}` — {g['count']} 个文件")
        L.append(f"<https://www.pixiv.net/artworks/{g['illust_id']}>")
        L.append("")
        for f in g['files']:
            L.append(f"- `{f['volume']}/{f['rel']}`")
        L.append("")
    p = os.path.join(BASE, '已删除作品清单.md')
    with open(p, 'w', encoding='utf-8') as f:
        f.write('\n'.join(L))
    return p

def write_dup_md(d):
    L = [f"# 哈希重复图片清单", "",
         f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(d['generated']))}",
         f"可见文件：{d['total_files']}",
         f"唯一内容：{d['unique_content']}",
         f"重复组数：{d['dup_groups']} 组（{d['dup_files']} 个文件）",
         f"可回收空间：{d['reclaimable_bytes']/1024/1024:.1f} MB", "",
         "同一内容以不同文件名存在多份。每组第一个建议保留，其余可删。", "",
         "| # | 份数 | 单份大小 | 可回收 |", "|---|---|---|---|"]
    for i, g in enumerate(d['groups'], 1):
        L.append(f"| {i} | {g['count']} | {g['size']/1024:.0f} KB | "
                 f"{(g['count']-1)*g['size']/1024/1024:.1f} MB |")
    L.append("")
    for i, g in enumerate(d['groups'], 1):
        L.append(f"## 组 {i}  ({g['count']} 份 × {g['size']/1024:.0f} KB)")
        L.append(f"哈希 `{g['hash']}`")
        for j, f in enumerate(g['files']):
            L.append(f"- [{'保留' if j == 0 else '可删'}] `{f['volume']}/{f['rel']}`")
        L.append("")
    p = os.path.join(BASE, '重复图片清单.md')
    with open(p, 'w', encoding='utf-8') as f:
        f.write('\n'.join(L))
    return p

def build_rename():
    """读 rename_log.json，生成溯源记录"""
    p = os.path.join(BASE, 'rename_log.json')
    if not os.path.exists(p):
        return None
    log = json.load(open(p, encoding='utf-8'))
    ok = [x for x in log if x.get('status') == 'ok']
    return {'generated': int(time.time()), 'total': len(ok), 'items': ok}

def write_rename_md(d):
    if not d:
        return None
    import collections as _c
    ok = d['items']
    byvol = _c.Counter(x.get('volume', '?') for x in ok)
    L = ["# 文件改名溯源记录", "",
         f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(d['generated']))}",
         f"改名总数：**{d['total']}** 个文件", "",
         "## 规则", "",
         "统一为 `画师名_作品ID_序号.扩展名`。", "",
         "作者名从 pixiv 作品数据读取；含非法字符的替换为 `_`。", "",
         "## 按目录分布", "", "| 目录 | 改名数 |", "|---|---|"]
    for k, v in byvol.most_common():
        L.append(f"| {k} | {v} |")
    L += ["", "## 明细", "", "| # | 原名 | 新名 | 作品ID | 作者 |", "|---|---|---|---|---|"]
    for i, x in enumerate(sorted(ok, key=lambda y: (y.get('volume', ''), y['old_name'])), 1):
        L.append(f"| {i} | `{x['old_name']}` | `{x['new_name']}` | {x['illust_id']} | {x['author']} |")
    # 追加「未能改名」清单（作品已删除，拿不到作者名）
    try:
        c = sqlite3.connect(DB)
        P = re.compile(r'^.+_[0-9]{6,10}_p?[0-9]{1,3}\.[A-Za-z0-9]+$')
        rows = c.execute('''SELECT f.name,f.illust_id,v.label FROM file f
            JOIN volume v ON v.id=f.volume_id
            WHERE v.present=1 AND f.illust_id IS NOT NULL''').fetchall()
        c.close()
        skipped = [(n, i, l) for n, i, l in rows if not P.match(n)]
        if skipped:
            L += ["", "## 未能改名的文件", "",
                  f"共 **{len(skipped)}** 个。原因：作品已被作者删除（API 404），无法获取作者名。",
                  "", "| 文件名 | 作品ID | 目录 |", "|---|---|---|"]
            for n, i, l in sorted(skipped):
                L.append(f"| `{n}` | {i} | {l} |")
    except Exception:
        pass
    path = os.path.join(BASE, '改名溯源记录.md')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(L))
    return path

def main():
    what = sys.argv[1] if len(sys.argv) > 1 else 'all'
    if what in ('rename', 'all'):
        d = build_rename()
        if d:
            p = write_rename_md(d)
            print(f"改名溯源: {d['total']} 条 → {os.path.basename(p)}")
        else:
            print("改名溯源: 无 rename_log.json")
    if what in ('deleted', 'all'):
        d = build_deleted()
        p = write_deleted_md(d)
        print(f"已删除作品: {len(d['deleted_ids'])} 个作品 / {d['affected_files']} 文件 / "
              f"{d['affected_bytes']/1024/1024/1024:.2f} GB")
        print(f"  → {os.path.basename(p)}")
    if what in ('dup', 'all'):
        d = build_dup()
        p = write_dup_md(d)
        print(f"重复图片: {d['dup_groups']} 组 / {d['dup_files']} 文件 / "
              f"可回收 {d['reclaimable_bytes']/1024/1024:.1f} MB")
        print(f"  → {os.path.basename(p)}")

if __name__ == '__main__':
    main()
