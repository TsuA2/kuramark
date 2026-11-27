#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全盘扫描 + 标记文件机制

规则：
  - 目录下有 GALLERY_MARK  → **只纳入该目录本身，不含子目录**
                             （想让子目录也纳入，就在子目录里也放一个）
  - 目录下有 .nomedia      → 该目录递归排除（优先级最高）
  - 未标记的目录           → 不扫描

为什么反过来做（"标记才有"而不是"标记才排除"）：
  手机全盘 55,738 张图，其中大量是缓存、表情包、截图、游戏资源。
  默认全扫会引入几万张垃圾。默认不扫、只扫你标记的目录，才是可控的。

为什么改成非递归：
  原先"父标记涵盖子目录"会导致只想纳入一层时把整棵子树拖进来。
  现在每层的纳入都需要显式标记，粒度更可控。

GALLERY_MARK 同时是**元数据载体**（详见 metadata.py）：
  可以是纯文本（key=value 或 JSON），存目录级标签、来源、备注等。
  这样信息跟着存储走 —— 把文件夹拷到别的设备，标签也跟着过去。
"""
import os, re, sys, time, json

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 标记文件名
MARK_INCLUDE = ('GALLERY_MARK', '.gallerymark')
# 说明：不用 .gallery —— 实测 ~/Pictures/.gallery 是某个相册应用留下的目录，
#       用它做标记会误判整个 Pictures 目录。选专属名避免任何冲突。
MARK_EXCLUDE = ('.nomedia',)

# 扫描根（全盘发现标记目录的起点）
#
# 为什么不止一个根：/storage 下各卷是平级的 —— 内部存储在
# /storage/emulated/0，外置卡在 /storage/<UUID>，只写内部存储扫不到外置卡。
#
# 这些值来自 gallery.conf 的 [scan] roots，不写死在源码里：
# 每个人的存储布局不同，SD 卡 UUID 更是每台设备都不一样。
# 路径不存在时 discover_roots() 会跳过，不报错。
try:
    from config import CFG
    SCAN_ROOTS = CFG.scan_roots
except Exception:                                  # 单独运行本文件时的兜底
    SCAN_ROOTS = ['/storage/emulated/0']

# 绝对不进的目录（系统/应用私有，进了也没意义或会卡死）
HARD_SKIP = {
    'Android', 'Android/data', 'Android/obb', 'Android/media',
    '.thumbnails', '.trashed', '$RECYCLE.BIN', 'LOST.DIR',
    '.git', 'node_modules', '__pycache__',
}

IMG_EXT = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif')

def dir_has(dirpath, names, want_file=True):
    """检查目录下是否存在指定名称之一（默认要求是文件，避免同名目录误判）"""
    for n in names:
        p = os.path.join(dirpath, n)
        try:
            if want_file:
                if os.path.isfile(p):
                    return True
            else:
                if os.path.exists(p):
                    return True
        except OSError:
            continue
    return False

def read_meta(dirpath):
    """读标记文件里的可选配置（JSON），失败返回 {}"""
    for n in ('.gallerymeta', 'GALLERY_MARK'):
        p = os.path.join(dirpath, n)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, 'r', encoding='utf-8', errors='ignore') as f:
                txt = f.read(4096).strip()
            if not txt:
                return {}
            # 支持 JSON 或 key=value
            if txt.startswith('{'):
                return json.loads(txt)
            out = {}
            for line in txt.splitlines():
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                if '=' in line:
                    k, v = line.split('=', 1)
                    out[k.strip()] = v.strip()
            return out
        except Exception:
            return {}
    return {}

def discover_roots(roots=None):
    """
    遍历全盘，找出所有「被标记纳入」的目录。
    返回 [(dirpath, meta), ...]

    语义：GALLERY_MARK 只纳入它所在的这一个目录（不递归子目录）。
    想让子目录也纳入，就在子目录里也放一个标记。
    """
    roots = roots or SCAN_ROOTS
    found = []
    visited = 0

    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False,
                                                     onerror=lambda e: None):
            visited += 1

            # .nomedia → 整体剪枝（递归排除）
            if dir_has(dirpath, MARK_EXCLUDE, want_file=True):
                dirnames[:] = []
                continue

            # 硬跳过
            keep = []
            for d in dirnames:
                if d.startswith('.') and d not in ('.gallery',):
                    continue
                if d in HARD_SKIP:
                    continue
                rel = os.path.relpath(os.path.join(dirpath, d), root)
                if rel in HARD_SKIP:
                    continue
                keep.append(d)
            dirnames[:] = keep

            # 标记纳入 → 记下这个目录本身。
            # 注意：不剪枝，继续往下走 —— 子目录只有在自己也放了标记时才纳入，
            # 这样 GALLERY_MARK 的语义是「只扫所在目录」，不含子目录。
            if dir_has(dirpath, MARK_INCLUDE):
                found.append((dirpath, read_meta(dirpath)))
                # 不 dirnames[:] = []，保留继续遍历
                continue

    return found, visited

def _write_mark(path, meta, json_style=False):
    """
    把元数据写回标记文件。

    风格跟随原文件：原来是 JSON 就写 JSON，否则写 key=value。
    key=value 形式下，tags 这类列表用逗号拼起来 —— 与 read_meta 的解析对得上。
    """
    if not meta:
        # 空元数据：写一个空文件，仍然起到「标记」作用
        with open(path, 'w', encoding='utf-8') as f:
            f.write('')
        return
    if json_style:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
            f.write('\n')
        return
    lines = []
    for k, v in meta.items():
        if isinstance(v, (list, tuple)):
            v = ', '.join(str(x) for x in v)
        elif isinstance(v, bool):
            v = '1' if v else '0'
        lines.append(f'{k}={v}')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


def _shorten(path):
    """把扫描根前缀换成 ~ ，让输出短一点（纯显示用）"""
    for root in SCAN_ROOTS:
        r = root.rstrip('/') + '/'
        if path.startswith(r):
            return '~/' + path[len(r):]
        if path == root.rstrip('/'):
            return '~'
    return path


def scan_stats(dirpath):
    """粗略统计目录下图片数（用于给用户看收益）"""
    n = 0
    for dp, dn, fn in os.walk(dirpath, onerror=lambda e: None):
        dn[:] = [d for d in dn if not d.startswith('.') and d not in HARD_SKIP]
        for f in fn:
            if f.lower().endswith(IMG_EXT):
                n += 1
    return n

def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'list'

    if cmd == 'list':
        t0 = time.time()
        found, visited = discover_roots()
        el = time.time() - t0
        print(f'扫描 {visited} 个目录，耗时 {el:.1f}s\n')
        if not found:
            print('没有找到任何标记目录。')
            print('在你想纳入的目录下建一个空文件 GALLERY_MARK 即可。')
            return
        print(f'找到 {len(found)} 个标记目录：\n')
        total = 0
        for d, meta in found:
            n = scan_stats(d)
            total += n
            rel = _shorten(d)
            extra = f'  {meta}' if meta else ''
            print(f'  {n:6d} 张  {rel}{extra}')
        print(f'\n合计 {total} 张')

    elif cmd == 'mark':
        if len(sys.argv) < 3:
            print('用法: discover.py mark <目录> [名称]')
            return
        d = os.path.abspath(sys.argv[2])
        if not os.path.isdir(d):
            print(f'目录不存在: {d}')
            return
        p = os.path.join(d, 'GALLERY_MARK')
        existed = os.path.exists(p)

        # 关键：已有标记文件绝不清空。
        # GALLERY_MARK 同时是元数据载体（tags / source / note / locked 都在里面），
        # 早期实现直接 open('w') 覆盖，等于「重新标记一次就把目录标签全删了」。
        # 现在只在「文件不存在」时新建；给了名称就只改 name 一项，其余原样保留。
        if existed and len(sys.argv) <= 3:
            print(f'已标记，未改动: {p}')
            print(f'  现有内容: {read_meta(d)}')
            print(f'  该目录下有 {scan_stats(d)} 张图片')
            return

        meta = read_meta(d) if existed else {}
        if len(sys.argv) > 3:
            meta['name'] = sys.argv[3]

        _write_mark(p, meta, json_style=p.endswith('.json'))
        print(f'{"已更新" if existed else "已标记"}: {p}')
        if meta:
            print(f'  内容: {meta}')
        print(f'该目录下有 {scan_stats(d)} 张图片')

    elif cmd == 'unmark':
        if len(sys.argv) < 3:
            print('用法: unmark <目录>')
            return
        d = os.path.abspath(sys.argv[2])
        for n in MARK_INCLUDE:
            p = os.path.join(d, n)
            if os.path.exists(p):
                os.remove(p)
                print(f'已移除: {p}')

if __name__ == '__main__':
    main()
