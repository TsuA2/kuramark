#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kuramark —— 图片库查看器服务端

实测依据：
  - 必须支持 Range：mate 6MB 原图整包下载体验差，Range 后 1KB 请求仅 3ms
  - 缩略图走内部存储（351MB/s），原图从 SD 卡读（33MB/s）
  - SQLite 查询 1-10ms，无需缓存层
"""
import os, re, json, sqlite3, sys, urllib.parse, mimetypes, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import ThreadingMixIn

BASE   = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 网络源检测（图片走原站还是反代）
try:
    import netdetect
except Exception:
    netdetect = None

# 路径与监听地址全部走集中配置（gallery.conf / 环境变量），源码里不写死
from config import CFG
DB     = CFG.media_db
THUMBS = CFG.thumbs
WEB    = os.path.join(BASE, 'web')
PORT   = int(os.environ.get('PORT') or CFG.port)
HOST   = os.environ.get('HOST') or CFG.host   # 0.0.0.0 让局域网也能访问

PAGE_SIZE_MAX = 500

# ---------- DB ----------
def db():
    c = sqlite3.connect(f'file:{DB}?mode=ro', uri=True, timeout=5, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA query_only=ON')
    return c

def rows2list(rs):
    return [dict(r) for r in rs]


# ---------- 卷挂载状态 ----------
# volume.present 只在扫描时更新。卡拔掉后库里的 present 仍是 1，
# 于是缩略图（存内部）正常、点开原图却 404 —— 看起来像图坏了。
# 所以请求时实时探测：路径还在不在，比库里的标记更可信。
_mount_cache = {}          # root_path -> (是否挂载, 检查时刻)
_MOUNT_TTL = 3.0           # 秒；避免一次列表请求打几百次 isdir


def volume_mounted(root_path):
    """实时判断卷根是否可访问（带 3 秒缓存）"""
    if not root_path:
        return False
    now = time.time()
    hit = _mount_cache.get(root_path)
    if hit and now - hit[1] < _MOUNT_TTL:
        return hit[0]
    ok = os.path.isdir(root_path)
    _mount_cache[root_path] = (ok, now)
    return ok


def visible_volume_ids():
    """
    当前应该出现在界面上的卷 id 列表。

    判定：present=1（上次扫描时在）**或** 路径此刻真实可访问
    （重插卡后立刻生效，不必等下一次扫描）。

    两个方向都会错所以不能只看 present：卡拔了它还是 1，
    卡插回来它可能还是 0。
    """
    c = db()
    try:
        rows = c.execute('SELECT id, root_path, present FROM volume').fetchall()
    finally:
        c.close()
    return [r['id'] for r in rows
            if r['present'] or volume_mounted(r['root_path'])]

def volume_label(c, volume_id):
    r = c.execute('SELECT label FROM volume WHERE id=?', (volume_id,)).fetchone()
    return r['label'] if r else None


def _as_list(v):
    """把 parse_qs 的单值/多值统一成列表（防止字符串被逐字符迭代）"""
    if v is None:
        return []
    if isinstance(v, str):
        return [v] if v else []
    return [x for x in v if x]

def _load_report(name):
    """读报告 json，带上文件是否存在、生成时间"""
    p = os.path.join(BASE, name)
    if not os.path.exists(p):
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            d = json.load(f)
        d['_mtime'] = int(os.path.getmtime(p))
        return d
    except Exception:
        return None

def fetch_file_tags(c, fid, with_source=True):
    """
    取一个文件的全部标签，合并三种来源：
      pixiv  —— 作品标签（file_tag）
      dir    —— 目录级标签（file_tag_dir，来自 GALLERY_MARK）
      manual —— 手动标签（file_tag_manual）
    """
    rows = c.execute('''
        SELECT t.name AS name, tt.cn AS cn, 'pixiv' AS kind, t.cnt AS weight
          FROM file_tag ft JOIN tag t ON t.id=ft.tag_id
          LEFT JOIN tag_trans tt ON tt.name=t.name
         WHERE ft.file_id=?
        UNION ALL
        SELECT d.tag AS name, tt2.cn AS cn, 'dir' AS kind, 0 AS weight
          FROM file_tag_dir d
          LEFT JOIN tag_trans tt2 ON tt2.name=d.tag
         WHERE d.file_id=?
        UNION ALL
        SELECT m.tag AS name, tt3.cn AS cn, COALESCE(m.source,'manual') AS kind, 0 AS weight
          FROM file_tag_manual m
          LEFT JOIN tag_trans tt3 ON tt3.name=m.tag
         WHERE m.file_id=?
        ORDER BY weight DESC, name
    ''', (fid, fid, fid)).fetchall()
    # 同名标签合并，来源用「/」串起来（同标签可能既来自作品又是手动标的）
    merged = {}
    for r in rows:
        n = r['name']
        if n in merged:
            if r['kind'] not in merged[n]['kind'].split('/'):
                merged[n]['kind'] += '/' + r['kind']
        else:
            merged[n] = {'name': n, 'cn': r['cn'], 'kind': r['kind'], 'weight': r['weight']}
    out = list(merged.values())
    return out if with_source else [x['name'] for x in out]

def build_query(p):
    """
    把筛选参数翻译成 SQL。

    可见卷判定不用 `v.present=1` 单条件：那个字段只在跑 index_lib.py 时更新，
    卡拔掉后重插、或换机器跑，它就一直是旧值，导致整卷文件凭空消失
    （实测：SD 卡重插后 N1 的 1086 张全部不显示，但文件其实好着）。
    改成 present=1 或路径此刻真实可访问，重插卡后刷新页面即恢复。
    """
    vis = visible_volume_ids()
    where = ['v.id IN (%s)' % (','.join(str(i) for i in vis) or '-1')]
    args = []
    joins = []

    # 标签：全部 AND 命中
    tags  = _as_list(p.get('tag'))
    xtags = _as_list(p.get('x'))     # 排除标签
    for i, t in enumerate(tags):
        # 三种标签来源都要认：pixiv 作品标签（file_tag）、目录标签（file_tag_dir）、
        # 手动标签（file_tag_manual）。早期只查 file_tag，导致给目录打了标签却筛不出来。
        where.append(f'''(f.id IN (SELECT ft.file_id FROM file_tag ft
                          JOIN tag tg ON tg.id=ft.tag_id WHERE tg.name=?)
                      OR f.id IN (SELECT d.file_id FROM file_tag_dir d WHERE d.tag=?)
                      OR f.id IN (SELECT m.file_id FROM file_tag_manual m WHERE m.tag=?))''')
        args += [t, t, t]
    for i, t in enumerate(xtags):
        where.append(f'''(f.id NOT IN (SELECT file_id FROM file_tag ft JOIN tag tg
                           ON tg.id=ft.tag_id WHERE tg.name=?)
                       AND f.id NOT IN (SELECT file_id FROM file_tag_dir WHERE tag=?)
                       AND f.id NOT IN (SELECT file_id FROM file_tag_manual WHERE tag=?))''')
        args += [t, t, t]

    # 作者：illust.user_name 优先，回落 file_author（作品已删除/本地图集时人工指定）
    author = (p.get('author') or '').strip()
    if author:
        where.append('(i.user_name=? OR f.id IN (SELECT file_id FROM file_author WHERE author=?))')
        args += [author, author]

    # 作品ID
    iid = (p.get('illust') or '').strip()
    if iid:
        where.append('f.illust_id=?')
        args.append(iid)

    # 目录
    d = (p.get('dir') or '').strip()
    if d:
        where.append('(f.dir_path=? OR f.dir_path LIKE ?)')
        args += [d, d + '/%']

    # 卷
    vol = (p.get('volume') or '').strip()
    if vol:
        where.append('v.uuid=?')
        args.append(vol)

    # 文本搜索：文件名 / 标题 / 作者 / 标签
    q = (p.get('q') or '').strip()
    if q:
        like = f'%{q}%'
        where.append('''(f.name LIKE ? OR i.title LIKE ? OR i.user_name LIKE ?
                         OR f.id IN (SELECT file_id FROM file_author WHERE author LIKE ?)
                         OR f.illust_id IN (SELECT it.illust_id FROM illust_tag it
                                            JOIN tag t ON t.id=it.tag_id
                                            LEFT JOIN tag_trans tt ON tt.name=t.name
                                            WHERE t.name LIKE ? OR tt.cn LIKE ?))''')
        args += [like, like, like, like, like, like]

    # 宽高比
    ar = (p.get('ar') or '').strip()
    if ar == 'portrait':
        where.append('f.width > 0 AND f.height > f.width')
    elif ar == 'landscape':
        where.append('f.width > 0 AND f.width > f.height')
    elif ar == 'square':
        where.append('f.width > 0 AND ABS(f.width - f.height) <= f.width * 0.1')

    # 按标签来源筛选：只含有某类来源标签的文件
    ksrc = _as_list(p.get('tagkind'))
    if ksrc:
        conds = []
        for k in ksrc:
            if k == 'pixiv':
                conds.append('f.id IN (SELECT file_id FROM file_tag)')
            elif k == 'dir':
                conds.append('f.id IN (SELECT file_id FROM file_tag_dir)')
            elif k == 'manual':
                conds.append('f.id IN (SELECT file_id FROM file_tag_manual)')
        if conds:
            where.append('(' + ' OR '.join(conds) + ')')

    # 本地作品完整性筛选：preview（付费内容的预览图）/ complete / partial
    rel = (p.get('relation') or '').strip()
    if rel in ('preview', 'complete', 'partial', 'unknown'):
        where.append('''f.illust_id IN (SELECT illust_id FROM illust_local
            WHERE relation=?)''')
        args.append(rel)

    # 只看多图系列
    if (p.get('series') or '') == '1':
        where.append('f.id IN (SELECT fs.file_id FROM file_series fs JOIN series s ON s.id=fs.series_id WHERE s.n>1)')

    # 按系列折叠：每个多图系列只留一张代表图（seq 最小的那页）；
    # 单图系列（n=1）与**不属于任何系列的文件**都保留自身。
    #
    # 注意：早期版本写成 `f.id IN (SELECT ... FROM file_series JOIN file ...)`，
    # 那是个 INNER JOIN —— 凡是没有 file_series 记录的文件（库里 1472 张非 pixiv
    # 命名的图，如 IMG_20250417_130236.jpg）会被整个丢掉，折叠模式下凭空少一大半。
    # 所以这里显式分两支：属于多图系列的取封面，其余的（含无系列记录的）原样保留。
    if (p.get('collapse') or '') == '1':
        where.append('''(
            f.id IN (
                SELECT f2.id FROM file_series fs2
                JOIN file f2 ON f2.id = fs2.file_id
                JOIN volume v2 ON v2.id = f2.volume_id
                JOIN series s2 ON s2.id = fs2.series_id
                WHERE v2.present = 1 AND s2.n > 1
                  AND fs2.seq = (SELECT MIN(fs3.seq) FROM file_series fs3
                                 JOIN file f3 ON f3.id = fs3.file_id
                                 JOIN volume v3 ON v3.id = f3.volume_id
                                 WHERE fs3.series_id = fs2.series_id AND v3.present = 1)
            )
            OR f.id NOT IN (
                SELECT fs4.file_id FROM file_series fs4
                JOIN series s4 ON s4.id = fs4.series_id
                WHERE s4.n > 1
            )
        )''')

    # 有/无标签
    # 查 file_tag 而不是 illust_tag：标签已按内容哈希合并，
    # 文件名丢了 pixiv ID 的文件也能通过同内容兄弟拿到标签，
    # 用 illust_tag 判断会把这类「有标签但 illust_id 为空」的图错判成无标签。
    ht = (p.get('has_tags') or '').strip()
    if ht == '1':
        where.append('EXISTS (SELECT 1 FROM file_tag ft WHERE ft.file_id=f.id)')
    elif ht == '0':
        where.append('NOT EXISTS (SELECT 1 FROM file_tag ft WHERE ft.file_id=f.id)')

    # 排序
    order = {'new': 'f.mtime DESC', 'old': 'f.mtime ASC',
             'name': 'f.name COLLATE NOCASE ASC',
             'size': 'f.size DESC',
             'rand': 'RANDOM()'}.get(p.get('sort', 'new'), 'f.mtime DESC')

    sql_where = ' AND '.join(where)
    sql_joins = '\n'.join(joins)
    return sql_where, sql_joins, order, args

def api_files(p):
    c = db()
    try:
        where, joins, order, args = build_query(p)
        try:
            page = max(1, int(p.get('page', 1)))
        except Exception:
            page = 1
        try:
            size = min(PAGE_SIZE_MAX, max(1, int(p.get('size', 80))))
        except Exception:
            size = 80
        off = (page - 1) * size

        total = c.execute(f'''SELECT COUNT(DISTINCT f.id) FROM file f
            JOIN volume v ON v.id=f.volume_id
            LEFT JOIN illust i ON i.id=f.illust_id
            {joins} WHERE {where}''', args).fetchone()[0]

        rows = c.execute(f'''SELECT f.id, f.name, f.rel_path, f.dir_path, f.illust_id,
                f.width, f.height, f.size, f.mtime, f.key, v.uuid AS vol,
                v.root_path, v.label AS vol_label,
                COALESCE(i.user_name, fa.author) AS user_name,
                i.title, i.user_name AS illust_author, fa.source AS author_source
            FROM file f
            JOIN volume v ON v.id=f.volume_id
            LEFT JOIN illust i ON i.id=f.illust_id
            LEFT JOIN file_author fa ON fa.file_id=f.id
            {joins} WHERE {where}
            ORDER BY {order} LIMIT ? OFFSET ?''', args + [size, off]).fetchall()

        items = []
        _local_rel = {}          # 本页内按 illust_id 缓存，避免重复查
        for r in rows:
            d = dict(r)
            # 原图能不能读：卷没挂载时缩略图照常显示，但点开大图会失败，
            # 提前标记出来让前端给出明确提示（而不是让人以为图坏了）
            d['mounted'] = volume_mounted(d.pop('root_path', None))
            # 预览关系：带 pixiv ID 的图，有一部分只是付费内容的预览图
            if r['illust_id']:
                lr = _local_rel.get(r['illust_id'])
                if lr is None:
                    row = c.execute('''SELECT relation FROM illust_local
                        WHERE illust_id=?''', (r['illust_id'],)).fetchone()
                    lr = row['relation'] if row else ''
                    _local_rel[r['illust_id']] = lr
                d['relation'] = lr
            else:
                d['relation'] = ''
            d['tags'] = fetch_file_tags(c, r['id'])
            # 所属系列信息
            sr = c.execute('''SELECT s.id, s.n, fs.seq FROM file_series fs
                JOIN series s ON s.id=fs.series_id WHERE fs.file_id=?''', (r['id'],)).fetchone()
            d['series_id'] = sr['id'] if sr else None
            d['series_n'] = sr['n'] if sr else 1
            d['series_seq'] = sr['seq'] if sr else 0
            # 系列内实际可见张数（折叠显示用，可能少于 s.n）
            if sr and sr['n'] > 1:
                d['series_visible'] = c.execute('''SELECT COUNT(*) FROM file_series fs
                    JOIN file f2 ON f2.id=fs.file_id
                    JOIN volume v2 ON v2.id=f2.volume_id
                    WHERE fs.series_id=? AND v2.present=1''', (sr['id'],)).fetchone()[0]
            else:
                d['series_visible'] = 1
            items.append(d)

        return {'total': total, 'page': page, 'size': size,
                'pages': (total + size - 1) // size, 'items': items}
    finally:
        c.close()

def api_facets(p):
    """返回可用筛选项：标签热度、作者、目录、卷"""
    c = db()
    try:
        q = (p.get('q') or '').strip()
        # 当前结果集下的标签计数
        where, joins, order, args = build_query(p)
        # 标签热度：pixiv + dir + manual 三种来源合并计数
        tag_sql = f'''SELECT name, cn, SUM(n) AS n, GROUP_CONCAT(kind) AS kinds FROM (
            SELECT t.name AS name, tt.cn AS cn, COUNT(DISTINCT f.id) AS n, 'pixiv' AS kind
              FROM file f
              JOIN volume v ON v.id=f.volume_id
              LEFT JOIN illust i ON i.id=f.illust_id
              {joins}
              JOIN file_tag ft ON ft.file_id=f.id
              JOIN tag t ON t.id=ft.tag_id
              LEFT JOIN tag_trans tt ON tt.name=t.name
             WHERE {where}
             GROUP BY t.id
            UNION ALL
            SELECT d.tag AS name, tt2.cn AS cn, COUNT(DISTINCT f.id) AS n, 'dir' AS kind
              FROM file f
              JOIN volume v ON v.id=f.volume_id
              LEFT JOIN illust i ON i.id=f.illust_id
              {joins}
              JOIN file_tag_dir d ON d.file_id=f.id
              LEFT JOIN tag_trans tt2 ON tt2.name=d.tag
             WHERE {where}
             GROUP BY d.tag
            UNION ALL
            SELECT m.tag AS name, tt3.cn AS cn, COUNT(DISTINCT f.id) AS n, COALESCE(m.source,'manual') AS kind
              FROM file f
              JOIN volume v ON v.id=f.volume_id
              LEFT JOIN illust i ON i.id=f.illust_id
              {joins}
              JOIN file_tag_manual m ON m.file_id=f.id
              LEFT JOIN tag_trans tt3 ON tt3.name=m.tag
             WHERE {where}
             GROUP BY m.tag
        ) GROUP BY name ORDER BY n DESC LIMIT 200'''
        # 三个 UNION 分支各自需要一份 args，按顺序重复
        top_tags = rows2list(c.execute(tag_sql, list(args) * 3).fetchall())

        # 作者：illust.user_name + file_author 两路合并计数
        authors = rows2list(c.execute('''
            SELECT name, SUM(n) AS n FROM (
                SELECT i.user_name AS name, COUNT(*) AS n
                  FROM file f JOIN illust i ON i.id=f.illust_id
                  JOIN volume v ON v.id=f.volume_id
                 WHERE v.present=1 AND i.user_name IS NOT NULL AND i.user_name<>''
                 GROUP BY i.user_name
                UNION ALL
                SELECT fa.author AS name, COUNT(*) AS n
                  FROM file f JOIN file_author fa ON fa.file_id=f.id
                  JOIN volume v ON v.id=f.volume_id
                 WHERE v.present=1
                 GROUP BY fa.author
            ) GROUP BY name ORDER BY n DESC LIMIT 300''').fetchall())

        dirs = rows2list(c.execute('''
            SELECT f.dir_path AS name, COUNT(*) AS n
            FROM file f JOIN volume v ON v.id=f.volume_id
            WHERE v.present=1 GROUP BY f.dir_path ORDER BY n DESC LIMIT 100''').fetchall())

        # 卷列表带上实时挂载状态：present 是上次扫描的快照，
        # 卡拔掉后仍是 1，前端要据此提示「原图不可读」而不是让用户点开才发现
        vols = rows2list(c.execute(
            'SELECT uuid,label,present,root_path FROM volume').fetchall())
        for v in vols:
            v['mounted'] = volume_mounted(v.pop('root_path', None))

        stats = c.execute('''SELECT
            (SELECT COUNT(*) FROM file f JOIN volume v ON v.id=f.volume_id WHERE v.present=1) AS files,
            (SELECT COUNT(*) FROM file f JOIN volume v ON v.id=f.volume_id
             WHERE v.present=1 AND f.illust_id IS NOT NULL) AS with_id,
            (SELECT COUNT(*) FROM illust) AS illusts,
            (SELECT COUNT(*) FROM tag) AS tags,
            (SELECT COUNT(*) FROM artist) AS artists''').fetchone()

        # 侧栏图集：按「张数倒序 + 卷内均衡」取，不能简单 LIMIT 100
        # 否则页数特别多的卷（几十页、上千个系列）会把
        # 页数少的老卷（多数 2~4 页）全部挤出前 100，侧栏就只剩新卷。
        # 做法：先每个卷各取一部分，再按 n 排序补足，保证每个卷都有露出。
        SERIES_LIMIT = 100
        series = rows2list(c.execute('''
            WITH ranked AS (
                SELECT s.id, s.key, s.n, s.illust_id,
                       f.name AS cover_name, f.key AS cover_key,
                       (SELECT ff.volume_id FROM file_series fs
                          JOIN file ff ON ff.id=fs.file_id
                         WHERE fs.series_id=s.id LIMIT 1) AS vol_id,
                       ROW_NUMBER() OVER (
                           PARTITION BY (SELECT ff2.volume_id FROM file_series fs2
                                           JOIN file ff2 ON ff2.id=fs2.file_id
                                          WHERE fs2.series_id=s.id LIMIT 1)
                           ORDER BY s.n DESC, s.id
                       ) AS rn_in_vol
                  FROM series s
                  LEFT JOIN file f ON f.id=s.cover_id
                 WHERE s.n>1 AND EXISTS (
                       SELECT 1 FROM file_series fs JOIN file ff ON ff.id=fs.file_id
                         JOIN volume vv ON vv.id=ff.volume_id
                        WHERE fs.series_id=s.id AND vv.present=1)
            )
            SELECT * FROM ranked
             ORDER BY rn_in_vol ASC, n DESC
             LIMIT ?''', (SERIES_LIMIT,)).fetchall())
        for x in series:
            x['title'] = (x.get('key') or '').split('|')[-1]

        stats2 = c.execute('''SELECT
            (SELECT COUNT(*) FROM series s WHERE s.n>1 AND EXISTS (
                SELECT 1 FROM file_series fs JOIN file ff ON ff.id=fs.file_id
                JOIN volume vv ON vv.id=ff.volume_id
                WHERE fs.series_id=s.id AND vv.present=1)) AS series_multi,
            (SELECT COUNT(*) FROM tag_trans WHERE cn IS NOT NULL) AS trans''').fetchone()

        return {'tags': top_tags, 'authors': authors, 'dirs': dirs,
                'volumes': vols, 'stats': {**dict(stats), **dict(stats2)},
                'series': series}
    finally:
        c.close()

def api_suggest(p):
    """标签自动补全"""
    q = (p.get('q') or '').strip()
    if not q:
        return {'items': []}
    c = db()
    try:
        rows = c.execute('''SELECT t.name, tt.cn, t.cnt FROM tag t
                            LEFT JOIN tag_trans tt ON tt.name=t.name
                            WHERE t.name LIKE ? OR tt.cn LIKE ?
                            ORDER BY (tt.cn IS NULL), t.cnt DESC LIMIT 20''',
                         (f'%{q}%', f'%{q}%')).fetchall()
        return {'items': rows2list(rows)}
    finally:
        c.close()

def api_series(sid):
    c = db()
    try:
        s = c.execute('''SELECT s.*, f.name AS cover_name, f.key AS cover_key
            FROM series s LEFT JOIN file f ON f.id=s.cover_id WHERE s.id=?''', (sid,)).fetchone()
        if not s:
            return None
        files = rows2list(c.execute('''SELECT f.id, f.name, f.width, f.height, f.size, f.key, fs.seq
            FROM file_series fs JOIN file f ON f.id=fs.file_id
            JOIN volume v ON v.id=f.volume_id
            WHERE fs.series_id=? AND v.present=1 ORDER BY fs.seq''', (sid,)).fetchall())
        d = dict(s); d['files'] = files
        d['n'] = len(files) or s['n']
        # key 形如 "vid:dir|前缀"，剥出可读前缀
        raw = d.get('key') or ''
        d['title'] = raw.split('|')[-1]
        if s['illust_id']:
            it = c.execute('''SELECT t.name, tt.cn, t.cnt FROM illust_tag it
                JOIN tag t ON t.id=it.tag_id
                LEFT JOIN tag_trans tt ON tt.name=t.name
                WHERE it.illust_id=? ORDER BY t.cnt DESC''', (s['illust_id'],)).fetchall()
            d['tags'] = rows2list(it)
            d['illust'] = dict(c.execute('SELECT * FROM illust WHERE id=?', (s['illust_id'],)).fetchone() or {})
        else:
            d['tags'] = []
            d['illust'] = None
        return d
    finally:
        c.close()

def api_tags(p):
    """全量标签列表（带翻译），供标签页"""
    c = db()
    try:
        q = (p.get('q') or '').strip()
        limit = min(2000, max(1, int(p.get('limit', 500) or 500)))
        sort = p.get('sort', 'cnt')
        order = 't.cnt DESC' if sort == 'cnt' else (
                'tt.cn COLLATE NOCASE ASC' if sort == 'cn' else 't.name COLLATE NOCASE ASC')
        w, a = '', []
        if q:
            w = 'WHERE (t.name LIKE ? OR tt.cn LIKE ?)'
            a = [f'%{q}%', f'%{q}%']
        rows = c.execute(f'''SELECT t.name, t.cnt, tt.cn, tt.source FROM tag t
            LEFT JOIN tag_trans tt ON tt.name=t.name
            {w} ORDER BY {order} LIMIT ?''', a + [limit]).fetchall()
        return {'items': rows2list(rows), 'total': c.execute('SELECT COUNT(*) FROM tag').fetchone()[0]}
    finally:
        c.close()

def api_detail(fid):
    c = db()
    try:
        r = c.execute('''SELECT f.*, v.uuid AS vol, v.root_path,
                COALESCE(i.user_name, fa.author) AS user_name,
                i.title, i.user_id, i.x_restrict, i.page_count,
                fa.author AS override_author, fa.source AS author_source
            FROM file f JOIN volume v ON v.id=f.volume_id
            LEFT JOIN illust i ON i.id=f.illust_id
            LEFT JOIN file_author fa ON fa.file_id=f.id
            WHERE f.id=?''', (fid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d['mounted'] = volume_mounted(d.pop('root_path', None))
        d['tags'] = fetch_file_tags(c, fid)
        # 目录元数据（来源、备注等）
        dm = c.execute('''SELECT d.*, v.label AS vol_label FROM dir_meta d
            JOIN volume v ON v.id=d.volume_id WHERE d.volume_id=(
                SELECT volume_id FROM file WHERE id=?)
            AND d.dir_path='.' LIMIT 1''', (fid,)).fetchone()
        d['dir_meta'] = dict(dm) if dm else None
        # 本地完整性 / 预览关系（付费内容的预览图特有，见 illust_local 表）
        lr = None
        if d.get('illust_id'):
            lr = c.execute('''SELECT local_n, pixiv_pages, relation, note
                FROM illust_local WHERE illust_id=?''', (d['illust_id'],)).fetchone()
        d['local_relation'] = dict(lr) if lr else None
        # 系列内全部文件
        sr = c.execute('''SELECT s.id, s.n, s.key, fs.seq FROM file_series fs
            JOIN series s ON s.id=fs.series_id WHERE fs.file_id=?''', (fid,)).fetchone()
        if sr:
            d['series'] = {'id': sr['id'], 'n': sr['n'], 'key': sr['key'], 'seq': sr['seq']}
            d['series_n'] = sr['n']
            d['series_seq'] = sr['seq']
            d['siblings'] = rows2list(c.execute('''SELECT f.id, f.name, f.width, f.height, f.key, fs.seq
                FROM file_series fs JOIN file f ON f.id=fs.file_id
                JOIN volume v ON v.id=f.volume_id
                WHERE fs.series_id=? AND v.present=1 ORDER BY fs.seq''', (sr['id'],)).fetchall())
        else:
            d['series'] = None
            d['siblings'] = []
        return d
    finally:
        c.close()

# ---------- HTTP ----------
class Handler(BaseHTTPRequestHandler):
    server_version = 'kuramark/1.0'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *a):
        pass

    # ---- 工具 ----
    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(b)

    def _file(self, path, ctype=None, cache=True, download_name=None):
        if not os.path.isfile(path):
            self.send_error(404, 'not found'); return
        size = os.path.getsize(path)
        ctype = ctype or mimetypes.guess_type(path)[0] or 'application/octet-stream'
        rng = self.headers.get('Range')
        start, end = 0, size - 1
        partial = False
        if rng:
            m = re.match(r'bytes=(\d*)-(\d*)', rng.strip())
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers(); return
                partial = True
        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(length))
        self.send_header('Accept-Ranges', 'bytes')
        if partial:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.send_header('Cache-Control', 'public, max-age=31536000' if cache else 'no-cache')
        if download_name:
            from urllib.parse import quote
            self.send_header('Content-Disposition',
                             f"inline; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        try:
            with open(path, 'rb') as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _params(self):
        u = urllib.parse.urlparse(self.path)
        p = urllib.parse.parse_qs(u.query, keep_blank_values=True)
        out = {}
        for k, v in p.items():
            out[k] = v if len(v) > 1 else v[0]
        return u.path, out

    # ---- 路由 ----
    def do_GET(self):
        path, p = self._params()
        try:
            if path == '/api/files':
                return self._json(api_files(p))
            if path == '/api/facets':
                return self._json(api_facets(p))
            if path == '/api/suggest':
                return self._json(api_suggest(p))
            if path == '/api/report':
                return self._json({'deleted': _load_report('deleted_report.json'),
                                   'dup': _load_report('dup_report.json')})
            if path.startswith('/report/'):
                return self._serve_report(path[8:])
            if path == '/api/net':
                if netdetect is None:
                    return self._json({'error': 'netdetect unavailable'})
                return self._json(netdetect.detect('force' in p))
            if path.startswith('/pgimg/'):
                return self._serve_proxy_image(path[7:])
            if path.startswith('/api/series/'):
                sid = path.rsplit('/', 1)[-1]
                return self._json(api_series(int(sid)) if sid.isdigit() else {'error':'bad id'})
            if path == '/api/tags':
                return self._json(api_tags(p))
            if path.startswith('/api/detail/'):
                fid = path.rsplit('/', 1)[-1]
                d = api_detail(int(fid)) if fid.isdigit() else None
                return self._json(d or {'error': 'not found'}, 200 if d else 404)
            if path.startswith('/thumb/'):
                key = path[7:].split('.')[0]
                if not re.fullmatch(r'[a-f0-9]{32}', key):
                    self.send_error(400); return
                return self._file(os.path.join(THUMBS, key[:2], key + '.jpg'),
                                  'image/jpeg')
            if path.startswith('/img/'):
                fid = path[5:]
                if not fid.isdigit():
                    self.send_error(400); return
                return self._serve_original(int(fid))
            if path.startswith('/dl/'):
                fid = path[4:]
                if not fid.isdigit():
                    self.send_error(400); return
                return self._serve_original(int(fid))
            return self._serve_static(path)
        except BrokenPipeError:
            pass
        except Exception as e:
            try:
                self._json({'error': str(e)}, 500)
            except Exception:
                pass

    def _serve_original(self, fid):
        c = db()
        try:
            r = c.execute('''SELECT f.rel_path, f.name, v.root_path, v.present,
                    v.label
                FROM file f JOIN volume v ON v.id=f.volume_id WHERE f.id=?''',
                (fid,)).fetchone()
        finally:
            c.close()
        if not r:
            self.send_error(404, 'no such file'); return

        # 实时探测：库里的 present 是上次扫描的快照，卡拔掉后不会自动变
        if not volume_mounted(r['root_path']):
            self._json({
                'error': 'volume_not_mounted',
                'volume': r['label'],
                'root': r['root_path'],
                'message': f'「{r["label"]}」所在的存储未挂载（SD 卡可能被拔出或断开），'
                           f'原图无法读取。缩略图存在内部存储，所以仍能看到。',
            }, 409)
            return

        full = os.path.join(r['root_path'], r['rel_path'])
        if not os.path.isfile(full):
            # 卷在、文件没了：不一定是没挂载，可能被删/被改名
            self._json({
                'error': 'file_missing',
                'volume': r['label'],
                'message': f'原图不在「{r["label"]}」里了（可能已被删除或改名），'
                           f'重扫一次索引可清理这条记录。',
            }, 404)
            return
        return self._file(full, None, True, r['name'])

    def _serve_proxy_image(self, spec):
        """
        通过反代站取 pixiv 原图。
        spec 格式：{illust_id}/{page}/{size}/{date_path}/{ext}
        例：142837608/0/master1200/2026/03/28/13/00/03/jpg

        用于本地没有原图、只有 pixiv ID 的场景（例如已删除作品）。
        走 netdetect 选出的可用源。
        """
        if netdetect is None:
            self.send_error(503, 'netdetect unavailable'); return
        parts = spec.split('/')
        if len(parts) < 5:
            self.send_error(400, 'bad spec'); return
        iid, page, size = parts[0], parts[1], parts[2]
        ext = parts[-1]
        date_path = '/'.join(parts[3:-1])
        if not (iid.isdigit() and page.isdigit()):
            self.send_error(400, 'bad id'); return
        url = netdetect.img_url(iid, int(page), size, date_path, ext)
        if not url:
            self.send_error(503, 'no image source'); return
        try:
            # 走 netdetect 的 opener：官方源用代理、反代强制直连
            use_proxy = 'pximg.net' in url
            r = netdetect._req(url, timeout=25, use_proxy=use_proxy)
            with r:
                data = r.read()
                ctype = r.headers.get('Content-Type', 'image/jpeg')
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'public, max-age=86400')
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            try:
                self._json({'error': f'proxy fetch failed: {e}', 'url': url}, 502)
            except Exception:
                pass

    def _serve_report(self, name):
        """下载清单文件（已删除作品清单.md / 重复图片清单.md）"""
        allow = {'deleted': '已删除作品清单.md', 'dup': '重复图片清单.md'}
        fn = allow.get(name)
        if not fn:
            self.send_error(404); return
        p = os.path.join(BASE, fn)
        if not os.path.isfile(p):
            self.send_error(404, 'report not generated'); return
        data = open(p, 'rb').read()
        from urllib.parse import quote
        self.send_response(200)
        self.send_header('Content-Type', 'text/markdown; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Content-Disposition',
                         f"attachment; filename*=UTF-8''{quote(fn)}")
        self.end_headers()
        self.wfile.write(data)

    def _serve_static(self, path):
        if path in ('/', ''):
            path = '/index.html'
        rel = path.lstrip('/')
        # 防目录穿越
        full = os.path.normpath(os.path.join(WEB, rel))
        if not full.startswith(os.path.normpath(WEB)):
            self.send_error(403); return
        if os.path.isdir(full):
            full = os.path.join(full, 'index.html')
        if not os.path.isfile(full):
            self.send_error(404); return
        ctype = mimetypes.guess_type(full)[0] or 'application/octet-stream'
        if ctype.startswith('text/') or ctype in ('application/javascript', 'application/json'):
            ctype += '; charset=utf-8'
        data = open(full, 'rb').read()
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(data)

class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def main():
    if not os.path.exists(DB):
        print(f'数据库不存在: {DB}  请先运行 scripts/index_lib.py'); return
    srv = Server((HOST, PORT), Handler)
    print(f'服务已启动: http://127.0.0.1:{PORT}')

    # 地址是动态的：换 WiFi、开热点、连 VPN 都会变，每次启动现算
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import lanip
        lan = [u for u in lanip.urls(PORT)
               if not u.split('//', 1)[1].startswith('127.')]
        if lan and HOST in ('0.0.0.0', '::', ''):
            print('局域网访问:')
            for u in lan:
                print(f'  {u}')
        elif HOST not in ('0.0.0.0', '::', ''):
            print(f'仅绑定 {HOST}，局域网不可达（HOST=0.0.0.0 才能对外）')
        else:
            print('局域网访问: 未检测到局域网地址，仅本机可用')
    except Exception as e:
        print(f'局域网访问: 地址探测失败（{e}）')

    print(f'数据库: {DB}')
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n停止')

if __name__ == '__main__':
    main()
