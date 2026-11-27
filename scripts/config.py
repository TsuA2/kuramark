#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
集中配置 —— 所有「跟本机有关」的值都从这里出，源码里不再出现具体路径。

优先级（从低到高）：
  1. 代码内默认值（跨平台通用默认，不假设任何人的目录结构）
  2. gallery.conf（项目根目录，INI 格式，进 .gitignore，参考 gallery.conf.example）
  3. 环境变量（GALLERY_* / MEDIA_*，方便临时覆盖或跑多套实例）

为什么不把路径写死在各个脚本里：
  写死 /storage/emulated/0/... 的代价是别人 clone 下来必须改源码才能跑，
  而且 SD 卡 UUID 这种值每台设备都不同。放这里之后，换机器只改一个文件。

用法：
  from config import CFG
  CFG.scan_roots        # ['/path/a', '/path/b']
  CFG.media_db          # 索引库路径
"""

import configparser
import os
import shutil

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF = os.path.join(BASE, 'gallery.conf')
EXAMPLE = os.path.join(BASE, 'gallery.conf.example')


def _default_scan_roots():
    """
    猜一个合理的默认扫描根 —— 只用于「用户还没配」时不至于空跑。

    Android : /storage/emulated/0 是内部存储
    其它系统: 家目录下的 Pictures

    扫描是按 GALLERY_MARK 标记文件走的，所以根给宽一点不会把整个盘吞进索引。
    """
    cand = []
    if os.path.isdir('/storage/emulated/0'):
        cand.append('/storage/emulated/0')
    home_pics = os.path.join(os.path.expanduser('~'), 'Pictures')
    if os.path.isdir(home_pics):
        cand.append(home_pics)
    return cand or [os.path.expanduser('~')]


class Config:
    def __init__(self):
        self._cp = configparser.ConfigParser()
        self.load()

    def load(self):
        self._cp = configparser.ConfigParser()
        # 缺配置文件不是错误：全部走默认值也能跑起来
        if os.path.exists(CONF):
            try:
                self._cp.read(CONF, encoding='utf-8')
            except Exception as e:
                print(f'[config] 读取 {CONF} 失败，改用默认值: {e}', flush=True)

    # ---------- 取值工具 ----------
    def _get(self, section, key, default=''):
        try:
            v = self._cp.get(section, key)
        except Exception:
            return default
        v = (v or '').strip()
        return v if v else default

    def _get_list(self, section, key, default):
        raw = self._get(section, key, '')
        if not raw:
            return list(default)
        parts = []
        for line in raw.replace(',', '\n').splitlines():
            p = line.strip()
            if p:
                parts.append(os.path.expanduser(p))
        return parts or list(default)

    def _get_int(self, section, key, default):
        try:
            return int(self._get(section, key, '') or default)
        except ValueError:
            return default

    # ---------- 路径 ----------
    @property
    def scan_roots(self):
        """全盘发现标记目录时的扫描根。GALLERY_SCAN_ROOTS（冒号分隔）优先。"""
        env = os.environ.get('GALLERY_SCAN_ROOTS')
        if env:
            return [os.path.expanduser(p) for p in env.split(':') if p.strip()]
        return self._get_list('scan', 'roots', _default_scan_roots())

    @property
    def media_db(self):
        return os.environ.get('MEDIA_DB') or self._get(
            'paths', 'media_db', os.path.join(BASE, 'media.db'))

    @property
    def tags_db(self):
        return os.environ.get('TAGS_DB') or self._get(
            'paths', 'tags_db', os.path.join(BASE, 'tags.db'))

    @property
    def thumbs(self):
        return os.environ.get('MEDIA_THUMBS') or self._get(
            'paths', 'thumbs', os.path.join(BASE, 'thumbs'))

    @property
    def work_dir(self):
        """运行期中间产物（翻译词典解包位置等）"""
        return os.environ.get('GALLERY_WORK') or self._get(
            'paths', 'work_dir', os.path.join(BASE, 'work'))

    @property
    def downloads(self):
        """下载器默认输出根目录"""
        return self._get('paths', 'downloads', os.path.join(BASE, 'downloads'))

    @property
    def tag_zh_sqlite(self):
        return os.path.join(self.work_dir, 'tag_zh.sqlite')

    @property
    def tag_zh_pack(self):
        return os.environ.get('TAG_ZH_PACK') or self._get(
            'paths', 'tag_zh_pack', os.path.join(BASE, 'data', 'tag_zh.tsv.xz'))

    # ---------- 服务 ----------
    @property
    def port(self):
        return self._get_int('server', 'port', 8080)

    @property
    def host(self):
        return self._get('server', 'host', '0.0.0.0')

    @property
    def port_tries(self):
        """起始端口被占用时往后顺延多少个"""
        return self._get_int('server', 'port_tries', 20)

    # ---------- 缩略图 ----------
    @property
    def thumb_size(self):
        return self._get_int('thumbs', 'size', 320)

    @property
    def thumb_quality(self):
        return self._get_int('thumbs', 'quality', 82)

    # ---------- 网络 ----------
    @property
    def proxy(self):
        """下载器/取图用的 HTTP 代理。留空则读 http_proxy 等环境变量。"""
        return self._get('network', 'proxy', '')

    @property
    def pixiv_token(self):
        """
        pixiv refresh_token（可选）。

        用途：全部作品都是 R-18 的作者，未登录的网页接口会直接返回空列表，
        必须走 App API 才拿得到。不填就只用网页接口（普通作者不受影响）。

        注意：本仓库不含任何凭据；token 请放环境变量 PIXIV_TOKEN，
        或自己的 gallery.conf（已被 .gitignore 排除）。
        """
        return os.environ.get('PIXIV_TOKEN') or self._get('network', 'pixiv_token', '')

    @property
    def pixiv_cookie(self):
        return os.environ.get('PIXIV_COOKIE') or self._get('network', 'pixiv_cookie', '')

    # ---------- 诊断 ----------
    def describe(self):
        """打印当前生效配置，排查「为什么它去扫了那个目录」"""
        rows = [
            ('配置文件', CONF if os.path.exists(CONF) else f'{CONF}（不存在，全部用默认值）'),
            ('扫描根', self.scan_roots),
            ('索引库', self.media_db),
            ('标签库', self.tags_db),
            ('缩略图', self.thumbs),
            ('工作目录', self.work_dir),
            ('下载目录', self.downloads),
            ('监听', f'{self.host}:{self.port}（被占则顺延 {self.port_tries} 个）'),
            ('代理', self.proxy or '未配置（读 http_proxy 等环境变量）'),
            ('pixiv token', '已配置' if self.pixiv_token else '未配置（全 R-18 作者会拿不到作品列表）'),
        ]
        w = max(len(k) for k, _ in rows)
        out = []
        for k, v in rows:
            if isinstance(v, list):
                out.append(f'{k.ljust(w)} : {v[0] if v else "（空）"}')
                for x in v[1:]:
                    out.append(f'{"".ljust(w)}   {x}')
            else:
                out.append(f'{k.ljust(w)} : {v}')
        return '\n'.join(out)


CFG = Config()


def ensure_conf():
    """首次运行把示例配置复制成 gallery.conf（不覆盖已有文件）。"""
    if os.path.exists(CONF):
        return CONF, False
    if not os.path.exists(EXAMPLE):
        return CONF, False
    try:
        shutil.copyfile(EXAMPLE, CONF)
        return CONF, True
    except OSError as e:
        print(f'[config] 无法创建 {CONF}: {e}', flush=True)
        return CONF, False


if __name__ == '__main__':
    import sys
    if '--init' in sys.argv:
        p, created = ensure_conf()
        print(f'{"已创建" if created else "已存在"}: {p}')
    print(CFG.describe())
