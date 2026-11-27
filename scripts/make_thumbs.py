#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
缩略图批生成器 —— 落内部存储，原图只读不写

key = 内容哈希（blake2b-128），所以：
  - 同一张图的多份（不同文件名/目录/卷）共用一张缩略图，只解码一次
  - 改名、移动后 key 不变，缩略图不会失联
  - 老库里 md5(name+size+mtime) 形式的 key 会在下次扫描时自动迁到哈希 key

实现要点：
  JPEG 用 draft() 预降采样，大图解码能快数倍
  多线程并行（按 CPU 数）：I/O 与解码混合负载下比多进程省内存
"""
import os, sys, time, sqlite3, argparse
from concurrent.futures import ThreadPoolExecutor

BASE   = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

DB      = CFG.media_db
THUMBS  = CFG.thumbs
SIZE    = CFG.thumb_size
QUALITY = CFG.thumb_quality
SUBDIR  = 2   # 缩略图按 key 前2位分桶，避免单目录万级文件

def thumb_path(key):
    return os.path.join(THUMBS, key[:SUBDIR], key + '.jpg')

def ensure_dirs():
    os.makedirs(THUMBS, exist_ok=True)

def one(args):
    """
    生成单个缩略图，返回 (fid, w, h, thumbsize, 状态)。

    key 就是内容哈希，所以同一张图的多份（不同文件名/目录/卷）共用一张缩略图：
    后到的那份 dst 已存在直接 skip，但**宽高仍要回填**——
    要么用已知兄弟行的尺寸（known），要么只读图片头拿尺寸（不解码，很快）。
    """
    fid, src, key, force, known = args
    dst = thumb_path(key)
    if not force and os.path.exists(dst):
        if known:
            return (fid, known[0], known[1], os.path.getsize(dst), 'skip')
        try:
            from PIL import Image
            with Image.open(src) as im:
                return (fid, im.size[0], im.size[1], os.path.getsize(dst), 'skip')
        except Exception:
            return (fid, 0, 0, 0, 'skip')
    try:
        from PIL import Image, ImageFile
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        Image.MAX_IMAGE_PIXELS = None
        im = Image.open(src)
        # JPEG 快速预降采样，大幅加速
        try:
            im.draft('RGB', (SIZE * 2, SIZE * 2))
        except Exception:
            pass
        w, h = im.size
        im.thumbnail((SIZE, SIZE), Image.LANCZOS)
        if im.mode not in ('RGB', 'L'):
            im = im.convert('RGB')
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        im.save(dst, 'JPEG', quality=QUALITY, optimize=True)
        return (fid, w, h, os.path.getsize(dst), 'ok')
    except Exception as e:
        return (fid, None, None, 0, str(e)[:60])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--force', action='store_true', help='重新生成已有缩略图')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--workers', type=int, default=os.cpu_count() or 4)
    a = ap.parse_args()

    ensure_dirs()

    # 先确认 Pillow 可用。缺它时每张图都会静默失败，最后只显示一个 fail=N，
    # 让人完全看不出原因（这是最常见的安装问题，值得单独拦一道）。
    try:
        import PIL  # noqa: F401
    except ImportError:
        print('缺少 Pillow —— 生成缩略图需要它。')
        print('')
        print('  安装：pip install Pillow')
        print('  若提示找不到 pip：python3 -m pip install Pillow')
        print('')
        print('装好后重新运行本脚本；已生成的缩略图不会重做，会接着往下做。')
        return 1

    conn = sqlite3.connect(DB)
    q = '''SELECT f.id, v.root_path, f.rel_path, f.key, f.thumb, f.width, f.height
           FROM file f JOIN volume v ON v.id=f.volume_id
           WHERE v.present=1'''
    if not a.force:
        q += ' AND f.thumb=0'
    if a.limit:
        q += f' LIMIT {a.limit}'
    rows = conn.execute(q).fetchall()

    # 同 key（=同内容哈希）的已知尺寸：整批共用，避免每份都去读图片头
    known = {}
    for k, w, h in conn.execute(
            'SELECT key, width, height FROM file WHERE thumb=1 AND key IS NOT NULL '
            'AND width>0 AND height>0'):
        known.setdefault(k, (w, h))

    tasks = []
    missing = 0
    seen = {}          # key → 本批已排队的 fid（同内容只解一次码）
    dup_queued = 0
    for fid, root, rel, key, th, w, h in rows:
        src = os.path.join(root, rel)
        if not os.path.exists(src):
            missing += 1
            continue
        if not key:
            continue
        if key in seen:
            # 同一张图的另一份：等第一份渲染完直接 skip
            dup_queued += 1
        seen[key] = fid
        kk = known.get(key) or ((w, h) if (w and h) else None)
        tasks.append((fid, src, key, a.force, kk))

    print(f'待处理 {len(tasks)} 行（源文件缺失 {missing}，同内容重复 {dup_queued}），'
          f'{a.workers} 线程', flush=True)
    if not tasks:
        conn.close(); return

    t0 = time.time()
    done = fail = skipped = 0
    upd = []
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        for i, (fid, w, h, tsz, st) in enumerate(pool.map(one, tasks), 1):
            if w is None:
                fail += 1
            elif st == 'skip':
                skipped += 1
                # skip 也要回填尺寸，否则「有缩略图但宽高为0」会被按比例筛选漏掉
                if w or h:
                    upd.append((w, h, fid))
            else:
                done += 1
                upd.append((w, h, fid))
            if len(upd) >= 400:
                conn.executemany('UPDATE file SET width=?,height=?,thumb=1 WHERE id=?', upd)
                conn.commit(); upd = []
            if i % 500 == 0:
                el = time.time() - t0
                print(f'  {i}/{len(tasks)}  ok={done} skip={skipped} fail={fail}  '
                      f'{el:.0f}s  剩余~{el/i*(len(tasks)-i)/60:.1f}min', flush=True)
    if upd:
        conn.executemany('UPDATE file SET width=?,height=?,thumb=1 WHERE id=?', upd)
    conn.commit()

    n = conn.execute('SELECT COUNT(*) FROM file WHERE thumb=1').fetchone()[0]
    print(f'完成 {time.time()-t0:.0f}s  ok={done} skip={skipped} fail={fail}  库内已有缩略图={n}', flush=True)

    # 有失败时把最常见的原因点出来 —— 否则光看一个数字无从下手。
    if fail:
        if fail == len(tasks):
            print('')
            print('全部失败。最常见的原因是图片格式不被支持，或文件已损坏。')
            print('可先单独试一张，看具体报错：')
            print('  python3 -c "from PIL import Image; Image.open(%r)"' % tasks[0][1])
        else:
            print(f'部分失败（{fail}/{len(tasks)}）。这些文件会被跳过，不影响其余图片；')
            print('重复运行本脚本会再次尝试它们。')
    conn.close()

if __name__ == '__main__':
    sys.exit(main() or 0)
