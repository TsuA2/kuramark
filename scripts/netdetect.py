#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
网络源自动检测与切换

背景（源码考证结论，见 README）：
  PixEz 的「免代理」不是用第三方转发站，而是把 pixiv 官方域名硬编码成官方 IP，
  配合 sni:false 绕开 SNI 阻断。它的三种模式：
    standard 正常 TLS
    compat   DNS 覆盖官方 IP + 跳过证书校验 + sni:false
    ech      ECH + Cloudflare DoH

  但实测本机环境下：
    官方 IP 直连 → TLS handshake 被 reset（SNI 阻断已升级到按 IP 拦）
    第三方反代 i.pixiv.re / i.pixiv.nl → 完全可用

所以本模块做的是「按实测结果自动选源」，而不是照搬 PixEz 的 IP 硬编码。

能力边界（实测）：
  ✔ 图片：官方 i.pximg.net / 反代 i.pixiv.re / i.pixiv.nl  —— 三种都能取图
  ✘ API ：官方 app-api / www.pixiv.net 均不可达；
          反代只做图片，不转发 API。所以「取标签」必须走代理。
"""
import os, sys, time, json, socket, ssl, urllib.request, urllib.error

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

CACHE = os.path.join(CFG.work_dir, 'net_state.json')
CACHE_TTL = 1800          # 30 分钟内不重复探测

# ---- 候选源 ----
IMG_SOURCES = [
    ('official', 'https://i.pximg.net'),
    ('pixiv.re',  'https://i.pixiv.re'),
    ('pixiv.nl',  'https://i.pixiv.nl'),
]

API_ENDPOINTS = [
    ('official', 'https://www.pixiv.net/ajax/illust/{id}'),
    ('app-api',  'https://app-api.pixiv.net/v1/illust/detail?illust_id={id}'),
]

# 探测用图（固定的一张公开作品第一页）
PROBE_ID = '142837608'
PROBE_PATH = f'/img-master/img/2026/03/28/13/00/03/{PROBE_ID}_p0_master1200.jpg'

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36'


def _opener(use_proxy=True):
    """
    构造 opener。
      use_proxy=True  → 读 http_proxy/https_proxy 环境变量（官方源需要代理才能通）
      use_proxy=False → 直连（反代站本身就在墙外，不该被墙内代理拦住）

    为什么要分开：实测配了错误代理时，如果反代也走代理，会全部失败；
    反代本来就可用，强制直连更稳。
    """
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    handlers = []
    if use_proxy:
        handlers.append(urllib.request.ProxyHandler())      # 空 = 读环境变量
    else:
        handlers.append(urllib.request.ProxyHandler({}))    # 空 dict = 强制直连
    handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


def _req(url, timeout=8, head=False, headers=None, use_proxy=True):
    h = {'User-Agent': UA, 'Referer': 'https://www.pixiv.net/'}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h, method='HEAD' if head else 'GET')
    return _opener(use_proxy).open(req, timeout=timeout)


def probe_image(base, timeout=8):
    """测图片源是否可用（只读前 4KB，不下载整图）"""
    # 官方源走代理，反代站强制直连（避免坏代理把可用源一起拖垮）
    use_proxy = 'pximg.net' in base
    try:
        r = _req(base + PROBE_PATH, timeout=timeout, use_proxy=use_proxy)
        if r.status not in (200, 206):
            return False, f'http {r.status}'
        head = r.read(4096)
        r.close()
        if head[:2] == b'\xff\xd8':          # JPEG magic
            return True, 'ok'
        if head[:8] == b'\x89PNG\r\n\x1a\n':  # PNG magic
            return True, 'ok'
        return False, 'not an image'
    except urllib.error.HTTPError as e:
        return False, f'http {e.code}'
    except Exception as e:
        return False, type(e).__name__


def probe_api():
    """测 API 是否可用（能否取到标签 JSON）"""
    url = f'https://www.pixiv.net/ajax/illust/{PROBE_ID}'
    try:
        r = _req(url, timeout=10, headers={'Accept': 'application/json'}, use_proxy=True)
        raw = r.read(2048)
        r.close()
        if b'"error":false' in raw or b'"tags"' in raw:
            return True, 'ok'
        return False, f'http {r.status}'
    except urllib.error.HTTPError as e:
        return False, f'http {e.code}'
    except Exception as e:
        return False, type(e).__name__


def detect(force=False):
    """
    探测当前网络环境，返回：
    {
      'ts': 时间戳,
      'image': {'source': 'pixiv.re', 'base': 'https://i.pixiv.re', 'all': {...}},
      'api':   {'ok': False, 'reason': 'timeout'},
    }
    结果缓存 30 分钟。
    """
    if not force and os.path.exists(CACHE):
        try:
            with open(CACHE, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if time.time() - d.get('ts', 0) < CACHE_TTL:
                return d
        except Exception:
            pass

    result = {'ts': int(time.time()), 'image': {}, 'api': {}}

    # --- 图片源：按优先级试，第一个成功的就用 ---
    img_all = {}
    chosen = None
    for name, base in IMG_SOURCES:
        ok, msg = probe_image(base)
        img_all[name] = {'ok': ok, 'base': base, 'msg': msg}
        if ok and chosen is None:
            chosen = {'source': name, 'base': base}
    result['image'] = {
        'source': chosen['source'] if chosen else None,
        'base': chosen['base'] if chosen else None,
        'all': img_all,
    }

    # --- API ---
    ok, msg = probe_api()
    result['api'] = {'ok': ok, 'reason': msg}

    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    try:
        with open(CACHE, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return result


def image_base(force=False):
    """返回当前可用的图片源基址，全不可用返回 None"""
    d = detect(force)
    return d.get('image', {}).get('base')


def api_ok(force=False):
    """API 是否可用（决定能不能抓标签）"""
    d = detect(force)
    return bool(d.get('api', {}).get('ok'))


def img_url(illust_id, page=0, size='master1200', date_path=None, ext='jpg', force=False):
    """
    拼出可用的图片 URL。
    反代站与官方路径结构完全一致，只需要换 host。
    """
    base = image_base(force)
    if not base:
        return None
    if date_path:
        d = date_path
    else:
        d = '2026/03/28/13/00/03'   # 兜底，正常应从 API 拿
    if size == 'original':
        return f'{base}/img-original/img/{d}/{illust_id}_p{page}.{ext}'
    return f'{base}/img-master/img/{d}/{illust_id}_p{page}_{size}.{ext}'


def proxy_env():
    """当前是否配置了代理环境变量"""
    for k in ('https_proxy', 'HTTPS_PROXY', 'http_proxy', 'HTTP_PROXY', 'all_proxy', 'ALL_PROXY'):
        if os.environ.get(k):
            return f'{k}={os.environ[k]}'
    return None


def summary(force=False):
    """给人看的摘要"""
    d = detect(force)
    lines = []
    px = proxy_env()
    lines.append(f"代理: {px or '未设置'}")
    img = d.get('image', {})
    api = d.get('api', {})
    lines.append(f"图片源: {img.get('source') or '全部不可用'}")
    for name, info in (img.get('all') or {}).items():
        mark = '✓' if info['ok'] else '✗'
        lines.append(f"  {mark} {name:10s} {info['msg']}")
    lines.append(f"标签API: {'可用' if api.get('ok') else '不可用'} ({api.get('reason')})")
    return '\n'.join(lines)


if __name__ == '__main__':
    import sys
    force = '--force' in sys.argv
    print(summary(force))
    print()
    print(json.dumps(detect(force), ensure_ascii=False, indent=2))
