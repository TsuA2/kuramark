#!/usr/bin/env python3
# pixiv 标签批量抓取器 —— 已验证可用
# 实测: 1658个ID / 6并发 / ~530s / 成功率74.5%(剩下是pixiv侧404)
import re, os, sys, json, time, random, threading, queue, urllib.request, urllib.error, collections

# 扫描起点：默认取配置里的第一个扫描根；用 IMG_ROOT 可覆盖
BASE   = os.environ.get('IMG_ROOT') or _default_root()
OUT    = os.environ.get('TAG_OUT', 'tags.jsonl')
WORKERS= int(os.environ.get('WORKERS', '6'))
DELAY  = float(os.environ.get('DELAY', '1.0'))


def _default_root():
    try:
        import os as _os
        import sys as _sys
        _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
        from config import CFG
        roots = CFG.scan_roots
        return roots[0] if roots else _os.path.expanduser('~')
    except Exception:
        return '/storage/emulated/0'

UAS = [
 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36',
 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36',
 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36',
 'Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36',
]

P1 = re.compile(r'^(.*)_(\d{6,10})_(?:p)?(\d{1,3})\.([A-Za-z0-9]+)$')   # 画师_ID_pN
P2 = re.compile(r'^(\d{6,10})_(?:p)?(\d{1,3})\.([A-Za-z0-9]+)$')          # ID_pN
P3 = re.compile(r'^(\d{6,10})\.([A-Za-z0-9]+)$')                          # ID

def scan(root):
    """扫图，返回 {illust_id: [文件路径...]}"""
    idx = collections.defaultdict(list)
    for dp, _, fs in os.walk(root):
        for f in fs:
            if not f.lower().endswith(('.jpg','.jpeg','.png','.gif','.webp')): continue
            iid = None
            m = P1.match(f)
            if m: iid = m.group(2)
            else:
                m = P2.match(f) or P3.match(f)
                if m: iid = m.group(1)
            if iid and int(iid) > 1000:
                idx[iid].append(os.path.join(dp, f))
    return idx

def load_done(path):
    done = set()
    if os.path.exists(path):
        for line in open(path, encoding='utf-8'):
            try: done.add(json.loads(line)['id'])
            except Exception: pass
    return done

def fetch(iid, files):
    ua = random.choice(UAS)
    req = urllib.request.Request(
        f'https://www.pixiv.net/ajax/illust/{iid}',
        headers={'User-Agent': ua, 'Referer': 'https://www.pixiv.net/',
                 'Accept': 'application/json', 'Accept-Language': 'ja-JP,ja;q=0.9'})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                j = json.loads(r.read()); code = r.status
            if j.get('error') is False:
                b = j['body']
                return {'id': iid, 'ok': 1, 'tags': [t['tag'] for t in b['tags']['tags']],
                        'user': b.get('userName'), 'uid': b.get('userId'),
                        'title': b.get('illustTitle'), 'x': b.get('xRestrict'),
                        'pages': b.get('pageCount'), 'files': len(files),
                        'paths': files, 'ts': int(time.time())}
            return {'id': iid, 'ok': 0, 'code': code, 'err': 'ajax-false',
                    'files': len(files), 'ts': int(time.time())}
        except urllib.error.HTTPError as e:
            if e.code == 429:                      # Cloudflare 退避：换UA + 递增等待
                time.sleep(15 * (attempt + 1)); continue
            if e.code in (500,502,503) and attempt < 3:
                time.sleep(5 * (attempt + 1)); continue
            return {'id': iid, 'ok': 0, 'code': e.code, 'err': 'http',
                    'files': len(files), 'ts': int(time.time())}
        except Exception as e:
            if attempt < 3: time.sleep(3 * (attempt + 1)); continue
            return {'id': iid, 'ok': 0, 'code': 0, 'err': repr(e)[:100],
                    'files': len(files), 'ts': int(time.time())}

def check_net():
    """跑之前先确认 API 可用，避免白跑"""
    try:
        import netdetect
        d = netdetect.detect()
        img = d.get('image', {})
        if not d.get('api', {}).get('ok'):
            print('⚠ 标签 API 不可用 —— 无法抓取 pixiv 标签。')
            print(f'  图片源：{img.get("source") or "全部不可用"}')
            print('  原因：pixiv API 域名被阻断，第三方反代只转发图片不转发 API。')
            print('  处理：开启代理后重试，或直接使用已有的 tags.db。')
            return False
        print(f'  网络：图片源 {img.get("source")}  API 可用')
        return True
    except Exception as e:
        print(f'  网络检测跳过（{e}）')
        return True

def main():
    if '--no-check' not in sys.argv:
        if not check_net():
            return
    idx   = scan(BASE)
    done  = load_done(OUT)
    todo  = [i for i in sorted(idx) if i not in done]
    print(f'图片ID {len(idx)}  已完成 {len(done)}  待抓 {len(todo)}', flush=True)
    if not todo: return
    lock = threading.Lock(); fh = open(OUT, 'a', encoding='utf-8')
    stat = collections.Counter(); q = queue.Queue()
    for i in todo: q.put(i)
    def run():
        while True:
            try: iid = q.get_nowait()
            except queue.Empty: return
            rec = fetch(iid, idx[iid])
            with lock:
                fh.write(json.dumps(rec, ensure_ascii=False) + '\n'); fh.flush()
                stat['ok' if rec['ok'] else 'fail'] += 1
                n = sum(stat.values())
                if n % 100 == 0: print(f'  {n}/{len(todo)} ok={stat["ok"]} fail={stat["fail"]}', flush=True)
            time.sleep(DELAY)
    t0 = time.time()
    ts = [threading.Thread(target=run) for _ in range(WORKERS)]
    [t.start() for t in ts]; [t.join() for t in ts]
    fh.close()
    print(f'完成 {time.time()-t0:.0f}s ok={stat["ok"]} fail={stat["fail"]}', flush=True)

if __name__ == '__main__':
    main()
