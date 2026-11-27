#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GALLERY_MARK 元数据读写

设计目标：**信息跟着文件走**。
把标签/来源/备注写进目录里的 GALLERY_MARK，整个文件夹拷到别的设备、
换电脑、发给别人，信息都还在，不依赖本机的 media.db。

格式（两种都支持，自动识别）：

1) 简单 key=value（人类手写友好）
```
# 注释行
name=示例目录
source=manual
tags=初音ミク, VOCALOID, 白发
note=2024 年收的一批
locked=1
```

2) JSON（程序写入更稳，支持嵌套）
```json
{
  "name": "示例目录",
  "source": "manual",
  "tags": ["初音ミク", "VOCALOID"],
  "note": "...",
  "updated": 1795596603
}
```

字段说明：
  name     显示名
  source   来源标记：pixiv / twitter / manual / other（自定义字符串）
  tags     标签列表，逗号分隔（kv 格式）或数组（json 格式）
  note     备注
  locked   1 = 不允许追踪脚本回写（保护手工编辑）
  updated  最后修改时间戳（自动维护）
"""
import os, re, json, time

MARK_NAMES = ('GALLERY_MARK', '.gallerymark')
MARK_DEFAULT = 'GALLERY_MARK'

# 允许的 kv 字段
KV_KEYS = ('name', 'source', 'tags', 'note', 'locked', 'updated')

def _mark_path(dirpath):
    for n in MARK_NAMES:
        p = os.path.join(dirpath, n)
        if os.path.isfile(p):
            return p
    return None

def _default_path(dirpath):
    # 优先复用已存在的名字，否则用默认
    for n in MARK_NAMES:
        p = os.path.join(dirpath, n)
        if os.path.isfile(p):
            return p
    return os.path.join(dirpath, MARK_DEFAULT)

def parse_text(txt):
    """解析 GALLERY_MARK 内容 → dict"""
    txt = (txt or '').strip()
    if not txt:
        return {}
    if txt.startswith('{'):
        try:
            d = json.loads(txt)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}
    out = {}
    for line in txt.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if '=' not in line:
            continue
        k, v = line.split('=', 1)
        k = k.strip()
        v = v.strip()
        if not k:
            continue
        if k == 'tags':
            out['tags'] = [x.strip() for x in re.split(r'[,，;；]', v) if x.strip()]
        elif k == 'locked':
            out['locked'] = 1 if v in ('1', 'true', 'yes', 'on') else 0
        elif k == 'updated':
            try:
                out['updated'] = int(v)
            except ValueError:
                pass
        else:
            out[k] = v
    return out

def read(dirpath):
    """读目录的元数据，没有标记返回 None，有标记但空返回 {}"""
    p = _mark_path(dirpath)
    if not p:
        return None
    try:
        with open(p, 'r', encoding='utf-8', errors='ignore') as f:
            return parse_text(f.read(65536))
    except Exception:
        return {}

def write(dirpath, meta, as_json=False):
    """写元数据。as_json=True 用 JSON 格式（程序回写用）"""
    p = _default_path(dirpath)
    meta = dict(meta or {})
    meta['updated'] = int(time.time())
    if as_json:
        body = json.dumps(meta, ensure_ascii=False, indent=2)
    else:
        lines = []
        for k in ('name', 'source'):
            if meta.get(k):
                lines.append(f'{k}={meta[k]}')
        if meta.get('tags'):
            lines.append('tags=' + ', '.join(meta['tags']))
        if meta.get('note'):
            for i, ln in enumerate(str(meta['note']).splitlines()):
                lines.append(('note=' if i == 0 else '#  ') + ln)
        if meta.get('locked'):
            lines.append('locked=1')
        lines.append(f"updated={meta['updated']}")
        # 保留其它自定义 kv
        for k, v in meta.items():
            if k in ('name', 'source', 'tags', 'note', 'locked', 'updated'):
                continue
            if isinstance(v, (str, int, float)):
                lines.append(f'{k}={v}')
        body = '\n'.join(lines) + '\n'
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(body)
    os.replace(tmp, p)
    return p

def add_tag(dirpath, tag, source='manual'):
    """给目录加一个标签（不改动其他字段）"""
    meta = read(dirpath) or {}
    if meta.get('locked'):
        return False, 'locked'
    tags = meta.get('tags') or []
    if tag in tags:
        return False, 'exists'
    tags.append(tag)
    meta['tags'] = tags
    if not meta.get('source'):
        meta['source'] = source
    write(dirpath, meta, as_json=True)
    return True, 'added'

def remove_tag(dirpath, tag):
    meta = read(dirpath)
    if meta is None:
        return False, 'no mark'
    if meta.get('locked'):
        return False, 'locked'
    tags = meta.get('tags') or []
    if tag not in tags:
        return False, 'not found'
    tags = [t for t in tags if t != tag]
    meta['tags'] = tags
    write(dirpath, meta, as_json=True)
    return True, 'removed'

def has_mark(dirpath):
    return _mark_path(dirpath) is not None

if __name__ == '__main__':
    import sys
    if len(sys.argv) < 2:
        print('用法:')
        print('  metadata.py show <目录>')
        print('  metadata.py add-tag <目录> <标签> [来源]')
        print('  metadata.py rm-tag <目录> <标签>')
        print('  metadata.py set <目录> key=value ...')
        sys.exit(1)
    cmd = sys.argv[1]
    d = sys.argv[2] if len(sys.argv) > 2 else '.'
    if cmd == 'show':
        m = read(d)
        print(json.dumps(m, ensure_ascii=False, indent=2) if m is not None else '(无标记)')
    elif cmd == 'add-tag':
        tag = sys.argv[3]
        src = sys.argv[4] if len(sys.argv) > 4 else 'manual'
        print(add_tag(d, tag, src))
    elif cmd == 'rm-tag':
        print(remove_tag(d, sys.argv[3]))
    elif cmd == 'set':
        meta = read(d) or {}
        for kv in sys.argv[3:]:
            if '=' in kv:
                k, v = kv.split('=', 1)
                meta[k.strip()] = v.strip()
        print(write(d, meta, as_json=True))
