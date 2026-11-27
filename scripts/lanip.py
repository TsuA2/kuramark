#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
枚举本机所有可访问的 IPv4 地址，供启动脚本和 server.py 打印访问地址用。

跨平台策略 —— 按可靠性依次尝试，任何一级拿到结果就停：

  POSIX (Linux / Android / macOS)
    1. libc getifaddrs()  —— 一次调用拿到全部接口，含 flags，首选
    2. 解析 ifconfig      —— 外部命令兜底
    3. ioctl(SIOCGIFADDR) —— 需要先知道接口名，再兜底

  Windows
    fcntl 模块不存在，上面三种都不可用，因此单独走 ioctl
    ioctl(0x8915 / 0x891B) —— 按常见接口名探测（Wi-Fi / 以太网）

  全平台
    最后兜底：UDP connect 探测 —— 只能拿到默认出口那一条地址

注意：Android 上 socket.if_nameindex() 与 /sys/class/net 常因权限不可用
（Termux 环境尤其明显），所以不把它们当作主路径。
"""
import ctypes
import socket
import struct
import subprocess

# fcntl 是 POSIX 专有模块，Windows 没有。这里做成可选：
# 缺失时 ioctl 那条路自动跳过，其余兜底照常工作。
try:
    import fcntl
except ImportError:                                  # Windows
    fcntl = None

AF_INET = socket.AF_INET
IFF_UP = 0x1
IFF_RUNNING = 0x40
IFF_LOOPBACK = 0x8

SIOCGIFADDR = 0x8915
SIOCGIFNETMASK = 0x891B


class _ifaddrs(ctypes.Structure):
    pass


_ifaddrs._fields_ = [
    ('ifa_next', ctypes.POINTER(_ifaddrs)),
    ('ifa_name', ctypes.c_char_p),
    ('ifa_flags', ctypes.c_uint),
    ('ifa_addr', ctypes.c_void_p),
    ('ifa_netmask', ctypes.c_void_p),
    ('ifa_ifu', ctypes.c_void_p),
    ('ifa_data', ctypes.c_void_p),
]


def _via_getifaddrs():
    """首选：libc getifaddrs()，无外部依赖，一次拿全。

    仅 POSIX 可用 —— Windows 的 CRT 里没有这个符号，直接返回空让后面的兜底接手。
    """
    if fcntl is None:                  # Windows
        return []
    try:
        libc = ctypes.CDLL("libc.so", use_errno=True)
    except OSError:
        return []
    libc.getifaddrs.argtypes = [ctypes.POINTER(ctypes.POINTER(_ifaddrs))]
    libc.getifaddrs.restype = ctypes.c_int
    libc.freeifaddrs.argtypes = [ctypes.POINTER(_ifaddrs)]

    head = ctypes.POINTER(_ifaddrs)()
    if libc.getifaddrs(ctypes.byref(head)) != 0:
        return []
    out = []
    try:
        p = head
        while p:
            ia = p.contents
            if ia.ifa_addr:
                fam = ctypes.cast(
                    ia.ifa_addr, ctypes.POINTER(ctypes.c_uint16)).contents.value
                if fam == AF_INET:
                    ip = socket.inet_ntoa(ctypes.string_at(ia.ifa_addr, 8)[4:8])
                    mask = ''
                    if ia.ifa_netmask:
                        mask_b = ctypes.string_at(ia.ifa_netmask, 8)[4:8]
                        mask = socket.inet_ntoa(mask_b)
                    out.append({
                        'name': ia.ifa_name.decode('utf-8', 'replace'),
                        'ip': ip,
                        'mask': mask,
                        'flags': ia.ifa_flags,
                    })
            p = ia.ifa_next
    finally:
        libc.freeifaddrs(head)
    return out


def _via_ifconfig():
    """兜底一：解析 ifconfig（Windows 无此命令，直接返回空）。"""
    if fcntl is None:                  # Windows
        return []
    try:
        txt = subprocess.run(['ifconfig'], capture_output=True, text=True,
                             timeout=5).stdout
    except Exception:
        return []
    out = []
    name = None
    for line in txt.splitlines():
        if line and not line[0].isspace():
            name = line.split(':')[0].strip()
            flags = 0
            if '<' in line and '>' in line:
                tokens = line.split('<', 1)[1].split('>', 1)[0].split(',')
                if 'UP' in tokens:
                    flags |= IFF_UP
                if 'RUNNING' in tokens:
                    flags |= IFF_RUNNING
                if 'LOOPBACK' in tokens:
                    flags |= IFF_LOOPBACK
            continue
        s = line.strip()
        if name and s.startswith('inet '):
            parts = s.split()
            ip = parts[1]
            mask = ''
            if 'netmask' in parts:
                raw = parts[parts.index('netmask') + 1]
                try:
                    mask = socket.inet_ntoa(struct.pack('>I', int(raw, 16)))
                except (ValueError, struct.error):
                    mask = raw
            out.append({'name': name, 'ip': ip, 'mask': mask, 'flags': flags})
    return out


def _via_ioctl():
    """
    兜底二：按已知接口名 ioctl 取地址。

    POSIX 用 fcntl.ioctl，Windows 用 socket.ioctl —— 两边的调用形式不同：
      POSIX  : fcntl.ioctl(fd, SIOCGIFADDR, struct.pack('256s', name))
      Windows: sock.ioctl(SIOCGIFADDR, name_bytes + padding)
    请求码两边一致（0x8915 / 0x891b）。
    """
    if fcntl is None:
        return _via_ioctl_windows()
    names = ['wlan0', 'ap0', 'tun0', 'rmnet_data0', 'rmnet_data1', 'eth0', 'lo']
    out = []
    try:
        s = socket.socket(AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return []
    try:
        for n in names:
            try:
                res = fcntl.ioctl(s.fileno(), SIOCGIFADDR,
                                  struct.pack('256s', n.encode()[:15]))
                ip = socket.inet_ntoa(res[20:24])
                try:
                    m = fcntl.ioctl(s.fileno(), SIOCGIFNETMASK,
                                    struct.pack('256s', n.encode()[:15]))
                    mask = socket.inet_ntoa(m[20:24])
                except OSError:
                    mask = ''
                flags = IFF_LOOPBACK if n == 'lo' else (IFF_UP | IFF_RUNNING)
                out.append({'name': n, 'ip': ip, 'mask': mask, 'flags': flags})
            except OSError:
                pass
    finally:
        s.close()
    return out


def _via_ioctl_windows():
    """
    Windows 的接口地址查询。

    用 socket.ioctl 发 SIOCGIFADDR / SIOCGIFNETMASK，名字要按 Windows
    的常见网卡命名试一遍（「Wi-Fi」「以太网」是中文系统的默认名，
    英文系统是 "Wi-Fi" / "Ethernet"）。

    Windows 没有稳定的「枚举全部接口」的纯标准库接口，所以这里只做
    尽力而为：拿不到就交给 UDP 兜底，不影响服务本身可用。
    """
    names = ['Wi-Fi', 'WiFi', 'Ethernet', '以太网', 'WLAN', 'wlan0',
             'eth0', 'en0', '本地连接']
    out = []
    try:
        s = socket.socket(AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return []
    try:
        for n in names:
            for code, is_mask in ((SIOCGIFADDR, False), (SIOCGIFNETMASK, True)):
                try:
                    # Windows 版 ioctl 传的是「接口名 + 输出缓冲区」
                    buf = s.ioctl(code, n.encode('ascii', 'ignore')[:32])
                    ip = socket.inet_ntoa(buf[20:24])
                except (OSError, AttributeError, UnicodeError):
                    continue
                if is_mask:
                    # 掩码拿到后再补进上一条记录
                    if out and out[-1]['name'] == n:
                        out[-1]['mask'] = ip
                else:
                    out.append({'name': n, 'ip': ip, 'mask': '',
                                'flags': IFF_UP | IFF_RUNNING})
    finally:
        try:
            s.close()
        except Exception:
            pass
    return out


def _via_udp_probe():
    """兜底三：UDP connect 拿默认出口地址，只有一条。"""
    for probe in ('8.8.8.8', '223.5.5.5'):
        try:
            s = socket.socket(AF_INET, socket.SOCK_DGRAM)
            s.settimeout(1.5)
            s.connect((probe, 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith('0.'):
                return [{'name': 'default', 'ip': ip, 'mask': '',
                         'flags': IFF_UP | IFF_RUNNING}]
        except OSError:
            continue
        finally:
            try:
                s.close()
            except Exception:
                pass
    return []


def interfaces():
    """
    返回所有 IPv4 地址列表，每项 {name, ip, mask, flags}。
    已排序：真实网卡（wlan/eth）优先，VPN/隧道靠后，回环最后；并去重。
    """
    for fn in (_via_getifaddrs, _via_ifconfig, _via_ioctl, _via_udp_probe):
        try:
            rows = fn()
        except Exception:
            rows = []
        if rows:
            break
    else:
        rows = []

    seen = set()
    uniq = []
    for r in rows:
        if r['ip'] in seen:
            continue
        seen.add(r['ip'])
        uniq.append(r)

    uniq.sort(key=_rank)
    return uniq


# 隧道/虚拟网卡：能连但不是「同一 WiFi 下别人能访问」的那种
_VIRTUAL_PREFIX = ('tun', 'tap', 'rmnet', 'ccmni', 'pdp', 'ppp', 'dummy',
                   'bridge', 'docker', 'veth', 'ifb', 'clat', 'v4-', 'sit')
_REAL_PREFIX = ('wlan', 'wl', 'eth', 'ap', 'swlan', 'wifi')


def _rank(r):
    """越小越靠前。目标是让 wlan0 的家用/热点地址排第一。"""
    name = r['name'].lower()
    ip = r['ip']

    loop = 1 if (r['flags'] & IFF_LOOPBACK or ip.startswith('127.')) else 0
    down = 0 if (r['flags'] & IFF_UP) else 1

    if name.startswith(_REAL_PREFIX):
        kind = 0        # 真网卡
    elif name.startswith(_VIRTUAL_PREFIX):
        kind = 2        # 隧道/蜂窝虚拟口
    else:
        kind = 1        # 认不出来，中间

    # 家用局域网段比一些奇怪的段更可信
    if ip.startswith('192.168.'):
        seg = 0
    elif ip.startswith('10.'):
        seg = 1
    elif ip.startswith('172.'):
        try:
            second = int(ip.split('.')[1])
        except (IndexError, ValueError):
            second = 0
        seg = 2 if 16 <= second <= 31 else 3
    else:
        seg = 4

    return (loop, down, kind, seg, name)


def is_loopback(r):
    return bool(r['flags'] & IFF_LOOPBACK) or r['ip'].startswith('127.')


def lan_addresses():
    """非回环地址（能给别人用的），按可信度排序。拿不到就退回回环。"""
    rows = interfaces()
    lan = [r['ip'] for r in rows if not is_loopback(r) and r['flags'] & IFF_UP]
    return lan or [r['ip'] for r in rows] or ['127.0.0.1']


def primary_lan():
    """最可能对外的那个地址：优先真实无线/以太网卡 + 私有网段。"""
    return lan_addresses()[0]


def urls(port):
    """
    按可用性排序给出全部访问地址（非回环在前）。
    顺序与 http-server 的风格一致，但真实网卡排在 VPN 前。
    """
    rows = interfaces()
    up = [r for r in rows if r['flags'] & IFF_UP] or rows
    up = sorted(up, key=_rank)
    order = [r['ip'] for r in up if not is_loopback(r)]
    order += [r['ip'] for r in up if is_loopback(r)]
    seen = set()
    out = []
    for ip in order:
        if ip in seen:
            continue
        seen.add(ip)
        host = f'[{ip}]' if ':' in ip else ip
        out.append(f'http://{host}:{port}')
    return out or [f'http://127.0.0.1:{port}']


if __name__ == '__main__':
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    for r in interfaces():
        kind = '回环' if is_loopback(r) else '局域网'
        state = 'up' if r['flags'] & IFF_UP else 'down'
        print(f"{r['name']:<12} {r['ip']:<16} {r['mask']:<16} {kind} {state}")
    print()
    for u in urls(port):
        print(u)
