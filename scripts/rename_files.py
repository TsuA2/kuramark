#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
文件名规范化

规则：统一为 `画师名_作品ID_序号.扩展名`
  - 作者名从 illust 表读（pixiv 作品数据）
  - 含非法字符 \\ / : * ? " < > | 的作者名替换为 _
  - 目标已存在则跳过（避免覆盖）

用法：
  python3 scripts/rename_files.py --dry-run   只看计划
  python3 scripts/rename_files.py             执行
"""
import os, re, sys, json, time, sqlite3

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

DB  = CFG.media_db
LOG = os.path.join(BASE, 'rename_log.json')

P_GOOD  = re.compile(r'^.+_[0-9]{6,10}_p?[0-9]{1,3}\.[A-Za-z0-9]+$')
P_SEQ   = re.compile(r'^(?:.*?)?(\d{6,10})_p?(\d{1,3})(?:_\d+)?\.([A-Za-z0-9]+)$')
P_PLAIN = re.compile(r'^(\d{6,10})\.([A-Za-z0-9]+)$')

def build_plan(conn):
    rows = conn.execute('''SELECT f.id,f.name,f.rel_path,f.illust_id,
                                  v.root_path,v.label
        FROM file f JOIN volume v ON v.id=f.volume_id
        WHERE v.present=1 AND f.illust_id IS NOT NULL''').fetchall()
    plan, skip = [], []
    for fid, name, rel, iid, root, label in rows:
        if P_GOOD.match(name):
            continue
        r = conn.execute('SELECT user_name FROM illust WHERE id=?', (iid,)).fetchone()
        if not r or not r[0]:
            skip.append({'name': name, 'illust_id': iid, 'volume': label,
                         'reason': 'no author (illust deleted)'})
            continue
        m = P_SEQ.match(name)
        if m:
            page, ext = int(m.group(2)), m.group(3)
        else:
            m2 = P_PLAIN.match(name)
            if not m2:
                skip.append({'name': name, 'illust_id': iid, 'volume': label,
                             'reason': 'unparsable'})
                continue
            page, ext = 0, m2.group(2)
        safe = re.sub(r'[\\/:*?"<>|]', '_', r[0]).strip()
        new = f'{safe}_{iid}_{page}.{ext}'
        src = os.path.join(root, rel)
        dst = os.path.join(os.path.dirname(src), new)
        plan.append({'id': fid, 'old_name': name, 'new_name': new,
                     'old_path': src, 'new_path': dst, 'illust_id': iid,
                     'author': r[0], 'page': page, 'volume': label,
                     'old_rel': rel, 'new_rel': new,
                     'conflict': os.path.exists(dst) and
                                 os.path.abspath(dst) != os.path.abspath(src)})
    return plan, skip

def main():
    dry = '--dry-run' in sys.argv
    conn = sqlite3.connect(DB)
    plan, skip = build_plan(conn)

    todo = [p for p in plan if not p['conflict'] and os.path.exists(p['old_path'])]
    conf = [p for p in plan if p['conflict']]
    miss = [p for p in plan if not os.path.exists(p['old_path']) and not p['conflict']]

    print(f'计划 {len(plan)}  可执行 {len(todo)}  目标冲突 {len(conf)}  源缺失 {len(miss)}  跳过 {len(skip)}')

    if dry:
        for p in todo[:10]:
            print(f"  {p['old_name']}  →  {p['new_name']}")
        if len(todo) > 10:
            print(f'  … 还有 {len(todo)-10} 个')
        conn.close()
        return

    log = []
    ok = fail = 0
    for p in todo:
        try:
            os.rename(p['old_path'], p['new_path'])
            conn.execute('''UPDATE file SET name=?, rel_path=?, dir_path=?
                            WHERE id=?''',
                         (p['new_name'], p['new_rel'],
                          os.path.dirname(p['new_rel']) or '.', p['id']))
            log.append({**p, 'status': 'ok', 'ts': int(time.time())})
            ok += 1
        except Exception as e:
            log.append({**p, 'status': 'fail', 'err': str(e)[:120],
                        'ts': int(time.time())})
            fail += 1
    conn.commit()
    conn.close()

    old = []
    if os.path.exists(LOG):
        try:
            old = json.load(open(LOG, encoding='utf-8'))
        except Exception:
            old = []
    json.dump(old + log, open(LOG, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    print(f'成功 {ok}  失败 {fail}')
    print(f'记录已追加到 {os.path.basename(LOG)}')
    if ok:
        print('接着跑：python3 scripts/index_lib.py && python3 scripts/make_thumbs.py')
        print('再生成溯源：python3 scripts/report.py rename')

if __name__ == '__main__':
    main()
