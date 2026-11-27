#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
标签翻译导入器

翻译源（按优先级）：
  1. ffdkj/Pixiv_Tag-Chinese-English-Translation-Table（169k 条，基于 pixiv 官方 wiki 词条）
  2. 已是中文的标签 → 自翻译
  3. 手动别名表（tag_alias）→ 归一化同义标签

注：PixEz 本身不含标签翻译表，它靠 Accept-Language: zh-CN 让 pixiv 服务端返回。
    所以这里用的是社区维护的权威对照表，思路一致但可离线。
"""
import os, re, sys, sqlite3

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

DB = CFG.media_db
TR = CFG.tag_zh_sqlite

# 同义标签归一化（pixiv 上常见并存写法）
# 左列是别名，右列是保留的规范名。自映射（A->A）无意义，已剔除。
ALIAS = [
    # 蔚蓝档案
    ('ブルアカ', 'ブルーアーカイブ'),
    ('ブルアカ（ゲーム）', 'ブルーアーカイブ'),
    ('BlueArchive', 'ブルーアーカイブ'),
    ('bluearchive', 'ブルーアーカイブ'),
    ('Blue Archive', 'ブルーアーカイブ'),
    ('碧蓝档案', 'ブルーアーカイブ'),
    ('蔚蓝档案', 'ブルーアーカイブ'),
    # 碧蓝航线
    ('アズレン', 'アズールレーン'),
    ('碧藍航線', 'アズールレーン'),
    ('碧蓝航线', 'アズールレーン'),
    ('碧蓝航线（アズールレーン）', 'アズールレーン'),
    ('AzurLane', 'アズールレーン'),
    ('azurlane', 'アズールレーン'),
    ('Azur Lane', 'アズールレーン'),
    # R-18
    ('R18', 'R-18'),
    ('r-18', 'R-18'),
    ('r18', 'R-18'),
    # VTuber
    ('VTuber', 'バーチャルYouTuber'),
    ('Vtuber', 'バーチャルYouTuber'),
    ('vtuber', 'バーチャルYouTuber'),
    # 原创
    ('original', 'オリジナル'),
    ('Original', 'オリジナル'),
    ('原创', 'オリジナル'),
    # 扶她
    ('futanari', 'ふたなり'),
    ('Futanari', 'ふたなり'),
    # 中文写法
    ('中出', '中出し'),
    ('萝莉', 'ロリ'),
    ('萝莉控', 'ロリ'),
    # 抱枕
    ('抱枕', '抱き枕'),
    ('抱枕套', '抱き枕カバー'),
    ('dakimakura', '抱き枕'),
    ('Dakimakura', '抱き枕'),
    ('body pillow', '抱き枕'),
    ('bodypillow', '抱き枕'),
]

def is_cn(t):
    return bool(re.search(r'[\u4e00-\u9fff]', t)) and not re.search(r'[\u3040-\u30ff]', t)

def main():
    m = sqlite3.connect(DB)
    m.executescript('''
    CREATE TABLE IF NOT EXISTS tag_trans(
        name    TEXT PRIMARY KEY,   -- 原始标签
        cn      TEXT,               -- 中文译名
        en      TEXT,               -- 英文名（参考）
        source  TEXT                -- 来源：dict / self / alias / manual
    );
    CREATE INDEX IF NOT EXISTS idx_tt_cn ON tag_trans(cn);
    ''')

    n_dict = n_self = n_alias = 0

    # ---- 0. 先灌别名表，供后续归并 ----
    m.execute('DELETE FROM tag_alias')
    for a, c in ALIAS:
        m.execute('INSERT OR REPLACE INTO tag_alias(alias,canonical) VALUES(?,?)', (a, c))
    m.commit()

    # ---- 1. 别名归一：别名标签合并到规范标签 ----
    for a, c in ALIAS:
        if a == c:
            continue
        ra = m.execute('SELECT id FROM tag WHERE name=?', (a,)).fetchone()
        rc = m.execute('SELECT id FROM tag WHERE name=?', (c,)).fetchone()
        if not ra:
            continue
        if not rc:
            # 规范名不存在 → 直接把别名改名为规范名
            m.execute('UPDATE OR IGNORE tag SET name=? WHERE id=?', (c, ra[0]))
            m.commit()
            n_alias += 1
            continue
        # 两个都存在 → 把别名的关联转到规范名后删除
        m.execute('''INSERT OR IGNORE INTO illust_tag(illust_id,tag_id)
                     SELECT illust_id, ? FROM illust_tag WHERE tag_id=?''', (rc[0], ra[0]))
        m.execute('DELETE FROM illust_tag WHERE tag_id=?', (ra[0],))
        m.execute('DELETE FROM tag WHERE id=?', (ra[0],))
        n_alias += 1
    m.commit()

    # 重建 cnt 与 file_tag
    m.execute('UPDATE tag SET cnt=(SELECT COUNT(*) FROM illust_tag WHERE tag_id=tag.id)')

    # ---- 2. 导入权威翻译表 ----
    if os.path.exists(TR):
        m.execute("ATTACH DATABASE ? AS tr", (TR,))
        m.execute('''
            INSERT OR REPLACE INTO tag_trans(name, cn, en, source)
            SELECT t.name, p.cn_name, p.en_name, 'dict'
            FROM tag t JOIN tr.pixiv_tags p ON p.name = t.name
            WHERE p.cn_name IS NOT NULL AND p.cn_name <> ''
        ''')
        m.commit()
        m.execute('DETACH DATABASE tr')
        print(f'  权威词典命中 {m.execute("SELECT COUNT(*) FROM tag_trans WHERE source=\'dict\'").fetchone()[0]} 个')
    else:
        print(f'  ⚠ 翻译库缺失: {TR}')

    # ---- 3. 已是中文的标签 → 自翻译 ----
    cur = m.execute('''SELECT t.name FROM tag t
        LEFT JOIN tag_trans tt ON tt.name=t.name WHERE tt.name IS NULL''')
    for (name,) in cur.fetchall():
        if is_cn(name):
            m.execute("INSERT OR REPLACE INTO tag_trans(name,cn,en,source) VALUES(?,?,NULL,'self')",
                      (name, name))
            n_self += 1
    m.commit()

    # ---- 4. 英文别名补充（大小写/连字符变体）----
    cur = m.execute('''SELECT t.name FROM tag t
        LEFT JOIN tag_trans tt ON tt.name=t.name WHERE tt.name IS NULL''')
    for (name,) in cur.fetchall():
        r = m.execute('SELECT cn FROM tag_trans WHERE LOWER(name)=LOWER(?) AND cn IS NOT NULL LIMIT 1',
                      (name,)).fetchone()
        if r:
            m.execute("INSERT OR REPLACE INTO tag_trans(name,cn,source) VALUES(?,?,'case')",
                      (name, r[0]))

    # ---- 5. 重建 file_tag（标签归并后需刷新）----
    # 走 index_lib 的同一套逻辑：自身作品标签 + 同哈希兄弟的标签并集，
    # 否则这里会把哈希合并的结果冲掉。
    m.execute('DELETE FROM file_tag')
    m.execute('''INSERT OR IGNORE INTO file_tag(file_id, tag_id)
        SELECT f.id, it.tag_id FROM file f
        JOIN illust_tag it ON it.illust_id = f.illust_id
        WHERE f.illust_id IS NOT NULL''')
    m.execute('''INSERT OR IGNORE INTO file_tag(file_id, tag_id)
        SELECT DISTINCT f.id, it.tag_id
          FROM file f
          JOIN file sib ON sib.hash = f.hash AND sib.id <> f.id
          JOIN illust_tag it ON it.illust_id = sib.illust_id
         WHERE f.hash IS NOT NULL AND f.hash <> ''
           AND sib.illust_id IS NOT NULL''')
    m.commit()

    tot = m.execute('SELECT COUNT(*) FROM tag').fetchone()[0]
    got = m.execute('SELECT COUNT(*) FROM tag_trans WHERE cn IS NOT NULL').fetchone()[0]
    print(f'  标签总数 {tot}  已翻译 {got} ({got/max(tot,1)*100:.1f}%)')
    print(f'  归一化合并 {n_alias} 个别名，自翻译 {n_self} 个')
    m.close()

if __name__ == '__main__':
    main()
