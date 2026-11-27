#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pixiv 作者作品批量下载器 —— 反代优先，原站兜底

设计依据（全部本机实测，见 README / netdetect.py）：
  反代站 i.pixiv.re / i.pixiv.nl 与官方 i.pximg.net 的**路径结构完全一致**，
  换 host 即可取图。所以「优先反代、连不上用原站」只是换 host + 顺序。

  与 netdetect.py 的差别（重要）：
    项目里 server.py 的取图顺序是「官方优先 → 反代降级」。
    本脚本按需求反着来：「反代优先 → 官方兜底」。
    所以不复用 netdetect.detect() 的排序结论，只复用它的候选表和 UA。

实测结论（决定实现方式）：
  1. /ajax/user/{uid}/profile/all          一次返回全部作品 ID（不分页，1612 条一次拿全）
  2. /ajax/user/{uid}/profile/illusts?...  批量最多 100 个 ids，150 就 400
     返回的 works[].url 里带「日期路径 + 内容 hash」：
       https://i.pximg.net/c/250x250_80_a2/img-master/img/2026/11/26/12/00/10/152504029-ac8cb6c8..._p0_square1200.jpg
     直接抠出 2026/11/26/12/00/10 和 hash，**不用再逐作品调详情 API**。
  3. 原图 URL 两种写法都通（都返回同一字节数）：
       /img-original/img/{日期}/{id}-{hash}_p{N}.{ext}
       /img-original/img/{日期}/{id}_p{N}.{ext}
     先试带 hash，再试不带，最后换扩展名（jpg→png）。
  4. 多页作品：_p0.._p{pageCount-1}，越界 404（10 页作品 p10 → 404）
  5. 动图（illustType=2）：原图是 "_ugoira0.jpg" 静帧；
     真动画在 /img-zip-ugoira/img/{日期}/{id}_ugoira600x600.zip，三个源都 200 application/zip
  6. 限流（REPORT.md 实测）：16 并发 0 间隔 → 60/200 触发 429，惩罚期 270s+。
     安全配置 6 并发 + 1.0s 间隔 + UA 轮换。本脚本默认 4 并发 0.6s，更保守。

用法：
  python3 scripts/pixiv_author_dl.py 11                    # 作者 uid
  python3 scripts/pixiv_author_dl.py https://www.pixiv.net/users/11
  python3 scripts/pixiv_author_dl.py 11 --dry-run          # 只看要下多少
  python3 scripts/pixiv_author_dl.py 11 --limit 5 --verbose
  python3 scripts/pixiv_author_dl.py 11 -o /path/out --type illust --workers 3
"""
import os
import re
import sys
import json
import time
import random
import argparse
import threading
import datetime
import urllib.parse
import urllib.request
import urllib.error
import ssl
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, 'scripts'))


def _default_out():
    """默认下载根目录 —— 走集中配置（gallery.conf 的 [paths] downloads）"""
    try:
        from config import CFG
        return CFG.downloads
    except Exception:
        return os.path.join(BASE, 'downloads')

# ---------------------------------------------------------------- 代理

# 是否让所有请求走代理。由 configure_proxy() 按 --proxy / 环境变量决定。
# 不写死：同一个脚本在「有代理」和「没代理」两种网络下都要能用。
USE_PROXY = False


def configure_proxy(proxy_arg=None):
    """
    设置全局代理。

    优先级：--proxy 参数 > http_proxy/https_proxy/all_proxy 环境变量 > 直连

    --proxy 支持三种写法：
        127.0.0.1:7890              → 自动补 http://
        http://127.0.0.1:7890
        socks5://127.0.0.1:7891     → urllib 不支持 socks，这里明确报错
    """
    global USE_PROXY
    val = proxy_arg
    if not val:
        for k in ('https_proxy', 'HTTPS_PROXY', 'http_proxy', 'HTTP_PROXY',
                  'all_proxy', 'ALL_PROXY'):
            if os.environ.get(k):
                val = os.environ[k]
                break
    if not val:
        USE_PROXY = False
        return None
    if '://' not in val:
        val = 'http://' + val
    if val.startswith('socks'):
        raise SystemExit(
            'urllib 不支持 socks 代理。请改用 Clash 的 HTTP 端口（通常是 7890），'
            '例如 --proxy 127.0.0.1:7890')
    for k in ('http_proxy', 'https_proxy', 'all_proxy',
              'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        os.environ[k] = val
    USE_PROXY = True
    return val


# ---------------------------------------------------------------- 候选源

# 顺序即初始优先级：反代优先，官方兜底（与 server.py 相反，符合本脚本需求）。
# 起步顺序只作初始值，运行时按实测速度重排（见 SourcePool），
# 所以这里放「实测能通」的源即可，不必纠结排序。
#
# 来源：PixivFE 官方文档的公共图床清单
#   https://pixivfe-docs.pages.dev/public-image-proxies
# 本机实测（开代理、950KB 整图、多轮）：
#   ✓ official  295-427KB/s      ✓ spacetimee 375-749KB/s
#   ✓ pixiv.cat 385-514KB/s      ✓ pixiv.nl   393-488KB/s
#   ✓ pixiv.re  64-521KB/s       ✓ ducks.party 70-198KB/s
#   ✓ darkness  112-178KB/s
#   ✗ cocomi 403  ✗ yuki.sh / obfs.dev / tatakai / chaotic.ninja SSLEOFError
#   ✗ exozy.me SSLError  ✗ 169889 301  ✗ suimoe 502/timeout
# 不可用的不进列表，省得每次探测白等超时。
IMG_SOURCES = [
    ('pixiv.cat',  'https://i.pixiv.cat'),
    ('spacetimee', 'https://prox.spacetimee.xyz'),
    ('pixiv.re',   'https://i.pixiv.re'),
    ('pixiv.nl',   'https://i.pixiv.nl'),
    ('ducks',      'https://pixiv.ducks.party'),
    ('darkness',   'https://pixiv.darkness.services'),
    ('official',   'https://i.pximg.net'),
]

UAS = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36',
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36',
]

WEB = 'https://www.pixiv.net'
REFERER = WEB + '/'

# 文件名里不能出现的字符
BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')

# works[].url → 日期路径 + 作品ID + 内容 hash
# 实测缩略图有四种形态，前缀不固定，所以只认「/日期路径/ID-可选hash」这一核心：
#   /img-master/img/2026/11/26/12/00/10/152504029-ac8cb6c8..._p0_square1200.jpg
#   /img-master/img/2026/11/02/23/34/08/151612281_square1200.jpg        （动图，无 pN 无 hash）
#   /custom-thumb/img/2026/11/25/12/01/16/152468186-9b04a579..._p0_custom1200.jpg
#   /img-master/img/.../xxxxx_p0_master1200.jpg                          （无 hash）
RE_WORK_URL = re.compile(
    r'/(\d{4}/\d{2}/\d{2}/\d{2}/\d{2}/\d{2})/(\d+)(?:-([0-9a-f]{8,}))?')

IMG_EXT = ('jpg', 'png', 'gif')


def sniff_ext(data):
    """按魔数判断真实扩展名；不是已知图片/zip 返回 None"""
    if not data:
        return None
    if data[:2] == b'\xff\xd8':
        return 'jpg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if data[:6][:3] == b'GIF':
        return 'gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    if data[:2] == b'PK':
        return 'zip'
    if data[:2] == b'BM':
        return 'bmp'
    return None


def log(*a):
    print(*a, flush=True)


def safe_name(name):
    """作者名 → 安全文件名（保留 unicode，替换非法字符）"""
    s = BAD_CHARS.sub('_', str(name or '')).strip().strip('.')
    return s[:80] or 'unknown'


def find_existing(dirpath, base_names, exts=('jpg', 'png', 'gif', 'webp', 'bmp')):
    """
    找出 base_names 里任一前缀 + 任一已知后缀 的已存在文件。

    两个历史坑都要覆盖：
      1. pixiv 原图后缀不固定（jpg/png/gif），只按 .jpg 判断会把已下好的 png 再下一遍；
      2. 作者改名后文件名前缀还是旧名（需求要求「改名不更新文件名」），
         所以必须把「历史作者名」也当作候选前缀，否则改名后整库重下。
    """
    if isinstance(base_names, str):
        base_names = [base_names]
    for bn in base_names:
        for e in exts:
            p = os.path.join(dirpath, f'{bn}.{e}')
            try:
                if os.path.isfile(p) and os.path.getsize(p) > 0:
                    return p
            except OSError:
                continue
    return None


def page_name(author_safe, iid, page, pad=2):
    """
    文件名规则（按用户给定的 JS 逻辑）：
        {画师名}_{插画ID}_{序号补零}.{后缀}

    对应原文：
        let p = newIndex.toString().padStart(2, '0');
        return illust.user.name + "_" + illust.id + "_" + p + "." + mime;

    注意：`p` 只是变量名，**不是**字面量字母 p，拼出来是 `作者名_151534854_00.jpg`。
    序号 0 起，补零到 pad 位；作品超 100 页用 --pad 3。
    """
    return f'{author_safe}_{iid}_{str(page).zfill(pad)}'


def resolve_author_dir(parent, uid, author_safe):
    """
    确定该作者的输出目录，并在改名时自动改目录名。

    目录名规则：{画师名}_{作者ID}
      例：作者名_12345678

    为什么要扫 parent 而不是只信 state：
      用户可能手动删了 .pixiv_dl_state.json，或者把下载目录搬走过。
      以「目录名以 _{uid} 结尾」为准去认领旧目录，比只信状态文件可靠。
      认领到旧目录（名字不同）就 os.rename 成新名字 —— 这正是「改名自动跟随」。
    """
    want = f'{author_safe}_{uid}'
    want_path = os.path.join(parent, want)
    if os.path.isdir(want_path):
        return want_path, None

    # 找以 _<uid> 结尾的已有目录
    olds = []
    try:
        for n in os.listdir(parent):
            p = os.path.join(parent, n)
            if not os.path.isdir(p):
                continue
            if n == want:
                continue
            if n.endswith(f'_{uid}'):
                olds.append(p)
    except OSError:
        pass

    if olds:
        # 有多个（例如残留）时选 mtime 最新的那个
        olds.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        src = olds[0]
        old_name = os.path.basename(src)
        try:
            os.rename(src, want_path)
            return want_path, (old_name, want)
        except OSError:
            return src, None
    return want_path, None


# ---------------------------------------------------------------- 网络层

class Net:
    """
    统一请求层。

    代理策略（实测修正过一次，别再退回去）：
      原先照 netdetect.py 的做法「反代强制直连、官方走代理」，
      理由是「坏代理会把反代一起拖垮」。

      实测结论相反：**在需要代理的网络环境里，反代同样必须走代理**。
      不开代理时 i.pixiv.re / i.pixiv.nl / quirks 那一票反代全都在
      TLS 握手阶段就开始超时或 reset（实测 75% 成功率、单请求 3-20 秒），
      开了代理后 7 个源全部 140-750KB/s。
      所以现在由 --proxy / http(s)_proxy 统一决定，不再按源区别对待：

        有代理       → 所有源都走代理
        无代理       → 所有源都直连

      这样两种情况下的行为都可解释，也符合「谁能通就用谁」的初衷。
    """

    def __init__(self, timeout=20, use_env_proxy=True, cookie=None):
        self.timeout = timeout
        self.use_env_proxy = use_env_proxy
        self.cookie = cookie or None
        self._lock = threading.Lock()
        self._openers = {}

    def _opener(self, via_proxy):
        # via_proxy 现在只是「这次请求要不要走代理」的开关，
        # 不再跟「哪个源」绑定。两种状态各缓存一个 opener。
        key = bool(via_proxy)
        with self._lock:
            o = self._openers.get(key)
            if o is not None:
                return o
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            handlers = []
            if key and self.use_env_proxy:
                handlers.append(urllib.request.ProxyHandler())      # 读环境变量
            else:
                handlers.append(urllib.request.ProxyHandler({}))    # 强制直连
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
            o = urllib.request.build_opener(*handlers)
            self._openers[key] = o
            return o

    def open(self, url, method='GET', headers=None, via_proxy=False):
        h = {
            'User-Agent': random.choice(UAS),
            'Referer': REFERER,
            'Accept-Language': 'ja-JP,ja;q=0.9,zh-CN;q=0.8',
            'Accept': '*/*',
        }
        if headers:
            h.update(headers)
        # 只有显式给了 cookie 才带；反代站不带（避免把登录态发给第三方）
        if self.cookie and 'pixiv.net' in url and 'pximg' not in url:
            h['Cookie'] = self.cookie
        req = urllib.request.Request(url, headers=h, method=method)
        return self._opener(via_proxy).open(req, timeout=self.timeout)

    def read(self, url, limit=None, method='GET', headers=None, via_proxy=False):
        with self.open(url, method=method, headers=headers, via_proxy=via_proxy) as r:
            data = r.read(limit) if limit else r.read()
            return r.status, dict(r.headers), data

    def json(self, url, retries=4, via_proxy=False):
        """pixiv ajax 接口：带 429 退避"""
        last = None
        for attempt in range(retries):
            try:
                st, hd, raw = self.read(
                    url, via_proxy=via_proxy,
                    headers={'Accept': 'application/json'})
                j = json.loads(raw)
                if j.get('error') is not False:
                    raise RuntimeError(f"ajax error: {j.get('message') or j}")
                return j
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 429:
                    wait = 15 * (attempt + 1)
                    log(f'  ! 429 限流，等待 {wait}s（{url[:70]}）')
                    time.sleep(wait)
                    continue
                if e.code in (500, 502, 503) and attempt < retries - 1:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise
            except Exception as e:
                last = e
                if attempt < retries - 1:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise
        raise last


# ---------------------------------------------------------------- 源池

class SourcePool:
    """
    反代优先、原站兜底的源池。

    动态降级：某个源连续失败就扣分、往后排；成功了加分。
    这样抓到一半反代挂了，会自动切到原站，不用重跑。

    速度也参与排序（实测踩过的坑）：
      i.pixiv.re 取一张 950KB 原图 0.6s，i.pixiv.nl 同尺寸要 35s。
      如果只按「成功次数」打分，两者会同分，导致请求轮流落到慢站上，
      整体速度被拖到原来的 1/20。所以把每次成功下载的「字节/秒」记进均速，
      排序时先看分数，同级再比均速 —— 慢站自动沉底，且不破坏「反代优先」。
    """

    def __init__(self, net):
        self.net = net
        self._lock = threading.Lock()
        self.score = {n: 0 for n, _ in IMG_SOURCES}
        self.ok = {n: 0 for n, _ in IMG_SOURCES}
        self.fail = {n: 0 for n, _ in IMG_SOURCES}
        self.rate = {n: 0.0 for n, _ in IMG_SOURCES}      # 指数滑动平均 B/s
        self.slow = {n: 0 for n, _ in IMG_SOURCES}        # 慢速熔断次数
        # 按路径类型记的能力表：某些反代只代理图片、不代理 ugoira 的 zip。
        # 值: None=未知, True=可用, False=确认不支持（该类型下跳过它）
        self.kind_ok = {}                                 # (name, kind) -> bool
        self.base = dict(IMG_SOURCES)
        # 低于这个速度视为「慢站」：实测 i.pixiv.nl 整图只有 19KB/s，
        # 而 pixiv.re 有 1700KB/s。20KB/s 以下基本等于不可用。
        self.SLOW_BPS = 30 * 1024

    def ordered(self, kind='img'):
        """
        排序规则（踩过两次坑，顺序不能乱）：

          1. 被「慢速熔断」过的源一律沉底（slow 多的更靠后）
          2. 其余按实测速度排（快的在前）
          3. 速度相同时保留原始顺序

        **不能把 score（成功次数）放在第一位** —— 这是第二轮踩的坑：
        实测跑完 1171 张后，darkness 只有 33KB/s 却执行了 146 次下载，
        全程被拖到 4250 秒（前期 1.52 张/秒，后期 0.22 张/秒）。
        原因是 darkness 因为「成功次数多」score 涨到 +20，
        而 4 个高速源每有一个失败就 -2、很快掉到 -20，
        排序时 `-score` 让 darkness 排到了最前面 —— 于是「用得越多越靠前」
        形成正反馈，最慢的源反而霸占了绝大多数请求。

        正确做法：速度是硬指标，score 只在速度未知时才用来兜底。
        """
        with self._lock:
            def key(kv):
                n = kv[0]
                r = self.rate[n]
                # 速度未知时用 score 做兜底排序：成功多的靠前
                known = 0 if r > 0 else 1
                speed = -r if r > 0 else 0
                return (self.slow[n], known, speed, -self.score[n],
                        [x for x, _ in IMG_SOURCES].index(n))
            order = sorted(IMG_SOURCES, key=key)
        # 该类型下已确认不支持的源直接剔除，避免每次白跑一次失败
        return [(n, b) for n, b in order if self.kind_ok.get((n, kind)) is not False]

    def mark_kind(self, name, kind, supported):
        """记录某源对某类路径（img / zip）是否支持"""
        with self._lock:
            self.kind_ok[(name, kind)] = bool(supported)

    def mark(self, name, good, nbytes=0, secs=0.0):
        with self._lock:
            if good:
                self.ok[name] += 1
                self.score[name] = min(self.score[name] + 1, 20)
                if nbytes and secs > 0:
                    r = nbytes / secs
                    # EMA，alpha=0.3：对突发波动不敏感，又跟得上变化
                    prev = self.rate[name]
                    self.rate[name] = r if prev <= 0 else (prev * 0.7 + r * 0.3)
                    # 慢速熔断：一次整图跑出 <30KB/s 就记一次，
                    # 免得后面每次重试都在它身上干等 80 秒。
                    if self.rate[name] < self.SLOW_BPS:
                        self.slow[name] += 1
            else:
                self.fail[name] += 1
                self.score[name] = max(self.score[name] - 2, -20)

    def stats(self):
        with self._lock:
            return [{'source': n, 'ok': self.ok[n], 'fail': self.fail[n],
                     'score': self.score[n], 'kbps': self.rate[n] / 1024,
                     'slow': self.slow[n]}
                    for n, _ in IMG_SOURCES]

    def probe(self):
        """
        启动前探一次：验证每个源能不能取图，并**顺手测速**。

        测速是必须的，不是锦上添花：
        实测 i.pixiv.nl 取一张 1.6MB 原图要 85 秒（19KB/s），i.pixiv.re 只要 1 秒。
        两者都能成功，只按「成功/失败」打分会同分，请求轮流落到慢站上就拖垮整体。

        为什么必须下**整张**图而不是读前 128KB：
        实测 128KB 测速给出的顺序是错的 —— pixiv.nl 在 128KB 内跑到 230KB/s
        （首字节快、缓冲足），但整图只有 19KB/s。慢源的瓶颈在持续吞吐，
        不在首字节，截断取样测不出来。所以这里直接下完整张 master1200（约 1MB），
        四个源合计约 4MB，换来的排序依据是准的。
        """
        # 固定用一张长期存在的公开作品（master1200 约 1MB）
        path = '/img-master/img/2026/03/28/13/00/03/142837608_p0_master1200.jpg'
        result = []
        for name, base in IMG_SOURCES:
            via_proxy = USE_PROXY
            got = 0
            head = b''
            secs = 0.0
            err = None
            # 实测：本机到 pixiv 的链路会间歇性整体超时（TCP 能连、数据不来），
            # 一根源一次探测失败不代表它不可用。每源最多试 3 次。
            for attempt in range(3):
                t0 = time.time()
                got = 0
                head = b''
                try:
                    with self.net.open(base + path, via_proxy=via_proxy) as r:
                        while True:
                            chunk = r.read(65536)
                            if not chunk:
                                break
                            if not head:
                                head = chunk[:16]
                            got += len(chunk)
                    secs = time.time() - t0
                    err = None
                    break
                except urllib.error.HTTPError as e:
                    err = f'http {e.code}'
                    secs = time.time() - t0
                    if e.code in (404, 410):
                        break            # 路径问题，重试无意义
                    time.sleep(2 * (attempt + 1))
                except Exception as e:
                    err = f'{type(e).__name__} {time.time() - t0:.0f}s'
                    secs = time.time() - t0
                    time.sleep(2 * (attempt + 1))

            if err is None and got and (
                    head[:2] == b'\xff\xd8' or head[:8] == b'\x89PNG\r\n\x1a\n'):
                self.mark(name, True, got, secs)
                result.append((name, True,
                               f'{got // 1024}KB {secs:.1f}s '
                               f'{got / 1024 / max(secs, 1e-3):.0f}KB/s'))
            else:
                self.mark(name, False)
                result.append((name, False, err or 'not an image'))
        return result


# ---------------------------------------------------------------- 排除清单

def exclude_path(root, uid):
    """排除清单路径：<输出根目录>/excludes/<uid>.json"""
    return os.path.join(os.path.abspath(root), 'excludes', f'{uid}.json')


def load_exclude(root, uid):
    """
    读作者的排除清单，返回 (要跳过的作品ID集合, 记录列表)。

    清单是**独立文件**，不写进 .pixiv_dl_state.json —— 续传状态保持原版不动，
    这样「不想要」的语义和「下过没下过」的语义互不污染。
    """
    p = exclude_path(root, uid)
    if not os.path.exists(p):
        return set(), []
    try:
        with open(p, encoding='utf-8') as f:
            doc = json.load(f)
    except Exception:
        return set(), []
    recs = doc.get('works') or []
    ids = {str(r.get('id')) for r in recs if r.get('id')}
    return ids, recs


def save_exclude(root, uid, recs, author=None):
    """写排除清单（按 id 排序，便于人看和 diff）"""
    p = exclude_path(root, uid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    recs = sorted({str(r['id']): r for r in recs}.values(),
                  key=lambda r: str(r.get('id')))
    doc = {
        '_comment': [
            '作者级排除清单：这里列出的作品，下载时跳过、不写入续传状态。',
            '续传状态（.pixiv_dl_state.json）保持原版，不因排除而修改。',
            '用法：pixiv_author_dl.py <uid>            → 自动读本文件',
            '      pixiv_author_dl.py <uid> --no-exclude → 忽略本文件',
            '      pixiv_author_dl.py <uid> --add-exclude <作品ID> → 追加',
            '      pixiv_author_dl.py <uid> --list-exclude        → 查看',
        ],
        'uid': str(uid),
        'author': author,
        'updated': int(time.time()),
        'count': len(recs),
        'works': recs,
    }
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write('\n')
    os.replace(tmp, p)
    return p


def fetch_work_meta(net, iid, token=None):
    """
    取单个作品的元数据，给 --add-exclude 用（要把标题/标签一起记进清单）。
    先走 App API，再退回网页 ajax，都失败就只记 ID。
    """
    if token:
        try:
            app = AppApi(net, token)
            d = app.illust_detail(iid)
            if d:
                return {
                    'id': str(iid),
                    'title': d.get('title'),
                    'pages': d.get('page_count'),
                    'type': 2 if d.get('type') == 'ugoira' else 0,
                    'xrestrict': 1 if d.get('x_restrict') else 0,
                    'author': ((d.get('user') or {}).get('name')),
                    'author_id': str((d.get('user') or {}).get('id') or ''),
                    'tags': [t.get('name') for t in (d.get('tags') or [])
                             if t.get('name')],
                }
        except Exception:
            pass
    try:
        url = f'{WEB}/ajax/illust/{iid}'
        raw = net.read(url, headers={'Referer': REFERER},
                       limit=1 << 20, via_proxy=True)
        j = json.loads(raw)
        if j.get('error') is False:
            b = j['body']
            return {
                'id': str(iid),
                'title': b.get('illustTitle') or b.get('title'),
                'pages': b.get('pageCount'),
                'type': 2 if b.get('illustType') == 2 else 0,
                'xrestrict': b.get('xRestrict') or 0,
                'author': b.get('userName'),
                'author_id': str(b.get('userId') or ''),
                'tags': [t.get('tag') for t in
                         ((b.get('tags') or {}).get('tags') or [])
                         if t.get('tag')],
            }
    except Exception:
        pass
    return {'id': str(iid), 'title': None, 'pages': None, 'type': None,
            'xrestrict': None, 'author': None, 'author_id': None, 'tags': []}


# ---------------------------------------------------------------- 元数据

def parse_uid(s):
    """接受 纯uid / 用户主页URL / ?id= 形式"""
    s = str(s).strip()
    if s.isdigit():
        return s
    m = re.search(r'/users/(\d+)', s) or re.search(r'[?&]id=(\d+)', s)
    if m:
        return m.group(1)
    m = re.search(r'(\d{4,})', s)
    if m:
        return m.group(1)
    raise SystemExit(f'看不懂这个 uid: {s}')


class AppApi:
    """
    pixiv App API 通道（OAuth）。**R-18 作者必须走这里。**

    为什么必须有这条路（实测结论，推翻了我之前的判断）：
      网页端 /ajax/user/{uid}/profile/all 在未登录时，对「全部作品都是 R-18」的
      作者直接返回 **空**，而不是把 R-18 标成 xRestrict=0。
      实测某个全 R-18 作者：网页接口 illusts=0，App API 带 token 返回 115 个作品，
      且 115 个全是 x_restrict=1。所以「网页端 0 作品」不等于「作者没投稿」。

    额外好处：App API 的 meta_pages[].image_urls.original 直接给每页原图 URL，
    不用像网页端那样猜「日期路径 + hash + 扩展名」，省掉全部 404 试探。

    token 用法：给的是 refresh_token，先换 access_token（43 字符，短有效期），
    脚本运行期间复用，过期自动重换。
    """

    # pixiv 官方 App 的 OAuth 客户端标识。
    # 这两个值从 pixiv 客户端里提取，公开在众多开源项目中，不是任何个人账号的凭据，
    # 所以留在源码里作为默认值。想换自己的可以设环境变量
    # PIXIV_CLIENT_ID / PIXIV_CLIENT_SECRET。
    CLIENT_ID = os.environ.get('PIXIV_CLIENT_ID') or 'MOBrBDS8blbauoSck0ZfDbtuzpyT'
    CLIENT_SECRET = (os.environ.get('PIXIV_CLIENT_SECRET')
                     or 'lsACyCD94FhDUtGTXi3QzcFE2uU1hqtDaKeqrdwj')
    UA = 'PixivIOSApp/7.13.1 (iOS 14.6; iPhone13,2)'
    HOST = 'https://app-api.pixiv.net'
    OAUTH = 'https://oauth.secure.pixiv.net/auth/token'

    def __init__(self, net, refresh_token):
        self.net = net
        self.refresh_token = refresh_token
        self._at = None
        self._at_lock = threading.Lock()
        self._last = 0.0
        self._throttle_lock = threading.Lock()
        self.min_interval = 0.5

    def _throttle(self):
        if self.min_interval <= 0:
            return
        with self._throttle_lock:
            wait = self.min_interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()

    def _headers(self):
        return {
            'User-Agent': self.UA,
            'App-OS': 'ios',
            'App-OS-Version': '14.6',
            'App-Version': '7.13.1',
            'Accept-Language': 'ja',
        }

    def access_token(self, force=False):
        with self._at_lock:
            if self._at and not force:
                return self._at
            body = urllib.parse.urlencode({
                'client_id': self.CLIENT_ID,
                'client_secret': self.CLIENT_SECRET,
                'grant_type': 'refresh_token',
                'refresh_token': self.refresh_token,
            }).encode()
            h = self._headers()
            h['Content-Type'] = 'application/x-www-form-urlencoded'
            req = urllib.request.Request(self.OAUTH, data=body, headers=h)
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler(),
                urllib.request.HTTPSHandler(context=ctx))
            try:
                with opener.open(req, timeout=25) as r:
                    j = json.loads(r.read())
            except urllib.error.HTTPError as e:
                raw = ''
                try:
                    raw = e.read()[:300].decode('utf-8', 'ignore')
                except Exception:
                    pass
                raise SystemExit(
                    f'token 换取 access_token 失败: HTTP {e.code} {raw}\n'
                    f'  refresh_token 可能已失效，请重新从客户端取一个。')
            resp = j.get('response') or {}
            at = resp.get('access_token')
            if not at:
                raise SystemExit(f'token 响应异常: {json.dumps(j, ensure_ascii=False)[:300]}')
            # 换了新 access_token 时，refresh_token 可能也滚动更新
            if resp.get('refresh_token'):
                self.refresh_token = resp['refresh_token']
            self._at = at
            self._me = resp.get('user') or {}
            return at

    def get(self, url, retries=4):
        """url 可以是不带 host 的路径"""
        if not url.startswith('http'):
            url = self.HOST + url
        last = None
        for attempt in range(retries):
            at = self.access_token()
            h = self._headers()
            h['Authorization'] = f'Bearer {at}'
            self._throttle()
            req = urllib.request.Request(url, headers=h)
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler(),
                urllib.request.HTTPSHandler(context=ctx))
            try:
                with opener.open(req, timeout=30) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                last = e
                if e.code in (401, 403):
                    # access_token 过期 → 强制重换一次
                    self.access_token(force=True)
                    continue
                if e.code == 429:
                    time.sleep(10 * (attempt + 1))
                    continue
                if e.code in (500, 502, 503) and attempt < retries - 1:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise
            except Exception as e:
                last = e
                if attempt < retries - 1:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise
        raise last

    def me(self):
        self.access_token()
        return getattr(self, '_me', {})

    def user_detail(self, uid):
        return self.get(f'/v1/user/detail?user_id={uid}').get('user') or {}

    def all_illusts(self, uid, kind='illust'):
        """翻完 next_url，返回全部作品"""
        out = []
        url = f'/v1/user/illusts?user_id={uid}&type={kind}'
        seen = 0
        while url:
            j = self.get(url)
            batch = j.get('illusts') or []
            out += batch
            seen += len(batch)
            url = j.get('next_url')
            if not batch or seen > 20000:
                break
        return out

    def ugoira_meta(self, iid):
        return self.get(f'/v1/ugoira/metadata?illust_id={iid}').get('ugoira_metadata') or {}


class Pixiv:
    """pixiv ajax 元数据（走 www.pixiv.net，不涉及反代）"""

    def __init__(self, net):
        self.net = net
        self._throttle_lock = threading.Lock()
        self._last = 0.0
        self.min_interval = 0.4

    def _throttle(self):
        if self.min_interval <= 0:
            return
        with self._throttle_lock:
            now = time.time()
            wait = self.min_interval - (now - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()

    def user_name(self, uid):
        try:
            self._throttle()
            j = self.net.json(f'{WEB}/ajax/user/{uid}?full=1')
            return j['body'].get('name') or str(uid)
        except Exception:
            return str(uid)

    def profile_all(self, uid):
        """返回 (illust_ids, manga_ids)，均为「新→旧」"""
        self._throttle()
        j = self.net.json(f'{WEB}/ajax/user/{uid}/profile/all')
        b = j['body'] or {}
        il = list((b.get('illusts') or {}).keys())
        mg = list((b.get('manga') or {}).keys())
        return il, mg

    def works_batch(self, uid, ids):
        """批量取作品元数据，单批 ≤100（实测 150 → 400）"""
        if not ids:
            return {}
        q = '&'.join(f'ids[]={i}' for i in ids)
        url = (f'{WEB}/ajax/user/{uid}/profile/illusts?{q}'
               f'&work_category=illustManga&is_first_page=1')
        self._throttle()
        j = self.net.json(url)
        return (j['body'] or {}).get('works') or {}

    def illust_detail(self, iid):
        self._throttle()
        j = self.net.json(f'{WEB}/ajax/illust/{iid}')
        return j['body']

    def ugoira_meta(self, iid):
        self._throttle()
        j = self.net.json(f'{WEB}/ajax/illust/{iid}/ugoira_meta?lang=ja')
        return j['body']


def collect_works_api(app, uid, want_types):
    """
    走 App API 收集作品。R-18 作者唯一可靠的路。

    返回结构与 collect_works 一致，另外多带一个 orig_pages：
      用 App API 直接给出的每页原图 URL，下载时免掉「猜路径」的 404 试探。
    """
    detail = app.user_detail(uid)
    author = detail.get('name') or ''
    out = []
    for kind in ('illust', 'manga'):
        items = app.all_illusts(uid, kind)
        log(f'  App API {kind}: {len(items)} 个')
        for it in items:
            urls = []
            for p in (it.get('meta_pages') or []):
                u = (p.get('image_urls') or {}).get('original')
                if u:
                    urls.append(u)
            if not urls:
                u = (it.get('meta_single_page') or {}).get('original_image_url')
                if not u:
                    u = (it.get('image_urls') or {}).get('large')
                if u:
                    urls = [u]
            tmap = {'illust': 0, 'manga': 1, 'ugoira': 2}
            out.append({
                'id': str(it['id']),
                'type': tmap.get(it.get('type'), 0),
                'pages': int(it.get('page_count') or len(urls) or 1),
                'date': None,
                'hash': None,
                'title': it.get('title') or '',
                'tags': [t.get('name') for t in (it.get('tags') or [])],
                'xrestrict': int(it.get('x_restrict') or 0),
                'author': author,
                'url_thumb': (it.get('image_urls') or {}).get('square_medium') or '',
                'orig_urls': urls,
            })

    if want_types:
        before = len(out)
        out = [w for w in out if w['type'] in want_types]
        if before != len(out):
            log(f'  类型过滤 {before} → {len(out)}')

    out.sort(key=lambda w: int(w['id']), reverse=True)
    return out, author


def collect_works(pixiv, uid, want_types, deep=False, batch=60):
    """
    汇总作者全部作品元数据。

    返回 list[dict]：
      {id, type, pages, date, hash, title, tags, xrestrict, author}
      date = 'YYYY/MM/DD/HH/MM/SS'（从封面 url 抠，抠不到就调详情）
    """
    il, mg = pixiv.profile_all(uid)
    all_ids = il + mg
    log(f'  作者作品总数 {len(all_ids)}（illust {len(il)} / manga {len(mg)}）')

    works = {}
    for c in range(0, len(all_ids), batch):
        chunk = all_ids[c:c + batch]
        got = pixiv.works_batch(uid, chunk)
        works.update(got)
        log(f'  元数据 {min(c + batch, len(all_ids))}/{len(all_ids)}'
            f'（本批返回 {len(got)}）')

    out = []
    missing = []
    for iid in all_ids:
        w = works.get(iid)
        if not w:
            missing.append(iid)
            continue
        date, h = None, None
        m = RE_WORK_URL.search(w.get('url') or '')
        if m:
            date, h = m.group(1), m.group(3)
        out.append({
            'id': iid,
            'type': w.get('illustType'),
            'pages': int(w.get('pageCount') or 1),
            'date': date,
            'hash': h,
            'title': w.get('title') or '',
            'tags': w.get('tags') or [],
            'xrestrict': w.get('xRestrict') or 0,
            'author': w.get('userName') or '',
            'url_thumb': w.get('url') or '',
        })

    # 反代/私密导致这批没返回的，逐个走详情兜底（--deep 时）
    if missing and deep:
        log(f'  {len(missing)} 个作品缺元数据，逐条调详情兜底')
        for n, iid in enumerate(missing, 1):
            try:
                d = pixiv.illust_detail(iid)
                orig = (d.get('urls') or {}).get('original') or ''
                m = re.search(r'/img-original/img/(\d{4}/\d{2}/\d{2}/\d{2}/\d{2}/\d{2})/'
                              r'(\d+)(?:-([0-9a-f]{8,}))?_p\d+\.[A-Za-z0-9]+$', orig)
                out.append({
                    'id': iid,
                    'type': d.get('illustType'),
                    'pages': int(d.get('pageCount') or 1),
                    'date': m.group(1) if m else None,
                    'hash': m.group(3) if m else None,
                    'title': d.get('illustTitle') or '',
                    'tags': [t['tag'] for t in (d.get('tags', {}).get('tags') or [])],
                    'xrestrict': d.get('xRestrict') or 0,
                    'author': d.get('userName') or '',
                    'url_thumb': orig,
                })
            except Exception as e:
                log(f'    skip {iid}: {type(e).__name__} {getattr(e, "code", "")}')
            if n % 20 == 0:
                log(f'    兜底 {n}/{len(missing)}')
    elif missing:
        log(f'  {len(missing)} 个作品缺元数据（加 --deep 可逐个兜底）')

    if want_types:
        before = len(out)
        out = [w for w in out if w['type'] in want_types]
        if before != len(out):
            log(f'  类型过滤 {before} → {len(out)}')

    out.sort(key=lambda w: int(w['id']), reverse=True)
    return out


# ---------------------------------------------------------------- 下载

class Downloader:
    def __init__(self, args):
        self.args = args
        self.net = Net(timeout=args.timeout, cookie=getattr(args, 'cookie', None))
        self.pool = SourcePool(self.net)
        self.pixiv = Pixiv(self.net)
        self.out = os.path.abspath(args.out)
        self.lock = threading.Lock()
        self.stat = {'file_ok': 0, 'file_skip': 0, 'file_fail': 0,
                     'bytes': 0, 'work_ok': 0, 'work_fail': 0}
        self.failed = []
        self.manifest = None
        self._mlock = threading.Lock()
        self._slock = threading.Lock()
        self._elock = threading.Lock()
        self._ext_order = list(IMG_EXT)
        self._state = {'works': {}}
        self._state_dirty = False
        self._throttle_lock = threading.Lock()
        self._last = 0.0

    # --- 限速
    def _throttle(self):
        if self.args.delay <= 0:
            return
        with self._throttle_lock:
            wait = self.args.delay - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()

    # --- 单文件下载：反代优先，官方兜底
    def fetch_to(self, rel_paths, out_path):
        """
        rel_paths: 候选相对路径列表，按优先级排列（带 hash / 不带 hash / 换扩展名）
        返回 (ok, msg, real_path)。

        扩展名处理（实测必须）：pixiv 原图**不一定是 jpg**。
        PNG 作品请求 .jpg 会 404，请求 .png 才通；反过来也一样。
        所以拿到字节后按魔数确定真实扩展名，再把落盘文件改成正确后缀，
        否则 media.db 扫描、缩略图生成都会错。
        """
        os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
        reasons = []
        for rel in rel_paths:
            if not rel:
                continue
            # rel 可以是相对路径（拼到各源 host 上），也可以是完整 URL
            # （App API 直接给的原图地址）。完整 URL 只取 path 部分套到各源上，
            # 这样「反代优先」的规则对 App API 的结果同样生效。
            if rel.startswith('http'):
                parsed = urllib.parse.urlsplit(rel)
                path = parsed.path + (('?' + parsed.query) if parsed.query else '')
            else:
                path = rel
            # 按路径类型区分源能力：img / zip
            kind = 'zip' if path.endswith('.zip') else 'img'
            for name, base in self.pool.ordered(kind):
                url = base + path
                via_proxy = USE_PROXY
                self._throttle()
                _t0 = time.time()
                try:
                    # 流式落盘：原图动辄 2-8MB，整块 read() 在高并发下容易被
                    # 反代掐断连接（实测 4 并发时 p21 直接 URLError，改 2 并发就好）。
                    # 边收边写可以把「已收到的部分」保留，也降低内存峰值。
                    tmp = out_path + '.part'
                    got = 0
                    head = b''
                    ctype = ''
                    with self.net.open(url, via_proxy=via_proxy) as r:
                        ctype = r.headers.get('Content-Type', '')
                        with open(tmp, 'wb') as f:
                            while True:
                                chunk = r.read(65536)
                                if not chunk:
                                    break
                                if not head:
                                    head = chunk[:16]
                                f.write(chunk)
                                got += len(chunk)
                    if got == 0:
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                        raise ValueError('empty body')

                    # 按魔数定真实类型
                    real_ext = sniff_ext(head)
                    if path.endswith(('.jpg', '.jpeg', '.png', '.gif')):
                        if real_ext is None:
                            reasons.append(f'{name}:not-image')
                            self.pool.mark(name, False)
                            continue
                    elif path.endswith('.zip'):
                        if head[:2] != b'PK':
                            reasons.append(f'{name}:not-zip')
                            self.pool.mark(name, False)
                            continue
                        real_ext = 'zip'
                    else:
                        real_ext = path.rsplit('.', 1)[-1]

                    # 落盘路径按真实扩展名修正
                    final_path = out_path
                    want_ext = out_path.rsplit('.', 1)[-1].lower()
                    if real_ext and real_ext != want_ext:
                        final_path = out_path.rsplit('.', 1)[0] + '.' + real_ext

                    os.replace(tmp, final_path)
                    self.note_ext(real_ext)
                    # 旧的错误后缀文件清掉，避免同一张图两份
                    if final_path != out_path and os.path.exists(out_path):
                        try:
                            os.remove(out_path)
                        except OSError:
                            pass
                    self.pool.mark(name, True, got, time.time() - _t0)
                    with self.lock:
                        self.stat['bytes'] += got
                    return True, f'{name} {got}B {ctype}', final_path
                except urllib.error.HTTPError as e:
                    if e.code in (404, 410):
                        # 路径不存在 = 这个候选路径不该用，不是源坏了，不扣分。
                        # 但 zip 只有一种路径结构，404 说明该源根本不代理 ugoira，
                        # 记下来以后这类请求直接跳过它。
                        if kind == 'zip' and all(r2.endswith('.zip') for r2 in rel_paths if r2):
                            self.pool.mark_kind(name, kind, False)
                        reasons.append(f'{name}:404')
                        break
                    self.pool.mark(name, False)
                    if e.code in (403, 401):
                        reasons.append(f'{name}:{e.code}')
                        continue
                    reasons.append(f'{name}:http{e.code}')
                    continue
                except Exception as e:
                    self.pool.mark(name, False)
                    reasons.append(f'{name}:{type(e).__name__}')
                    continue
        return False, ','.join(reasons[-6:]) or 'no-source', out_path

    # --- 拼原图候选路径
    def img_relpaths(self, w, page):
        """
        普通/漫画作品的候选原图路径，按命中概率排序。

        扩展名顺序会自适应：实测同一画师的作品后缀基本一致，
        第一次撞出 png 后，后续页把 png 排前面，省掉一次 404 往返。
        """
        date = w.get('date')
        if not date:
            return []
        iid, h = w['id'], w.get('hash')
        with self._elock:
            exts = list(self._ext_order)
        rels = []
        for ext in exts:
            if h:
                rels.append(f'/img-original/img/{date}/{iid}-{h}_p{page}.{ext}')
            rels.append(f'/img-original/img/{date}/{iid}_p{page}.{ext}')
        return rels

    def note_ext(self, ext):
        """记住某个后缀命中，下次优先试它"""
        if ext not in IMG_EXT:
            return
        with self._elock:
            if self._ext_order and self._ext_order[0] == ext:
                return
            self._ext_order = [ext] + [e for e in IMG_EXT if e != ext]

    @staticmethod
    def ugoira_relpath(w):
        """动图静帧：实测原图名固定为 {id}_ugoira0.jpg"""
        date = w.get('date')
        if not date:
            return None
        return f'/img-original/img/{date}/{w["id"]}_ugoira0.jpg'

    def ensure_date(self, w):
        """
        批量元数据有时拿不到日期（例如作者作品跨度过大、该批被截断）。
        这里用详情接口补一次，只补一次。
        """
        if w.get('date') and (w.get('hash') or w['type'] == 2):
            return w
        try:
            d = self.pixiv.illust_detail(w['id'])
            m = RE_WORK_URL.search((d.get('urls') or {}).get('original') or '')
            if m:
                w['date'] = m.group(1)
                w['hash'] = m.group(3)
            if not w.get('author'):
                w['author'] = d.get('userName') or ''
            if not w.get('tags'):
                w['tags'] = [t['tag'] for t in
                             ((d.get('tags') or {}).get('tags') or [])]
            w['pages'] = int(d.get('pageCount') or w.get('pages') or 1)
        except Exception as e:
            w['_detail_err'] = f'{type(e).__name__}'
        return w

    # --- 一张作品
    def do_work(self, w, author_safe, resume, aliases=()):
        iid = w['id']

        # 上一轮已经完整下过的作品直接跳过
        if iid in resume and resume[iid].get('complete') and not self.args.overwrite:
            with self.lock:
                self.stat['file_skip'] += len(resume[iid].get('files') or []) or 1
            return {'id': iid, 'resumed': True, 'errors': [], 'files': []}

        rec = {'id': iid, 'type': w['type'], 'title': w['title'],
               'tags': w['tags'], 'author': w['author'],
               'pages': w['pages'], 'xrestrict': w['xrestrict'],
               'date': w['date'], 'files': [], 'errors': []}

        is_ugoira = (w['type'] == 2)

        if not w.get('date'):
            self.ensure_date(w)
            rec['date'] = w.get('date')

        # 静帧 / 普通页
        page_count = 1 if is_ugoira else max(1, w['pages'])
        for p in range(page_count):
            base_name = page_name(author_safe, iid, p, self.args.pad)
            # 续传识别要连历史作者名一起认（改名后文件名保持旧名）
            candidates = [base_name] + [
                page_name(a, iid, p, self.args.pad) for a in aliases]
            hit = find_existing(self.out, candidates)
            if not self.args.overwrite and hit:
                with self.lock:
                    self.stat['file_skip'] += 1
                rec['files'].append({'page': p, 'name': os.path.basename(hit),
                                     'skipped': True})
                continue

            if is_ugoira:
                rel = self.ugoira_relpath(w)
                rels = [rel] if rel else []
            elif w.get('orig_urls'):
                # App API 给的就是精确原图地址，无需再猜日期/hash/扩展名
                rels = [w['orig_urls'][p]] if p < len(w['orig_urls']) else []
            else:
                rels = self.img_relpaths(w, p)

            ok, msg, real_path = self.fetch_to(
                rels, os.path.join(self.out, base_name + '.jpg'))
            # 偶发断连重试：高并发下反代偶尔 reset 连接，
            # 实测同一页隔一会再取就成功，不重试会把这种现象记成永久失败。
            tries = 0
            while not ok and tries < self.args.retries:
                tries += 1
                time.sleep(1.5 * tries)
                ok, msg, real_path = self.fetch_to(
                    rels, os.path.join(self.out, base_name + '.jpg'))
            with self.lock:
                self.stat['file_ok' if ok else 'file_fail'] += 1
            if ok:
                rec['files'].append({'page': p,
                                     'name': os.path.basename(real_path),
                                     'msg': msg})
            else:
                rec['errors'].append({'page': p, 'msg': msg})
                if not self.args.quiet:
                    log(f'  ✗ {iid}_p{p}  {msg}（重试 {tries} 次）')

        # 动图 zip
        if is_ugoira and self.args.ugoira != 'skip' and w.get('date'):
            base_name = f'{author_safe}_{iid}_ugoira'
            candidates = [base_name] + [f'{a}_{iid}_ugoira' for a in aliases]
            hit = find_existing(self.out, candidates, exts=('zip',))
            if not self.args.overwrite and hit:
                with self.lock:
                    self.stat['file_skip'] += 1
                rec['files'].append({'name': os.path.basename(hit), 'skipped': True})
            else:
                try:
                    meta = self.pixiv.ugoira_meta(iid)
                    date = w['date']
                    rels = [f'/img-zip-ugoira/img/{date}/{iid}_ugoira600x600.zip']
                    ok, msg, real_path = self.fetch_to(
                        rels, os.path.join(self.out, base_name + '.zip'))
                    with self.lock:
                        self.stat['file_ok' if ok else 'file_fail'] += 1
                    if ok:
                        rec['files'].append({'name': os.path.basename(real_path),
                                             'msg': msg})
                        # 帧表另存，便于后续合 gif
                        with open(real_path + '.frames.json', 'w',
                                  encoding='utf-8') as f:
                            json.dump({'id': iid, 'mime_type': meta.get('mime_type'),
                                       'frames': meta.get('frames')},
                                      f, ensure_ascii=False)
                    else:
                        rec['errors'].append({'name': base_name + '.zip', 'msg': msg})
                except Exception as e:
                    rec['errors'].append({'name': 'ugoira_meta',
                                          'msg': f'{type(e).__name__}'})

        # 记录本轮结果，供下次断点续传判断
        rec['complete'] = not rec['errors']
        with self._slock:
            self._state['works'][iid] = {
                'complete': rec['complete'],
                'files': [f.get('name') for f in rec['files'] if f.get('name')],
            }
            self._state_dirty = True

        with self.lock:
            self.stat['work_ok' if not rec['errors'] else 'work_fail'] += 1
        return rec

    # --- 主流程
    def run(self, uid):
        t0 = time.time()
        args = self.args

        log(f'作者 uid={uid}')

        # 有 token 优先走 App API：R-18 作者在网页端会返回 0 作品
        app = None
        author = ''
        if args.token:
            app = AppApi(self.net, args.token)
            me = app.me()
            log(f'登录态: {me.get("name") or "?"}（App API 通道已启用）')
            try:
                detail = app.user_detail(uid)
                author = detail.get('name') or ''
            except Exception as e:
                log(f'  App API user_detail 失败（{type(e).__name__}），回落网页端')
                app = None
                author = ''
        if not author:
            author = self.pixiv.user_name(uid)

        author_safe = safe_name(author)
        log(f'作者名: {author}')

        # 输出目录 = {画师名}_{作者ID}，改名时自动跟随并保留旧名做续传识别
        parent = os.path.abspath(args.out)
        os.makedirs(parent, exist_ok=True)
        self.out, renamed = resolve_author_dir(parent, uid, author_safe)
        if renamed:
            log(f'作者已改名，目录跟随: {renamed[0]} → {renamed[1]}')
        log(f'输出目录: {self.out}')

        # 源连通性
        log(f'代理: {"走 " + os.environ.get("https_proxy", "") if USE_PROXY else "直连"}')
        log(f'候选源 {len(IMG_SOURCES)} 个，测速后排序…')
        for name, ok, msg in self.pool.probe():
            log(f'  {"✓" if ok else "✗"} {name:9s} {msg}')
        _o = self.pool.ordered()
        best = _o[0][0] if _o else '无可用源'
        log(f'  当前首选: {best}')

        want = None
        if args.type != 'all':
            want = {'illust': {0}, 'manga': {1}, 'ugoira': {2}}[args.type]

        log('收集作品列表…')
        if app is not None:
            works, api_author = collect_works_api(app, uid, want)
            if api_author and api_author != author:
                # App API 的名字更可信（网页端可能因 R-18 全部屏蔽而拿不到）
                author = api_author
                author_safe = safe_name(author)
                self.out, renamed2 = resolve_author_dir(parent, uid, author_safe)
                if renamed2:
                    log(f'作者名以 App API 为准，目录跟随: {renamed2[0]} → {renamed2[1]}')
        else:
            works = collect_works(self.pixiv, uid, want, deep=args.deep,
                                  batch=args.batch)
        log(f'  待处理作品 {len(works)}')

        # ---- 排除清单：用户明确不想要的作品，跳过且不写续传状态 ----
        # 续传状态（.pixiv_dl_state.json）保持原版，排除只影响"这次要不要下"。
        skip_ids = set()
        if not args.no_exclude:
            ex_ids, ex_recs = load_exclude(args.out, uid)
            if ex_ids:
                before = len(works)
                works = [w for w in works if str(w['id']) not in ex_ids]
                skipped = before - len(works)
                log(f'  排除清单 {len(ex_ids)} 条'
                    f'（{os.path.basename(exclude_path(args.out, uid))}）'
                    f'，本次跳过 {skipped} 个作品')
                skip_ids = ex_ids
            elif os.path.exists(exclude_path(args.out, uid)):
                log(f'  排除清单存在但为空：{exclude_path(args.out, uid)}')

        if not works and app is None:
            # 网页端为空，且没给 token —— 很可能是纯 R-18 作者
            log('')
            log(f'⚠ 网页端接口显示作者「{author}」(uid={uid}) 没有作品。')
            log('  但这**不代表真的没有**：实测「全部作品均为 R-18」的作者，')
            log('  未登录的网页接口会直接返回空（不是脱敏成 xRestrict=0）。')
            log('  处理：加 --token 走 App API，例如')
            log(f'    python3 scripts/pixiv_author_dl.py {uid} --token <refresh_token>')
            log('  （或设环境变量 PIXIV_TOKEN）')
            return 0

        if not works:
            log('')
            log(f'⚠ 作者「{author}」(uid={uid}) 确实没有可下载的作品（App API 已确认）。')
            return 0

        if args.limit:
            works = works[:args.limit]
            log(f'  --limit 截断到 {len(works)}')

        if args.dry_run:
            pages = 0
            for w in works:
                pages += 1 if w['type'] == 2 else max(1, w['pages'])
            log(f'[dry-run] 作品 {len(works)}  图片 {pages} 张  '
                f'动图 {sum(1 for w in works if w["type"] == 2)}')
            for w in works[:10]:
                log(f'  {w["id"]}  type={w["type"]} pages={w["pages"]} '
                    f'date={w["date"]} {w["title"][:40]}')
            if len(works) > 10:
                log(f'  … 其余 {len(works) - 10} 个')
            # 排除清单里但这次没出现在作品列表中的（可能已下过/已删除）
            if skip_ids:
                absent = skip_ids - {str(w['id']) for w in works}
                log(f'[dry-run] 排除清单 {len(skip_ids)} 条已生效'
                    + (f'；其中 {len(absent)} 条不在本次候选里（已下过或作品已删除）'
                       if absent else ''))
            return 0

        os.makedirs(self.out, exist_ok=True)

        # 断点续传状态
        state_path = os.path.join(self.out, '.pixiv_dl_state.json')
        resume = {}
        aliases = []
        if os.path.exists(state_path) and not args.overwrite:
            try:
                with open(state_path, encoding='utf-8') as f:
                    doc = json.load(f)
                resume = doc.get('works') or {}
                # 历史作者名：改名后文件名保持旧名，续传必须认这些前缀
                aliases = [a for a in (doc.get('aliases') or []) if a]
                self._state = {'works': dict(resume),
                               'uid': doc.get('uid'), 'author': doc.get('author'),
                               'aliases': list(aliases)}
            except Exception:
                resume = {}
        # 目录刚被改名时，旧目录名也是历史前缀
        if renamed and renamed[0].rsplit('_' + uid, 1)[0]:
            old = renamed[0].rsplit('_' + uid, 1)[0]
            if old not in aliases:
                aliases.append(old)
        log(f'  已有进度 {len(resume)} 个作品'
            + (f'，历史作者名 {aliases}' if aliases else ''))

        manifest_path = os.path.join(self.out, 'manifest.jsonl')
        self.manifest = open(manifest_path, 'a', encoding='utf-8')

        def save_state():
            with self._slock:
                self._state['uid'] = uid
                self._state['author'] = author
                # 当前名之前的名字都记为历史，供以后续传识别
                prev = self._state.get('aliases') or []
                if author_safe not in prev:
                    if self._state.get('author') and \
                            safe_name(self._state['author']) != author_safe:
                        if safe_name(self._state['author']) not in prev:
                            prev = prev + [safe_name(self._state['author'])]
                for a in aliases:
                    if a and a not in prev and a != author_safe:
                        prev = prev + [a]
                self._state['aliases'] = prev
                self._state['updated'] = int(time.time())
                snap = json.dumps(self._state, ensure_ascii=False)
                self._state_dirty = False
            tmp = state_path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(snap)
            os.replace(tmp, state_path)

        log(f'开始下载（{args.workers} 并发，间隔 {args.delay}s）…')
        t_start = time.time()
        done = 0
        total = len(works)
        import concurrent.futures as cf
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(self.do_work, w, author_safe, resume,
                              tuple(aliases)): w
                    for w in works}
            for fut in cf.as_completed(futs):
                w = futs[fut]
                try:
                    rec = fut.result()
                except Exception as e:
                    rec = {'id': w['id'], 'errors': [{'msg': repr(e)[:80]}]}
                    with self.lock:
                        self.stat['work_fail'] += 1
                with self._mlock:
                    self.manifest.write(json.dumps(rec, ensure_ascii=False) + '\n')
                    self.manifest.flush()
                if rec.get('errors'):
                    self.failed.append(rec)
                done += 1
                if done % 20 == 0 or done == total:
                    el = max(time.time() - t_start, 1e-6)
                    log(f'  {done}/{total}  图片 ok={self.stat["file_ok"]} '
                        f'skip={self.stat["file_skip"]} fail={self.stat["file_fail"]}  '
                        f'{self.stat["bytes"] / 1048576:.1f}MB  '
                        f'{self.stat["file_ok"] / el:.2f} 张/s')
                    save_state()

        self.manifest.close()
        save_state()

        # 写目录元数据（信息跟着文件走，与项目 GALLERY_MARK 机制一致）
        try:
            sys.path.insert(0, os.path.join(BASE, 'scripts'))
            import metadata
            tags = []
            for w in works:
                for t in (w.get('tags') or [])[:20]:
                    if t not in tags:
                        tags.append(t)
                if len(tags) >= 40:
                    break
            metadata.write(self.out, {
                'name': author_safe,
                'source': 'pixiv',
                'tags': tags[:40],
                'note': f'pixiv uid={uid} 作品 {len(works)} 个',
            }, as_json=True)
            log(f'  已写 GALLERY_MARK（tags {len(tags[:40])} 个）')
        except Exception as e:
            log(f'  GALLERY_MARK 写入跳过: {type(e).__name__} {e}')

        # 失败清单
        if self.failed:
            fp = os.path.join(self.out, 'failed.json')
            with open(fp, 'w', encoding='utf-8') as f:
                json.dump(self.failed, f, ensure_ascii=False, indent=2)
            log(f'  失败明细: {fp}（{len(self.failed)} 个作品）')

        el = time.time() - t0
        log('')
        log(f'完成 {el:.0f}s  作品 ok={self.stat["work_ok"]} '
            f'fail={self.stat["work_fail"]}')
        log(f'  图片 下载={self.stat["file_ok"]} 跳过={self.stat["file_skip"]} '
            f'失败={self.stat["file_fail"]}  '
            f'共 {self.stat["bytes"] / 1048576:.1f}MB')
        log('  源统计:')
        for s in self.pool.stats():
            sp = f'{s["kbps"]:.0f}KB/s' if s['kbps'] > 0 else '-'
            slow = f' slow×{s["slow"]}' if s.get('slow') else ''
            log(f'    {s["source"]:9s} ok={s["ok"]:5d} fail={s["fail"]:5d} '
                f'score={s["score"]:+d} speed={sp}{slow}')
        return 0 if not self.stat['file_fail'] else 2


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(
        description='下载指定 pixiv 作者的全部图片（反代优先，原站兜底）',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='例: python3 scripts/pixiv_author_dl.py 11\n'
               '    python3 scripts/pixiv_author_dl.py '
               'https://www.pixiv.net/users/11 --dry-run\n'
               '    python3 scripts/pixiv_author_dl.py <uid> --exclude-uid <uid>')
    ap.add_argument('uid', help='作者 uid 或主页 URL')
    ap.add_argument('--exclude-uid', action='append', default=None,
                    metavar='UID',
                    help='按数据集里的排除清单跳过指定作者的作品（可重复）；'
                         '默认自动使用 downloads/excludes/<uid>.json 若存在')
    ap.add_argument('--no-exclude', action='store_true',
                    help='忽略排除清单，按原样下载（清单保持不动）')
    ap.add_argument('--add-exclude', action='append', default=None, metavar='ID',
                    help='把这些作品ID追加进该作者的排除清单后退出，不下载')
    ap.add_argument('--list-exclude', action='store_true',
                    help='打印该作者的排除清单后退出')
    ap.add_argument('-o', '--out', default=_default_out(),
                    help='输出根目录；实际落在 <根目录>/<画师名>_<作者ID>/ '
                         '（默认 <项目>/downloads）')
    ap.add_argument('--pad', type=int, default=2,
                    help='页序号补零位数（默认 2 → _p00，作品超 100 页用 3）')
    ap.add_argument('--type', default='all',
                    choices=['all', 'illust', 'manga', 'ugoira'],
                    help='只下某类作品')
    ap.add_argument('--workers', type=int, default=3,
                    help='并发数（默认 3；原图体积大，太高易被反代掐断）')
    ap.add_argument('--delay', type=float, default=0.6,
                    help='每次请求最小间隔秒（默认 0.6）')
    ap.add_argument('--timeout', type=float, default=45, help='单请求超时秒')
    ap.add_argument('--retries', type=int, default=2,
                    help='同一页失败后的重试次数（默认 2）')
    ap.add_argument('--limit', type=int, default=0, help='只下最新的 N 个作品')
    ap.add_argument('--ugoira', default='zip', choices=['skip', 'zip', 'both'],
                    help='动图处理：skip 只存静帧 / zip 存 zip / both 静帧+zip')
    ap.add_argument('--deep', action='store_true',
                    help='批量元数据拿不到时逐个调详情兜底（慢但全）')
    ap.add_argument('--batch', type=int, default=60,
                    help='批量元数据每批数量（上限 100）')
    ap.add_argument('--proxy', default=None,
                    help='HTTP 代理，如 127.0.0.1:7890；不给则读 http(s)_proxy 环境变量，'
                         '都没有就直连。开了代理时所有源（含反代）都走它')
    ap.add_argument('--token', default=None,
                    help='pixiv refresh_token，启用 App API（R-18 作者必须用；'
                         '也可用环境变量 PIXIV_TOKEN）')
    ap.add_argument('--cookie', default=None,
                    help='pixiv 网页登录 cookie（App API 之外的补充；'
                         '也可用环境变量 PIXIV_COOKIE）')
    ap.add_argument('--dry-run', action='store_true', help='只统计，不下载')
    ap.add_argument('--overwrite', action='store_true', help='覆盖已存在文件')
    ap.add_argument('--quiet', action='store_true', help='不打印每个失败')
    args = ap.parse_args(argv)

    if args.workers < 1:
        args.workers = 1
    if args.batch > 100:
        args.batch = 100
    if args.pad not in (1, 2, 3, 4):
        args.pad = 2
    try:
        from config import CFG as _CFG
        _conf_token = _CFG.pixiv_token
        _conf_cookie = _CFG.pixiv_cookie
        _conf_proxy = _CFG.proxy
    except Exception:
        _conf_token = _conf_cookie = _conf_proxy = ''
    if not args.cookie:
        args.cookie = os.environ.get('PIXIV_COOKIE') or _conf_cookie or None
    if not args.token:
        args.token = os.environ.get('PIXIV_TOKEN') or _conf_token or None
    if not args.proxy:
        args.proxy = _conf_proxy or None
    px = configure_proxy(args.proxy)

    uid = parse_uid(args.uid)

    # ---- 排除清单的三个独立动作，任一命中就不进入下载流程 ----
    if args.list_exclude:
        ex_ids, ex_recs = load_exclude(args.out, uid)
        p = exclude_path(args.out, uid)
        if not ex_ids:
            log(f'排除清单为空或不存在：{p}')
            return 0
        log(f'排除清单 {len(ex_ids)} 条 → {p}')
        for r in ex_recs:
            log(f'  {r.get("id")}  {r.get("title") or "?"}'
                f'  ({r.get("pages") or "?"} 页)'
                + (f'  {r.get("reason")}' if r.get('reason') else ''))
        return 0

    if args.add_exclude:
        ex_ids, ex_recs = load_exclude(args.out, uid)
        by_id = {str(r.get('id')): r for r in ex_recs}
        net = Net(timeout=args.timeout, cookie=args.cookie)
        added = 0
        for raw in args.add_exclude:
            iid = str(raw).strip()
            if not iid.isdigit():
                log(f'  跳过非法作品ID：{raw}')
                continue
            if iid in by_id:
                log(f'  {iid} 已在清单里，跳过')
                continue
            log(f'  取元数据 {iid} …')
            rec = fetch_work_meta(net, iid, token=args.token)
            rec['added_at'] = int(time.time())
            by_id[iid] = rec
            added += 1
            log(f'    + {iid}  {rec.get("title") or "?"}'
                f'  ({rec.get("pages") or "?"} 页)')
        if added:
            p = save_exclude(args.out, uid, list(by_id.values()))
            log(f'排除清单已更新：{p}（共 {len(by_id)} 条，本次新增 {added}）')
        else:
            log('没有新增条目，清单未改动')
        return 0

    dl = Downloader(args)
    try:
        return dl.run(uid)
    except KeyboardInterrupt:
        log('\n中断。已下载的文件保留，再次运行会跳过它们。')
        return 130


if __name__ == '__main__':
    sys.exit(main())
