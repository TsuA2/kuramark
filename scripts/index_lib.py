#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
媒体库索引器 —— 扫描图片、解析 pixiv 作品ID、建统一数据库 media.db

设计要点（基于实测）：
  - 路径存「卷UUID + 相对路径」，卡换挂载点/UUID变化不会失效
  - 扫描不读图片内容（55k文件 53s 可接受），尺寸由缩略图阶段回填
  - 卷不在时优雅跳过，不报错
"""
import os, re, sys, time, json, sqlite3, hashlib

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    from config import CFG
    DB     = CFG.media_db
    THUMBS = CFG.thumbs
    TAGS_DB = CFG.tags_db
except Exception:                                  # 单独运行本文件时的兜底
    DB      = os.environ.get('MEDIA_DB') or os.path.join(BASE, 'media.db')
    THUMBS  = os.environ.get('MEDIA_THUMBS') or os.path.join(BASE, 'thumbs')
    TAGS_DB = os.environ.get('TAGS_DB') or os.path.join(BASE, 'tags.db')

IMG_EXT = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif')
SKIP_DIRS = {'.thumbnails', '.trashed', 'Android', '.nomedia', '$RECYCLE.BIN'}


def thumb_file(key):
    return os.path.join(THUMBS, key[:2], key + '.jpg')


def migrate_thumb(old_key, new_key):
    """
    key 方案变更时把已有缩略图搬到新名称下，避免整库重渲染。

    只在老文件存在、新文件不存在时动手；目标已存在说明同内容已经有图，
    直接删掉旧的（同哈希共用一张，旧的纯冗余）。
    """
    if not old_key or not new_key or old_key == new_key:
        return False
    src, dst = thumb_file(old_key), thumb_file(new_key)
    if not os.path.exists(src):
        return False
    try:
        if os.path.exists(dst):
            os.remove(src)              # 同内容已有缩略图，旧的是冗余
            return False
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.replace(src, dst)
        return True
    except OSError:
        return False

# 文件名 → 作品ID 的解析规则（按特异性从高到低）
RE_ID = [
    re.compile(r'^.+_(\d{6,10})_p?\d{1,3}\.[A-Za-z0-9]+$'),        # 画师_ID_pN / 画师_ID_00
    re.compile(r'^(\d{6,10})_p\d{1,3}\.[A-Za-z0-9]+$'),            # ID_pN
    re.compile(r'^(\d{6,10})_p\d_\d{13}_\d+\.[A-Za-z0-9]+$'),      # ID_pN_时间戳_序号（老pixiv）
    re.compile(r'^(\d{6,10})\.[A-Za-z0-9]+$'),                      # 纯ID
]

def parse_illust_id(name):
    """从文件名提取 pixiv 作品ID，失败返回 None"""
    for i, rx in enumerate(RE_ID):
        m = rx.match(name)
        if m:
            iid = m.group(1)
            if iid and 6 <= len(iid) <= 10 and int(iid) > 1000:
                return iid
    return None

def content_hash(path, chunk=1 << 20):
    """
    全文件内容哈希（blake2b-128）。
    实测：12952 张 12952 * 10ms ≈ 130 秒，比 md5 快 2.7 倍。
    为什么用全文件而不是前 N 字节：
      实测前 64KB 哈希在 12952 个文件里有 8845 个碰撞（JPEG 头相似），
      完全无法区分同作品不同页。全文件哈希才能真实识别「同一张图」。
    """
    h = hashlib.blake2b(digest_size=16)
    try:
        with open(path, 'rb') as f:
            while True:
                b = f.read(chunk)
                if not b:
                    break
                h.update(b)
        return h.hexdigest()
    except Exception:
        return None

def file_key(volume_uuid, rel_path, name=None, size=None, mtime=None, hv=None):
    """
    稳定的文件标识（缩略图命名用）—— **内容哈希优先**。

    有哈希就直接用哈希当 key：
      - 同一张图存在多份（不同文件名/不同目录/不同卷）→ 共用同一张缩略图
      - 改名、移动、换挂载点、换卷 → key 完全不变，缩略图永不失效
      - 重扫时同内容只需要渲染一次，其余直接命中已有文件

    没有哈希才退回「文件名+体积+mtime」（跨目录移动仍稳定），
    再退回 volume+rel_path。哈希为 NULL 只会出现在老库未补算的行上。
    """
    if hv:
        return hv
    if name is not None and size is not None and mtime is not None:
        return hashlib.md5(f'{name}\x00{size}\x00{mtime}'.encode('utf-8')).hexdigest()
    return hashlib.md5(f'{volume_uuid}:{rel_path}'.encode('utf-8')).hexdigest()

def migrate(conn):
    """给已有数据库补新列（CREATE TABLE IF NOT EXISTS 不会加列）"""
    cols = {r[1] for r in conn.execute('PRAGMA table_info(file)')}
    adds = [
        ('hash', 'TEXT'),
        ('hashed_size', 'INTEGER'),
    ]
    for name, typ in adds:
        if name not in cols:
            conn.execute(f'ALTER TABLE file ADD COLUMN {name} {typ}')
            print(f'[迁移] file 表新增列 {name} {typ}', flush=True)
    conn.commit()
    # 建索引要放在加列之后
    conn.execute('CREATE INDEX IF NOT EXISTS idx_file_hash ON file(hash)')
    conn.commit()

def migrate_keys(conn, verbose=True):
    """
    把老库里 md5(name+size+mtime) 形式的 key 一次性改成内容哈希 key，
    同时搬运缩略图文件。不依赖扫描，直接按库内数据做完。

    返回 (改了几行, 搬了几张图)。扫描阶段也会顺手做这件事（增量场景）。
    """
    rows = conn.execute('''SELECT id, key, hash FROM file
                            WHERE hash IS NOT NULL AND hash <> ''
                              AND (key IS NULL OR key <> hash)''').fetchall()
    n_key = n_mv = 0
    for fid, old, hv in rows:
        if migrate_thumb(old, hv):
            n_mv += 1
        conn.execute('UPDATE file SET key=? WHERE id=?', (hv, fid))
        n_key += 1
    conn.commit()
    if verbose and n_key:
        print(f'[迁移] 缩略图 key → 内容哈希：改 {n_key} 行，搬 {n_mv} 张图', flush=True)
    return n_key, n_mv

def prune_gone(conn, verbose=True):
    """
    清理源文件已不存在的记录（图片删了、库还留着 → 缩略图/点击全失效）。
    每次扫描后自动跑，无需手动 --prune。
    返回被删除的文件数。
    """
    rows = conn.execute('''SELECT f.id, f.rel_path, v.root_path, v.present
                            FROM file f JOIN volume v ON v.id=f.volume_id''').fetchall()
    gone = []
    for fid, rel, root, present in rows:
        if not present:
            continue                       # 卷本身没挂载，不算孤儿，别误删
        if not os.path.exists(os.path.join(root, rel)):
            gone.append(fid)
    if not gone:
        return 0
    ph = ','.join('?' * len(gone))
    # 先删关联，再删主记录
    conn.execute(f'DELETE FROM file_series WHERE file_id IN ({ph})', gone)
    conn.execute(f'DELETE FROM file_tag  WHERE file_id IN ({ph})', gone)
    conn.execute(f'DELETE FROM file       WHERE id      IN ({ph})', gone)
    conn.commit()
    if verbose:
        print(f'[清理] 源文件缺失，删除 {len(gone)} 条记录', flush=True)
    return len(gone)

def init_db(conn):
    conn.executescript('''
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    PRAGMA temp_store=MEMORY;
    PRAGMA cache_size=-40000;

    -- 存储卷：内部存储 / SD卡，用 UUID 标识
    CREATE TABLE IF NOT EXISTS volume(
        id          INTEGER PRIMARY KEY,
        uuid        TEXT UNIQUE,          -- 'internal' 或 'C6A8-212F'
        root_path   TEXT,                 -- 当前挂载点（每次扫描刷新）
        label       TEXT,
        present     INTEGER DEFAULT 1,
        last_scan   INTEGER
    );

    -- 图片文件
    CREATE TABLE IF NOT EXISTS file(
        id          INTEGER PRIMARY KEY,
        volume_id   INTEGER NOT NULL,
        rel_path    TEXT NOT NULL,        -- 相对卷根的路径
        name        TEXT NOT NULL,
        dir_path    TEXT,                 -- 便于按目录过滤
        illust_id   TEXT,                 -- 解析出的 pixiv 作品ID，可空
        size        INTEGER,
        mtime       INTEGER,
        width       INTEGER,              -- 缩略图阶段回填
        height      INTEGER,
        thumb       INTEGER DEFAULT 0,    -- 缩略图是否已生成
        key         TEXT,                 -- 缩略图文件名
        hash        TEXT,                 -- 全文件内容哈希（blake2b-128）
        hashed_size INTEGER,              -- 计算 hash 时的文件大小（用于判断是否需要重算）
        UNIQUE(volume_id, rel_path)
    );
    CREATE INDEX IF NOT EXISTS idx_file_illust ON file(illust_id);
    CREATE INDEX IF NOT EXISTS idx_file_dir    ON file(dir_path);
    CREATE INDEX IF NOT EXISTS idx_file_thumb  ON file(thumb) WHERE thumb=0;
    CREATE INDEX IF NOT EXISTS idx_file_hash   ON file(hash);

    -- pixiv 作品元数据（从 tags.db 导入）
    CREATE TABLE IF NOT EXISTS illust(
        id          TEXT PRIMARY KEY,
        user_name   TEXT,
        user_id     TEXT,
        title       TEXT,
        x_restrict  INTEGER,
        page_count  INTEGER,
        fetched_at  INTEGER
    );
    CREATE TABLE IF NOT EXISTS tag(
        id          INTEGER PRIMARY KEY,
        name        TEXT UNIQUE,
        cnt         INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS illust_tag(
        illust_id   TEXT NOT NULL,
        tag_id      INTEGER NOT NULL,
        PRIMARY KEY(illust_id, tag_id)
    ) WITHOUT ROWID;
    CREATE INDEX IF NOT EXISTS idx_it_tag ON illust_tag(tag_id);

    -- 标签同义归一化（ブルアカ→ブルーアーカイブ 等）
    CREATE TABLE IF NOT EXISTS tag_alias(
        alias       TEXT PRIMARY KEY,
        canonical   TEXT NOT NULL
    );

    -- 标签中文译名。
    -- 注意：这张表原来只由 import_translations.py 创建，于是「跑过 index_lib
    -- 但还没跑翻译」的库一进界面就 500 —— server.py 的每条标签查询都在左连它。
    -- 空表等于「没有译名」，前端会退回显示原文，语义正确，所以由 init_db 统一建。
    CREATE TABLE IF NOT EXISTS tag_trans(
        name    TEXT PRIMARY KEY,   -- 原始标签
        cn      TEXT,               -- 中文译名
        en      TEXT,               -- 英文名（参考）
        source  TEXT                -- 来源：dict / self / alias / case / manual
    );
    CREATE INDEX IF NOT EXISTS idx_tt_cn ON tag_trans(cn);

    -- 作者聚合（加速按作者过滤）
    CREATE TABLE IF NOT EXISTS artist(
        name        TEXT PRIMARY KEY,
        cnt         INTEGER DEFAULT 0
    );

    -- 作者覆盖：文件没有 illust 行时（作品已删除、或本地图集根本没有 pixiv ID），
    -- 直接指定作者。不复用 file_tag_manual，因为「作者」不该混进「标签」列表。
    CREATE TABLE IF NOT EXISTS file_author(
        file_id  INTEGER PRIMARY KEY,
        author   TEXT NOT NULL,
        source   TEXT DEFAULT 'manual',   -- manual / dir
        note     TEXT,
        added_at INTEGER
    );
    CREATE INDEX IF NOT EXISTS idx_fa_author ON file_author(author);

    -- 本地完整性 / 预览关系：本地张数 vs pixiv pageCount。
    --   complete 本地 == pixiv 页数
    --   preview  本地 > pixiv 页数（付费内容的预览图：pixiv 只有前几张）
    --   partial  本地 < pixiv 页数（没下全）
    --
    -- 这张表原本只由不在仓库里的一个一次性脚本创建，导致新克隆的环境
    -- 一进列表页就 500（server.py 的筛选/详情都在查它）。
    -- 现在由 init_db 统一建出来，空表等于「没有记录」，语义正确。
    CREATE TABLE IF NOT EXISTS illust_local(
        illust_id   TEXT PRIMARY KEY,
        local_n     INTEGER NOT NULL,
        pixiv_pages INTEGER,
        relation    TEXT NOT NULL,      -- complete / preview / partial / unknown
        title       TEXT,
        user_name   TEXT,
        user_id     TEXT,
        x_restrict  INTEGER,
        note        TEXT,
        updated     INTEGER
    );
    CREATE INDEX IF NOT EXISTS idx_il_rel ON illust_local(relation);

    -- 目录级元数据（从 GALLERY_MARK 读取，随文件走）
    CREATE TABLE IF NOT EXISTS dir_meta(
        volume_id   INTEGER NOT NULL,
        dir_path    TEXT NOT NULL,      -- 相对卷根的目录
        name        TEXT,               -- 显示名
        source      TEXT,               -- 来源标记：pixiv/twitter/manual/...
        note        TEXT,
        tags_json   TEXT,               -- 目录级标签数组
        locked      INTEGER DEFAULT 0,
        updated     INTEGER,
        PRIMARY KEY(volume_id, dir_path)
    );

    -- 标签定义表：区分来源
    --   kind: pixiv（pixiv作品标签）/ manual（手动）/ dir（目录级）
    CREATE TABLE IF NOT EXISTS tag_def(
        id      INTEGER PRIMARY KEY,
        name    TEXT,
        kind    TEXT NOT NULL,          -- pixiv / manual / dir
        UNIQUE(name, kind)
    );
    CREATE INDEX IF NOT EXISTS idx_tagdef_name ON tag_def(name);
    CREATE INDEX IF NOT EXISTS idx_tagdef_kind ON tag_def(kind);

    -- 文件级标签映射：文件 → 它所属作品的标签（查询时免去多一次 JOIN）
    CREATE TABLE IF NOT EXISTS file_tag(
        file_id     INTEGER NOT NULL,
        tag_id      INTEGER NOT NULL,
        PRIMARY KEY(file_id, tag_id)
    ) WITHOUT ROWID;
    CREATE INDEX IF NOT EXISTS idx_ft_tag  ON file_tag(tag_id);
    CREATE INDEX IF NOT EXISTS idx_ft_file ON file_tag(file_id);

    -- 手动标签：作用于单个文件
    CREATE TABLE IF NOT EXISTS file_tag_manual(
        file_id  INTEGER NOT NULL,
        tag      TEXT NOT NULL,
        source   TEXT DEFAULT 'manual',   -- manual / import / dir
        added_at INTEGER,
        PRIMARY KEY(file_id, tag)
    );
    CREATE INDEX IF NOT EXISTS idx_ftm_tag ON file_tag_manual(tag);

    -- 目录级标签应用结果：目录标签 → 该目录下所有文件
    CREATE TABLE IF NOT EXISTS file_tag_dir(
        file_id  INTEGER NOT NULL,
        tag      TEXT NOT NULL,
        PRIMARY KEY(file_id, tag)
    );
    CREATE INDEX IF NOT EXISTS idx_ftd_tag ON file_tag_dir(tag);
    ''')
    conn.commit()
    migrate(conn)

def rebuild_file_tag(conn):
    """
    从 illust_tag 派生 file_tag（文件继承其作品的标签）。

    两趟：
      1) 自己作品 ID 的标签
      2) **同哈希合并**：内容完全相同的文件互相共享标签并去重
         —— 同一张图在 pixiv 上挂了两个作品 ID（作者重发/合集版），
            或同一内容被存了多份（不同文件名/目录/卷）时，
            每份都拿到两边的标签并集。

    标签以 tag_id 存，同一 tag 名只有一个 id，UNION 天然去重；
    R-18 与 R-18G、申鶴 与 申鹤 这类仍是不同 tag_id，靠 tag_alias 归一。
    """
    conn.execute('DELETE FROM file_tag')
    # 第 1 趟：自身作品标签
    conn.execute('''INSERT OR IGNORE INTO file_tag(file_id, tag_id)
        SELECT f.id, it.tag_id FROM file f
        JOIN illust_tag it ON it.illust_id = f.illust_id
        WHERE f.illust_id IS NOT NULL''')
    # 第 2 趟：同哈希兄弟的标签并集（含自身，OR IGNORE 去重）
    conn.execute('''INSERT OR IGNORE INTO file_tag(file_id, tag_id)
        SELECT DISTINCT f.id, it.tag_id
          FROM file f
          JOIN file sib ON sib.hash = f.hash AND sib.id <> f.id
          JOIN illust_tag it ON it.illust_id = sib.illust_id
         WHERE f.hash IS NOT NULL AND f.hash <> ''
           AND sib.illust_id IS NOT NULL''')
    conn.commit()
    return conn.execute('SELECT COUNT(*) FROM file_tag').fetchone()[0]


def inherit_by_hash(conn):
    """
    让「文件名解析不出作品ID」的文件继承同内容兄弟的 illust_id。

    例：IMG_0001.jpg 与 作者名_109021901_04.jpg 字节相同 →
        IMG_0001 也拿到 109021901，从而继承作者/标题/标签。
    只用唯一的一张 illustrator_id 才回填，同哈希对应多个不同作品ID时
    留给 rebuild_file_tag 做标签并集，不动 illust_id（避免张冠李戴）。
    返回被回填的文件数。
    """
    cur = conn.execute('''
        UPDATE file SET illust_id = (
            SELECT MIN(s.illust_id) FROM file s
             WHERE s.hash = file.hash AND s.illust_id IS NOT NULL)
         WHERE (illust_id IS NULL OR illust_id='') AND hash IS NOT NULL AND hash <> ''
           AND (SELECT COUNT(DISTINCT s.illust_id) FROM file s
                 WHERE s.hash = file.hash AND s.illust_id IS NOT NULL) = 1''')
    conn.commit()
    return cur.rowcount

def scan_volume(conn, uuid, root, label):
    """扫描一个卷，返回 (新增, 更新, 跳过, 算哈希数, 是否成功)"""
    if not os.path.isdir(root):
        conn.execute('UPDATE volume SET present=0 WHERE uuid=?', (uuid,))
        conn.commit()
        return (0, 0, 0, 0, False)

    cur = conn.execute('SELECT id FROM volume WHERE uuid=?', (uuid,))
    row = cur.fetchone()
    if row:
        vid = row[0]
        conn.execute('UPDATE volume SET root_path=?, label=?, present=1, last_scan=? WHERE id=?',
                     (root, label, int(time.time()), vid))
    else:
        conn.execute('INSERT INTO volume(uuid,root_path,label,present,last_scan) VALUES(?,?,?,1,?)',
                     (uuid, root, label, int(time.time())))
        vid = conn.execute('SELECT id FROM volume WHERE uuid=?', (uuid,)).lastrowid if False else \
              conn.execute('SELECT id FROM volume WHERE uuid=?', (uuid,)).fetchone()[0]
    conn.commit()

    # 已有记录 → 查重
    existing = {}
    for fid, rp, mt, sz, hs, kk in conn.execute(
            'SELECT id, rel_path, mtime, size, hash, key FROM file WHERE volume_id=?', (vid,)):
        existing[rp] = (fid, mt, sz, hs, kk)

    added = updated = skipped = hashed = rekeyed = 0
    batch = []
    t0 = time.time()

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith('.')]
        for fn in filenames:
            low = fn.lower()
            if not low.endswith(IMG_EXT):
                continue
            full = os.path.join(dirpath, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            rel = os.path.relpath(full, root)
            prev = existing.get(rel)
            size = st.st_size

            # ---- 增量判断 ----
            # 情况A：记录已存在、size 与 mtime 都没变、且**已有哈希** → 不读内容
            # 注意必须检查 hash 非空：老库升级后 hash 是 NULL，必须补算一次
            # 但 key 可能还是老方案的 md5(name+size+mtime)，需要顺手迁到哈希 key
            if prev and prev[1] == int(st.st_mtime) and prev[2] == size and prev[3]:
                if prev[4] != prev[3]:
                    migrate_thumb(prev[4], prev[3])
                    conn.execute('UPDATE file SET key=? WHERE id=?', (prev[3], prev[0]))
                    rekeyed += 1
                skipped += 1
                continue

            iid = parse_illust_id(fn)
            d = os.path.dirname(rel) or '.'

            # 情况B：记录已存在但 size 变了 → 重算哈希（内容可能已换）
            # 情况C：全新文件 → 算哈希
            # 情况D：记录存在、size 没变但 mtime 变了（改了时间戳）→ 沿用旧哈希，省一次全读
            need_hash = True
            if prev and prev[2] == size and prev[3]:
                need_hash = False          # 大小相同且有旧哈希 → 直接复用
                hv = prev[3]
            if need_hash:
                hv = content_hash(full)
                hashed += 1

            # 先有哈希，再定 key：同内容共用一张缩略图
            k = file_key(uuid, rel, fn, size, int(st.st_mtime), hv)
            if prev and prev[4] and prev[4] != k:
                migrate_thumb(prev[4], k)
                rekeyed += 1

            if prev:
                conn.execute('''UPDATE file SET name=?,dir_path=?,illust_id=?,size=?,mtime=?,
                                key=?, hash=?, hashed_size=? WHERE id=?''',
                             (fn, d, iid, size, int(st.st_mtime), k, hv, size, prev[0]))
                updated += 1
            else:
                batch.append((vid, rel, fn, d, iid, size, int(st.st_mtime), k, hv, size))
                added += 1
            if len(batch) >= 500:
                conn.executemany('''INSERT OR IGNORE INTO file
                    (volume_id,rel_path,name,dir_path,illust_id,size,mtime,key,hash,hashed_size)
                    VALUES(?,?,?,?,?,?,?,?,?,?)''', batch)
                conn.commit()
                batch = []

    if batch:
        conn.executemany('''INSERT OR IGNORE INTO file
            (volume_id,rel_path,name,dir_path,illust_id,size,mtime,key,hash,hashed_size)
            VALUES(?,?,?,?,?,?,?,?,?,?)''', batch)
    conn.commit()
    return (added, updated, skipped, hashed, True, rekeyed)

def import_dir_meta(conn, meta_mod):
    """
    把各标记目录的 GALLERY_MARK 读进数据库，并把目录级标签铺到该目录下的文件。
    每次扫描都重做（文件可能被手工改过）。
    """
    conn.execute('DELETE FROM dir_meta')
    conn.execute('DELETE FROM file_tag_dir')

    vols = {vid: (root, uuid) for vid, root, uuid in
            conn.execute('SELECT id, root_path, uuid FROM volume').fetchall()}

    n_dir = n_tag = 0
    for vid, (root, uuid) in vols.items():
        if not os.path.isdir(root):
            continue
        m = meta_mod.read(root)
        if m is None:
            continue
        tags = m.get('tags') or []
        conn.execute('''INSERT OR REPLACE INTO dir_meta
            (volume_id, dir_path, name, source, note, tags_json, locked, updated)
            VALUES(?,?,?,?,?,?,?,?)''',
            (vid, '.', m.get('name'), m.get('source'), m.get('note'),
             json.dumps(tags, ensure_ascii=False), m.get('locked') or 0, m.get('updated')))
        n_dir += 1
        # 目录标签铺到该目录下所有文件
        if tags:
            rows = conn.execute('SELECT id FROM file WHERE volume_id=?', (vid,)).fetchall()
            for (fid,) in rows:
                for t in tags:
                    conn.execute('INSERT OR IGNORE INTO file_tag_dir(file_id,tag) VALUES(?,?)',
                                 (fid, t))
                    n_tag += 1
    conn.commit()
    return n_dir, n_tag

def rebuild_tag_def(conn):
    """重建标签定义表：区分 pixiv / 手动 / 目录 三种来源"""
    conn.execute('DELETE FROM tag_def')
    # pixiv 标签（来自作品）
    conn.execute("INSERT OR IGNORE INTO tag_def(name,kind) SELECT name,'pixiv' FROM tag")
    # 手动标签
    conn.execute("INSERT OR IGNORE INTO tag_def(name,kind) SELECT DISTINCT tag,'manual' FROM file_tag_manual")
    # 目录标签
    conn.execute("INSERT OR IGNORE INTO tag_def(name,kind) SELECT DISTINCT tag,'dir' FROM file_tag_dir")
    conn.commit()
    return conn.execute('SELECT COUNT(*) FROM tag_def').fetchone()[0]

def import_tags(conn, tags_db):
    """从 tags.db 导入作品与标签"""
    if not os.path.exists(tags_db):
        return (0, 0)
    conn.execute("ATTACH DATABASE ? AS src", (tags_db,))
    try:
        conn.execute('''
            INSERT OR REPLACE INTO illust(id,user_name,user_id,title,x_restrict,page_count,fetched_at)
            SELECT id,user_name,user_id,title,x_restrict,page_count,fetched_at FROM src.illust''')
        ni = conn.total_changes
        conn.execute('INSERT OR IGNORE INTO tag(name) SELECT name FROM src.tag')
        conn.execute('''
            INSERT OR IGNORE INTO illust_tag(illust_id,tag_id)
            SELECT it.illust_id, t2.id
            FROM src.illust_tag it JOIN src.tag t1 ON t1.id=it.tag_id
            JOIN tag t2 ON t2.name=t1.name''')
        conn.execute('UPDATE tag SET cnt=(SELECT COUNT(*) FROM illust_tag WHERE tag_id=tag.id)')
        conn.commit()
        return (conn.execute('SELECT COUNT(*) FROM illust').fetchone()[0],
                conn.execute('SELECT COUNT(*) FROM illust_tag').fetchone()[0])
    finally:
        conn.execute('DETACH DATABASE src')

def rebuild_artist(conn):
    """
    重建作者聚合。

    两路来源：
      1. illust.user_name —— 正常 pixiv 作品
      2. file_author.author —— 作品已删除、或本地图集（文件名没有 pixiv ID）时
         人工指定的作者。没有这一路，「整目录作者都是同一个人」的收藏
         在侧栏里根本不会出现。
    """
    conn.execute('DELETE FROM artist')
    conn.execute('''INSERT INTO artist(name,cnt)
        SELECT u, COUNT(*) FROM (
            SELECT i.user_name u FROM file f JOIN illust i ON i.id=f.illust_id
              WHERE i.user_name IS NOT NULL AND i.user_name<>''
            UNION ALL
            SELECT fa.author u FROM file f JOIN file_author fa ON fa.file_id=f.id
        ) GROUP BY u''')
    conn.commit()
    return conn.execute('SELECT COUNT(*) FROM artist').fetchone()[0]

def main():
    """
    扫描模式（按标记文件决定扫哪些目录）：
      目录下有 GALLERY_MARK 或 .gallerymark → 纳入索引（递归）
      目录下有 .nomedia                    → 递归排除（优先级最高）
      两者都没有                            → 不扫描

    只扫描外部标记目录，仓库自身不存放图片。
    用法：
      python3 scripts/index_lib.py           全盘按标记扫描
      python3 scripts/index_lib.py --all     无视标记，全盘扫（慎用，会进几万张垃圾）
      python3 scripts/index_lib.py --only /path/a /path/b
                                             只扫指定目录（不看标记，不动其它卷）
    """
    import discover

    args = sys.argv[1:]
    scan_all = '--all' in args
    prune = '--prune' in args    # 删掉不再被扫描的卷（清历史残留）

    # --only：限定扫描目录。标签仍从该目录的 GALLERY_MARK 读（label 用元数据名），
    # 但不做标记发现、不把未参与扫描的卷置 present=0 —— 否则其余 11 个卷
    # 会在界面上被误报「未挂载」。
    only_paths = []
    if '--only' in args:
        i = args.index('--only')
        for a in args[i + 1:]:
            if a.startswith('--'):
                break
            only_paths.append(os.path.abspath(a))

    roots = []   # [(uuid, path, label)]
    restricted = bool(only_paths)

    if restricted:
        print(f'[模式] 限定目录扫描（{len(only_paths)} 个）', flush=True)
        for d in only_paths:
            meta = discover.read_meta(d) if os.path.isdir(d) else {}
            label = meta.get('name') or os.path.basename(d) or d
            uuid = 'd:' + hashlib.md5(d.encode()).hexdigest()[:12]
            print(f'        收录 {d}  → {label}', flush=True)
            roots.append((uuid, d, label))
    elif scan_all:
        # --all：把配置里的每个扫描根整个吞进来（慎用）
        for i, r in enumerate(discover.SCAN_ROOTS):
            roots.append((f'storage{i}', r, f'全盘 {r}'))
        print('[模式] 全盘无差别扫描（会包含缓存/表情包等）', flush=True)
    else:
        # 全盘发现标记目录
        print('[发现] 扫描标记文件 GALLERY_MARK / .gallerymark …', flush=True)
        found, visited = discover.discover_roots()
        print(f'        检查 {visited} 个目录，找到 {len(found)} 个标记目录', flush=True)
        for d, meta in found:
            label = meta.get('name') or os.path.basename(d) or d
            # uuid 用绝对路径的短哈希，保证同一目录跨次稳定
            uuid = 'd:' + hashlib.md5(d.encode()).hexdigest()[:12]
            roots.append((uuid, d, label))

    conn = sqlite3.connect(DB)
    init_db(conn)
    migrate_keys(conn)      # 老 key（name+size+mtime）→ 内容哈希，顺带搬缩略图

    total_a = total_u = total_s = total_h = total_rk = 0
    for uuid, root, label in roots:
        ok = os.path.isdir(root)
        print(f'[扫描] {label}  {root}  {"OK" if ok else "未挂载"}', flush=True)
        if not ok:
            continue
        a, u, s, h, _, rk = scan_volume(conn, uuid, root, label)
        print(f'        新增 {a}  更新 {u}  未变 {s}  算哈希 {h}  重定key {rk}', flush=True)
        total_a += a; total_u += u; total_s += s; total_h += h; total_rk += rk

    # 标记不在的卷：按 uuid 判断（root_path 可能因挂载点变化而不同）
    present_uuids = {u for u, r, _ in roots if os.path.isdir(r)}
    if restricted:
        # 限定目录扫描：本次没参与的卷原样保留，绝不置 0。
        # 只做一件安全的事——路径此刻确实在的，把 present 校正回 1
        # （此前跑过 --all 会把所有卷刷成 0，界面上全成了「未挂载」）。
        for vid, uu, rp in conn.execute('SELECT id, uuid, root_path FROM volume').fetchall():
            if uu in present_uuids:
                continue
            if os.path.isdir(rp):
                conn.execute('UPDATE volume SET present=1 WHERE id=?', (vid,))
        conn.commit()
    else:
        for vid, uu in conn.execute('SELECT id, uuid FROM volume').fetchall():
            conn.execute('UPDATE volume SET present=? WHERE id=?',
                         (1 if uu in present_uuids else 0, vid))
        conn.commit()

    # --prune：删除本次未参与扫描的卷及其所有文件/系列（清历史残留）
    if prune:
        stale = [vid for vid, uu in conn.execute('SELECT id,uuid FROM volume').fetchall()
                 if uu not in present_uuids]
        if stale:
            ph = ','.join('?' * len(stale))
            nf = conn.execute(f'SELECT COUNT(*) FROM file WHERE volume_id IN ({ph})', stale).fetchone()[0]
            conn.execute(f'DELETE FROM file_series WHERE file_id IN '
                         f'(SELECT id FROM file WHERE volume_id IN ({ph}))', stale)
            conn.execute(f'DELETE FROM file_tag WHERE file_id IN '
                         f'(SELECT id FROM file WHERE volume_id IN ({ph}))', stale)
            conn.execute(f'DELETE FROM file WHERE volume_id IN ({ph})', stale)
            conn.execute(f'DELETE FROM volume WHERE id IN ({ph})', stale)
            conn.commit()
            print(f'[清理] 删除 {len(stale)} 个未扫描卷，{nf} 个文件记录', flush=True)

    print('[导入] tags.db', flush=True)
    ni, nl = import_tags(conn, TAGS_DB)
    na = rebuild_artist(conn)
    nf = rebuild_file_tag(conn)
    print(f'        作品 {ni}  标签关联 {nl}  作者 {na}  文件标签 {nf}', flush=True)

    # 同内容文件互相继承作品ID（文件名丢了 pixiv ID 也能拿回作者/标签）
    n_inherit = inherit_by_hash(conn)
    if n_inherit:
        print(f'[哈希继承] 按内容补齐作品ID {n_inherit} 个文件', flush=True)
        na = rebuild_artist(conn)
        nf = rebuild_file_tag(conn)
        print(f'        重建：作者 {na}  文件标签 {nf}', flush=True)

    # 目录级元数据（GALLERY_MARK 里的标签/来源）
    try:
        import metadata as meta_mod
        nd, nt = import_dir_meta(conn, meta_mod)
        ntd = rebuild_tag_def(conn)
        print(f'[元数据] 目录 {nd}  目录标签铺开 {nt}  标签定义 {ntd}', flush=True)
    except Exception as e:
        print(f'[元数据] 跳过: {e}', flush=True)

    stats = conn.execute('''
        SELECT COUNT(*) AS files,
               SUM(illust_id IS NOT NULL) AS with_id,
               SUM(thumb) AS thumbed
        FROM file''').fetchone()
    print(f'[完成] 文件 {stats[0]}  有作品ID {stats[1]}  已生成缩略图 {stats[2]}', flush=True)
    print(f'       新增 {total_a} 更新 {total_u} 未变 {total_s} 算哈希 {total_h} 重定key {total_rk}', flush=True)

    # 自动清理源文件已不存在的记录（避免缩略图 404、点击无反应）
    n_gone = prune_gone(conn)
    if n_gone:
        # 清理后重建标签/作者统计
        nf2 = rebuild_file_tag(conn)
        na2 = rebuild_artist(conn)
        print(f'        重建：文件标签 {nf2}  作者 {na2}', flush=True)

    # 系列聚合（同系列 = 文件名前缀相同、尾部序号不同）
    try:
        import build_series
        print('[系列聚合]', flush=True)
        build_series.rebuild(conn)
    except Exception as e:
        print(f'        系列聚合跳过: {e}', flush=True)

    conn.close()

if __name__ == '__main__':
    main()
