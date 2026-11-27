'use strict';
/* 图库前端 —— 纯原生，无构建 */

const S = {
  q: '', tag: [], x: [], author: '', dir: '', volume: '', illust: '',
  ar: '', hasTags: '', series: '', tagkind: '', expandSeries: false, sort: 'new', size: 120,
  swapNav: false,
  page: 1, pages: 1, total: 0,
  items: [], loading: false, done: false,
  viewerIdx: -1,
};

/* 查看器缩放状态：scale 缩放倍数，tx/ty 平移偏移（px） */
let zoomed = false;   // 是否处于放大状态（兼容旧逻辑，= scale > 1）

const $ = id => document.getElementById(id);
const el = (t, c, txt) => { const e = document.createElement(t); if (c) e.className = c; if (txt != null) e.textContent = txt; return e; };

/* ---------- 请求 ---------- */
function qs(extra = {}) {
  const p = new URLSearchParams();
  if (S.q) p.set('q', S.q);
  S.tag.forEach(t => p.append('tag', t));
  S.x.forEach(t => p.append('x', t));
  if (S.author) p.set('author', S.author);
  if (S.dir) p.set('dir', S.dir);
  if (S.volume) p.set('volume', S.volume);
  if (S.illust) p.set('illust', S.illust);
  if (S.ar) p.set('ar', S.ar);
  if (S.hasTags) p.set('has_tags', S.hasTags);
  if (S.series) p.set('series', S.series);
  if (S.tagkind) p.set('tagkind', S.tagkind);
  p.set('collapse', S.expandSeries ? '0' : '1');   // 默认折叠图集
  p.set('sort', S.sort);
  p.set('size', S.size);
  for (const k in extra) p.set(k, extra[k]);
  return p.toString();
}

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(r.status);
  return r.json();
}

/* ---------- 图片墙 ---------- */
const MAX_RATIO = 3.2;   // 超过这个长宽比的图在网格里限高显示

function makeCard(it) {
  const c = el('div', 'card');

  // 用数据库里的真实尺寸写 aspect-ratio，图片未加载时也占对的位置，不跳动
  const w = it.width || 0, h = it.height || 0;
  if (w > 0 && h > 0) {
    const ratio = h / w;
    if (ratio > MAX_RATIO) {
      c.classList.add('capped');
      c.style.aspectRatio = `1 / ${MAX_RATIO}`;
      c.dataset.tall = '1';
    } else {
      c.style.aspectRatio = `${w} / ${h}`;
    }
  } else {
    c.style.aspectRatio = '1 / 1';
  }

  const img = el('img');
  img.loading = 'lazy';
  img.decoding = 'async';
  img.alt = it.name;
  img.src = `/thumb/${it.key}.jpg`;
  img.onerror = () => { c.classList.add('nothumb'); img.removeAttribute('src'); };
  c.appendChild(img);

  // 卷没挂载：缩略图（存内部）照常显示，但原图读不到。
  // 在格子上直接标出来，免得靠一张张点开才发现。
  if (it.mounted === false) {
    c.classList.add('volmiss');
    const m = el('div', 'badge volbadge', '⚠ 未挂载');
    m.title = `「${it.vol_label || it.vol || '该存储'}」未挂载，原图读不到`;
    c.appendChild(m);
  }

  // 左上角徽标纵向堆叠：图集徽标最显眼，其次是 pixiv ID
  const sn = it.series_visible || it.series_n;
  const tl = el('div', 'badges-tl');
  if (sn > 1) {
    const b = el('div', 'badge ser', `◧ ${sn} 张`);
    b.title = `图集，共 ${sn} 张`;
    tl.appendChild(b);
  }
  if (c.dataset.tall) tl.appendChild(el('div', 'badge tall', '长图'));
  if (it.illust_id) tl.appendChild(el('div', 'badge tagcount', '#' + it.illust_id));
  if (tl.children.length) c.appendChild(tl);

  const nm = el('div', 'nm', it.name);
  c.appendChild(nm);

  c.onclick = () => openViewer(it);
  return c;
}

/* ---------- 瀑布流分列 ----------
   按当前视口宽度算列数，把卡片分发到「当前最矮的那一列」，
   视觉上从左到右均衡，且不改变 DOM 的相对顺序太多。
*/
const COL_MIN = 150;    // 每列最小宽度
let colCount = 0;
let colEls = [];        // 列 DOM
let colHeights = [];    // 每列累计高度（估算用）

function colsForWidth() {
  const gw = $('grid').clientWidth - 16;   // 减去 padding
  const n = Math.max(2, Math.floor(gw / (COL_MIN + 8)));
  return Math.min(n, 8);
}

function ensureCols(force) {
  const n = colsForWidth();
  if (!force && n === colCount && colEls.length) return;
  const g = $('grid');
  g.innerHTML = '';
  colEls = [];
  colHeights = [];
  colCount = n;
  for (let i = 0; i < n; i++) {
    const c = el('div', 'mcol');
    g.appendChild(c);
    colEls.push(c);
    colHeights.push(0);
  }
}

function shortestCol() {
  let mi = 0;
  for (let i = 1; i < colHeights.length; i++) {
    if (colHeights[i] < colHeights[mi]) mi = i;
  }
  return mi;
}

function appendCard(it) {
  const card = makeCard(it);
  // 估算高度用于均衡分布：列宽 × (h/w)
  const cw = colEls.length ? colEls[0].clientWidth || COL_MIN : COL_MIN;
  const w = it.width || 1, h = it.height || 1;
  const ratio = Math.min(h / w, MAX_RATIO);
  const i = shortestCol();
  colHeights[i] += cw * ratio + 8;
  colEls[i].appendChild(card);
}

function renderItems(list) {
  for (const it of list) appendCard(it);
}

async function loadPage(reset) {
  if (S.loading) return;
  if (!reset && (S.done || S.page > S.pages)) return;
  S.loading = true;
  $('loading').hidden = false;
  if (reset) {
    S.page = 1; S.items = []; S.done = false;
    ensureCols(true);
  }
  try {
    const d = await getJSON('/api/files?' + qs({ page: S.page }));
    S.total = d.total; S.pages = d.pages;
    const loaded = S.items.length + d.items.length;
    // 折叠模式下 total 是"条目数"（多图图集合成 1 条），不是图片总数，
    // 用"项"表述避免误解成丢图
    const unit = S.expandSeries ? '张' : '项';
    $('count').textContent = S.done
      ? `${d.total.toLocaleString()} ${unit}`
      : `${loaded.toLocaleString()} / ${d.total.toLocaleString()} ${unit}`;
    renderItems(d.items);
    S.items = S.items.concat(d.items);
    flatReset();          // 列表变了，扁平导航序列需要重建
    S.done = S.page >= d.pages;
    S.page++;
    $('empty').hidden = d.total > 0;
    if (S.done && d.total > 0) {
      $('count').textContent = `${d.total.toLocaleString()} ${unit} · 已全部加载`;
    }
    if (!S.done && $('grid').scrollHeight <= $('grid').clientHeight + 50) {
      setTimeout(fillViewport, 30);
    }
  } catch (e) {
    $('count').textContent = '加载失败: ' + e.message;
  } finally {
    S.loading = false;
    $('loading').hidden = true;
  }
}

/* 视口变化 → 重算列数并重排 */
let resizeTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if (!S.items.length) { ensureCols(true); return; }
    ensureCols(true);
    for (const it of S.items) appendCard(it);
  }, 180);
});

/* 无限滚动：#grid 自己是滚动容器，所以监听它的 scroll，
   距底部 800px 内就预加载下一页。比 IntersectionObserver 可靠
   （sentinel 在 flex 列布局里会被当成一列，观察不到）。 */
let scrollLock = false;
$('grid').addEventListener('scroll', () => {
  if (scrollLock || S.loading || S.done) return;
  const g = $('grid');
  const remain = g.scrollHeight - g.scrollTop - g.clientHeight;
  if (remain < 800) {
    scrollLock = true;
    loadPage(false).finally(() => {
      // 简短节流，避免一次滚动触发多次
      setTimeout(() => { scrollLock = false; }, 120);
    });
  }
}, { passive: true });

/* 首屏不够高时（例如筛出结果很少或窗口很高），自动补页直到能滚或已到底 */
async function fillViewport() {
  const g = $('grid');
  let guard = 0;
  while (!S.done && g.scrollHeight <= g.clientHeight + 50 && guard < 10) {
    guard++;
    await loadPage(false);
  }
}

/* ---------- 侧栏筛选 ---------- */
function markOn(node, on) { node.classList.toggle('on', on); }

async function loadFacets() {
  const d = await getJSON('/api/facets?' + qs());
  const st = d.stats;
  $('stats').innerHTML = '';
  for (const [k, v] of [['图片', st.files], ['有ID', st.with_id],
                        ['作品', st.illusts], ['标签', st.tags],
                        ['作者', st.artists], ['图集', st.series_multi],
                        ['已译', st.trans]]) {
    const div = el('div');
    div.innerHTML = `<b>${(v || 0).toLocaleString()}</b>${k}`;
    $('stats').appendChild(div);
  }

  tagCnHarvest(d.tags);          // 顺带把侧栏标签的译名缓存起来
  fillList('tagList', d.tags, 'tag');
  fillList('authorList', d.authors, 'author');
  fillList('dirList', d.dirs, 'dir');
  fillSeries(d.series || []);
  fillVolumes(d.volumes);
  loadNetStatus();

  $('tagHint').textContent = S.q ? '(当前结果内)' : '';
}

function fillList(id, arr, kind) {
  const box = $(id);
  box.innerHTML = '';
  if (!arr || !arr.length) { box.appendChild(el('div', 'item', '（无）')); return; }
  const cur = kind === 'tag' ? S.tag : kind === 'author' ? [S.author] :
              kind === 'dir' ? [S.dir] : [];
  for (const it of arr) {
    const name = it.name;
    const on = cur.includes(name) && name !== '';
    const row = el('div', 'item' + (on ? ' on' : ''));
    // 双语：主显示译名（无译名则原名），右侧虚字显示原文
    const hasCn = kind === 'tag' && it.cn && it.cn !== name;
    let label = hasCn ? it.cn : name;
    if (kind === 'dir' && name === '.') label = '(根)';
    const lbl = el('span', 'lbl');
    if (hasCn) {
      lbl.appendChild(el('span', 'cn', label));
      lbl.appendChild(el('span', 'orig', name));
      lbl.title = `${name}\n译名：${it.cn}`;
    } else {
      lbl.textContent = label;
    }
    row.appendChild(lbl);
    row.appendChild(el('span', 'n', it.n.toLocaleString()));

    // 标签/作者：支持「加」「排除」两个动作
    if (kind === 'tag' || kind === 'author') {
      const act = el('div', 'act');
      const inc = el('span', null, '+');
      inc.title = kind === 'tag' ? '按此标签筛选' : '只看该作者';
      const exc = el('span', null, '−');
      exc.title = kind === 'tag' ? '排除此标签' : '排除该作者';
      act.appendChild(inc); act.appendChild(exc);
      inc.onclick = e => { e.stopPropagation(); kind === 'tag' ? addTag(name) : (S.author = name, refresh()); };
      exc.onclick = e => { e.stopPropagation(); kind === 'tag' ? addExclude(name) : (S.author = '', refresh()); };
      row.appendChild(act);
    }

    row.onclick = () => {
      if (kind === 'tag') toggleTag(name);
      else if (kind === 'author') { S.author = (S.author === name ? '' : name); refresh(); }
      else if (kind === 'dir') { S.dir = (S.dir === name ? '' : name); refresh(); }
    };
    box.appendChild(row);
  }
}

function fillSeries(arr) {
  const box = $('seriesList');
  if (!box) return;
  box.innerHTML = '';
  if (!arr.length) { box.appendChild(el('div', 'item', '（无多图系列）')); return; }
  for (const s of arr) {
    const row = el('div', 'item');
    const nm = (s.key || '').split('|').pop();
    row.appendChild(el('span', 'lbl', nm));
    row.appendChild(el('span', 'n', s.n + '张'));
    row.onclick = () => openSeries(s.id);
    box.appendChild(row);
  }
}

async function openSeries(sid) {
  try {
    const d = await getJSON('/api/series/' + sid);
    if (!d || d.error || !d.files || !d.files.length) return;
    const files = [...d.files].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
      .map(f => ({ ...f, series_title: d.title, series_n: d.files.length,
                   series_seq: f.seq, series_id: sid }));
    seriesCache.set(sid, files);
    // 该图集若在主列表里，定位到它的扁平格子，翻页就能接上主列表
    flatBuild();
    const fi = flatList.findIndex(nd => nd.kind === 'series' && nd.sid === sid);
    if (fi >= 0) {
      flatList[fi].files = files;
      await gotoFlat(fi, 0);
      return;
    }
    // 主列表里没有（被筛掉了）：退回纯图集内浏览
    vMode = 'series';
    vSeriesId = sid;
    vSeriesTitle = d.title || '';
    vList = files;
    vIdx = 0;
    vFlatIdx = 0; vFlatSeq = 0;
    await showViewer();
  } catch { }
}

async function loadNetStatus() {
  const box = $('netStatus');
  if (!box) return;
  try {
    const n = await getJSON('/api/net');
    const img = n.image || {}, api = n.api || {};
    box.innerHTML = '';
    const line = (txt, cls) => {
      const d = el('div', 'netline ' + (cls || ''));
      d.textContent = txt;
      box.appendChild(d);
    };
    if (img.source) {
      line(`图片源 ${img.source}`, 'ok');
    } else {
      line('图片源 全部不可用', 'bad');
    }
    line(api.ok ? '标签API 可用' : '标签API 不可用', api.ok ? 'ok' : 'bad');
    if (!api.ok) {
      const tip = el('div', 'nettip');
      tip.textContent = '开代理后可抓新标签；图片不受影响';
      box.appendChild(tip);
    }
  } catch { }
}

function fillVolumes(arr) {
  const box = $('volList');
  box.innerHTML = '';
  for (const v of arr) {
    const row = el('div', 'item' + (S.volume === v.uuid ? ' on' : '') + (v.present ? '' : ' off'));
    row.appendChild(el('span', 'lbl', v.label || v.uuid));
    row.appendChild(el('span', 'n', v.present ? '已挂载' : '未挂载'));
    row.onclick = () => { S.volume = S.volume === v.uuid ? '' : v.uuid; refresh(); };
    box.appendChild(row);
  }
}

/* ---------- 标签操作 ---------- */
function addTag(t) { if (!S.tag.includes(t)) { S.tag.push(t); refresh(); } }
function removeTag(t) { S.tag = S.tag.filter(x => x !== t); refresh(); }
function toggleTag(t) { S.tag.includes(t) ? removeTag(t) : addTag(t); }
function addExclude(t) { if (!S.x.includes(t)) { S.x.push(t); refresh(); } }
function removeExclude(t) { S.x = S.x.filter(x => x !== t); refresh(); }

function renderChips() {
  const box = $('chips');
  box.innerHTML = '';
  if (S.q) box.appendChild(chip('搜索: ' + S.q, 'search'));
  for (const t of S.tag) box.appendChild(chip(tagLabel(t), 'tag', t));
  for (const t of S.x) box.appendChild(chip('排除 ' + tagLabel(t), 'x', t, true));
  if (S.author) box.appendChild(chip('作者: ' + S.author, 'author'));
  if (S.dir) box.appendChild(chip('目录: ' + (S.dir === '.' ? '(根)' : S.dir), 'dir'));
  if (S.illust) box.appendChild(chip('作品: ' + S.illust, 'illust'));
  if (S.volume) box.appendChild(chip('卷: ' + S.volume, 'volume'));
  if (S.ar) box.appendChild(chip('比例: ' + ({ portrait: '竖图', landscape: '横图', square: '方形' }[S.ar]), 'ar'));
  if (S.hasTags) box.appendChild(chip(S.hasTags === '1' ? '仅已有标签' : '仅无标签', 'hasTags'));
  if (S.series) box.appendChild(chip('仅多图系列', 'series'));

  // 有标签还没译名（例如刚点侧栏就立刻刷新，facets 尚未回来）：
  // 异步补一次译名，拿到后只重绘一次，避免抖动
  const want = [...S.tag, ...S.x].filter(t => t && !tagCn.has(t));
  if (want.length) {
    tagCnEnsure(want).then(changed => {
      if (changed && $('chips').childElementCount) renderChips();
    });
  }
}

/* ---------- 标签译名缓存 ----------
 * 过滤 chip 要显示中文，但 S.tag 里存的是原始标签名（查询要用原文）。
 * 译名来自 /api/facets 与各次 /api/* 响应里顺带出现的 cn 字段，
 * 都塞进这个 Map，避免为每个 chip 单独发请求。 */
const tagCn = new Map();

function tagCnRemember(name, cn) {
  if (!name) return;
  if (cn && cn !== name) tagCn.set(name, cn);
  else if (!tagCn.has(name)) tagCn.set(name, null);   // 记下"已查过，无译名"
}

/* 取显示名：有译名用译名，否则原文 */
function tagLabel(name) {
  const cn = tagCn.get(name);
  return cn || name;
}

/* 把某个响应里的 {name, cn} 数组灌进缓存 */
function tagCnHarvest(list) {
  if (!Array.isArray(list)) return;
  for (const o of list) {
    if (o && o.name) tagCnRemember(o.name, o.cn);
  }
}

/* 批量补齐缓存里没有译名的标签（一次性拉 /api/tags） */
async function tagCnEnsure(names) {
  const missing = names.filter(n => n && !tagCn.has(n));
  if (!missing.length) return false;
  try {
    const d = await getJSON('/api/tags?limit=2000&sort=cnt');
    tagCnHarvest(d && d.items);
    let got = false;
    for (const n of missing) {
      if (!tagCn.has(n)) tagCnRemember(n, null);
      if (tagCn.get(n)) got = true;
    }
    return got;
  } catch { return false; }
}

function chip(label, kind, val, isExclude) {
  const c = el('span', 'chip' + (isExclude ? ' exclude' : ''));
  c.appendChild(el('b', null, label));
  const b = el('button', null, '✕');
  b.onclick = () => {
    switch (kind) {
      case 'search': S.q = ''; $('q').value = ''; break;
      case 'tag': removeTag(val); return;
      case 'x': removeExclude(val); return;
      case 'author': S.author = ''; break;
      case 'dir': S.dir = ''; break;
      case 'illust': S.illust = ''; break;
      case 'volume': S.volume = ''; break;
      case 'ar': S.ar = ''; $('ar').value = ''; break;
      case 'hasTags': S.hasTags = ''; $('hasTags').value = ''; break;
      case 'series': S.series = ''; $('seriesFilter').value = ''; break;
    }
    refresh();
  };
  c.appendChild(b);
  return c;
}

/* ---------- 刷新 ---------- */
let refreshTimer = null;
function refresh() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    renderChips();
    loadFacets();
    loadPage(true);
  }, 60);
}

/* ---------- 搜索 + 补全 ---------- */
let sugTimer = null, sugIdx = -1;
$('q').addEventListener('input', e => {
  const v = e.target.value;
  clearTimeout(sugTimer);
  if (!v.trim()) { $('suggest').hidden = true; return; }
  sugTimer = setTimeout(async () => {
    try {
      const d = await getJSON('/api/suggest?q=' + encodeURIComponent(v));
      const box = $('suggest');
      box.innerHTML = '';
      if (!d.items.length) { box.hidden = true; return; }
      sugIdx = -1;
      for (const it of d.items) {
        const row = el('div');
        row.appendChild(el('span', null, it.name));
        row.appendChild(el('span', 'sug-cnt', it.cnt));
        row.onclick = () => { $('q').value = it.name; S.q = it.name; $('suggest').hidden = true; refresh(); };
        box.appendChild(row);
      }
      box.hidden = false;
    } catch { }
  }, 180);
});
$('q').addEventListener('keydown', e => {
  const box = $('suggest');
  const rows = [...box.querySelectorAll('div')];
  if (e.key === 'ArrowDown' && rows.length) {
    e.preventDefault(); sugIdx = Math.min(sugIdx + 1, rows.length - 1);
    rows.forEach((r, i) => r.classList.toggle('sel', i === sugIdx));
  } else if (e.key === 'ArrowUp' && rows.length) {
    e.preventDefault(); sugIdx = Math.max(sugIdx - 1, 0);
    rows.forEach((r, i) => r.classList.toggle('sel', i === sugIdx));
  } else if (e.key === 'Enter') {
    if (sugIdx >= 0 && rows[sugIdx]) { rows[sugIdx].click(); return; }
    S.q = e.target.value.trim(); box.hidden = true; refresh();
  } else if (e.key === 'Escape') { box.hidden = true; }
});
document.addEventListener('click', e => {
  if (!$('suggest').contains(e.target) && e.target !== $('q')) $('suggest').hidden = true;
});

/* ---------- 工具栏 ---------- */
$('sort').onchange = e => { S.sort = e.target.value; refresh(); };
$('ar').onchange = e => { S.ar = e.target.value; refresh(); };
$('hasTags').onchange = e => { S.hasTags = e.target.value; refresh(); };
$('seriesFilter').onchange = e => { S.series = e.target.value; refresh(); };
$('expandSeries').onchange = e => { S.expandSeries = e.target.checked; refresh(); };
$('tagKind').onchange = e => { S.tagkind = e.target.value; refresh(); };
$('pageSize').onchange = e => { S.size = +e.target.value; refresh(); };

/* 移动端侧栏 */
$('filterToggle').onclick = () => $('sidebar').classList.toggle('open');
document.querySelector('.content').addEventListener('click', () => {
  if (window.innerWidth <= 760) $('sidebar').classList.remove('open');
});

/* ---------- 查看器 ---------- */
let vList = [], vIdx = -1;

/* 当前查看的上下文：main=主界面顺序，series=图集内顺序 */
let vMode = 'main';
let vSeriesId = null;
let vSeriesTitle = '';

/* ============================================================
 * 扁平导航序列
 *
 * 主列表是「折叠」的：一个图集只占一个条目。但翻页时希望
 * 单图 -> 图集第1张 -> 第2张 ... -> 图集末张 -> 下一个条目，
 * 也就是要一条把图集按 seq 展开后的线性长链。
 *
 * 所以维护 flatList：与 S.items 一一对应的占位，展开后填充。
 *   { kind:'single', file }              单图
 *   { kind:'series', sid, files|null }   图集（files 惰性加载）
 * 惰性很关键：一页 120 条目里若有 20 个图集，全预加载会打 20 个请求。
 * ============================================================ */
let flatList = [];
let flatDirty = true;
const seriesCache = new Map();   // sid -> files[]

function flatReset() {
  flatDirty = true;
  flatList = [];
}

/* 把 S.items 转成扁平序列（同步部分：先占位，图集待加载） */
function flatBuild() {
  if (!flatDirty) return;
  flatList = [];
  for (const it of S.items) {
    const n = it.series_n || 0;
    if (n > 1) {
      flatList.push({ kind: 'series', sid: it.series_id, n, files: seriesCache.get(it.series_id) || null });
    } else {
      flatList.push({ kind: 'single', file: it });
    }
  }
  flatDirty = false;
}

/* 取某个扁平位置对应的 file；图集未加载则异步加载后返回 */
async function flatFileAt(i) {
  const node = flatList[i];
  if (!node) return null;
  if (node.kind === 'single') return node.file;
  if (!node.files) {
    try {
      const d = await getJSON('/api/series/' + node.sid);
      const files = (d && d.files) ? [...d.files].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0)) : [];
      node.files = files.map(f => ({
        ...f,
        series_id: node.sid,
        series_title: d ? d.title : '',
        series_n: files.length,
        series_seq: f.seq,
      }));
      seriesCache.set(node.sid, node.files);
    } catch {
      node.files = [];
    }
  }
  return node.files[0] || null;
}

/* 位置 -> 可显示项（含 seq 偏移，供标题显示 3/8） */
async function flatResolve(i) {
  const node = flatList[i];
  if (!node) return null;
  if (node.kind === 'single') return { file: node.file, node, seq: 0 };
  await flatFileAt(i);
  const f = node.files && node.files[0];
  return f ? { file: f, node, seq: 0 } : null;
}

/* 在扁平序列里定位某张图：先按 id 精确找，找不到再按 series_id 找 */
async function flatIndexOf(file) {
  flatBuild();
  // 1) 单图直接命中
  for (let i = 0; i < flatList.length; i++) {
    const nd = flatList[i];
    if (nd.kind === 'single' && nd.file.id === file.id) return { i, seq: 0 };
  }
  // 2) 图集：需要加载才能知道内部位置
  if (file.series_id) {
    for (let i = 0; i < flatList.length; i++) {
      const nd = flatList[i];
      if (nd.kind === 'series' && nd.sid === file.series_id) {
        await flatFileAt(i);
        const seq = (nd.files || []).findIndex(f => f.id === file.id);
        return { i, seq: seq < 0 ? 0 : seq };
      }
    }
  }
  return null;
}

/* 把当前「扁平位置 + 图集内序号」渲染成 vList/vIdx 供 showViewer 使用 */
async function gotoFlat(fi, seq = 0) {
  const node = flatList[fi];
  if (!node) return false;
  if (node.kind === 'single') {
    vMode = 'main';
    vSeriesId = null;
    vSeriesTitle = '';
    vList = [node.file];
    vIdx = 0;
    // 让 step() 知道在扁平序列的哪个格子，以及是单图视图
    vFlatIdx = fi; vFlatSeq = 0;
    await showViewer();
    return true;
  }
  await flatFileAt(fi);
  const files = node.files || [];
  if (!files.length) return false;
  const k = Math.min(Math.max(0, seq), files.length - 1);
  vMode = 'series';
  vSeriesId = node.sid;
  vSeriesTitle = files[0].series_title || '';
  vList = files;
  vIdx = k;
  vFlatIdx = fi; vFlatSeq = k;
  await showViewer();
  return true;
}

/* 扁平序列总页数（图集按 n 计） */
function flatTotal() {
  flatBuild();
  let t = 0;
  for (const nd of flatList) t += (nd.kind === 'series') ? (nd.files ? nd.files.length : nd.n) : 1;
  return t;
}

let vFlatIdx = 0;    // 当前所在扁平格子
let vFlatSeq = 0;    // 图集内序号（单图为 0）

async function openViewer(it) {
  flatBuild();
  const pos = await flatIndexOf(it);
  if (pos) {
    await gotoFlat(pos.i, pos.seq);
    return;
  }
  // 不在当前主列表里（例如从搜索/图集面板直接开）：退化为单图
  vMode = 'main';
  vSeriesId = null;
  vSeriesTitle = '';
  vList = S.items.length ? S.items : [it];
  vIdx = S.items.findIndex(x => x.id === it.id);
  if (vIdx < 0) { vList = [it]; vIdx = 0; }
  vFlatIdx = 0; vFlatSeq = 0;
  await showViewer();
}

/* 标签来源的显示约定：pixiv 蓝、手动橙、目录绿 */
function tagKindClass(kind) {
  if (!kind) return '';
  if (kind.includes('manual')) return ' kman';
  if (kind.includes('dir')) return ' kdir';
  return ' kpix';
}
function kindMark(kind) {
  if (!kind) return '';
  if (kind.includes('manual')) return '手';
  if (kind.includes('dir')) return '目';
  return 'P';
}
function kindLabel(kind) {
  return (kind || 'pixiv').split('/').map(k => ({
    pixiv: 'pixiv 作品标签', manual: '手动标记', dir: '目录标记', import: '导入'
  }[k] || k)).join(' + ');
}

/* ---------- 原图加载失败提示 ---------- */

function vMissHide() {
  const box = $('vMiss');
  if (box) box.hidden = true;
  const img = $('vImg');
  if (img) img.style.opacity = '';
}

/**
 * 原图读不到时，尽量说清楚是哪种情况。
 * <img> 的 error 事件不暴露 HTTP 状态，所以再问一次接口：
 *   /api/detail/{id} 里有 mounted 字段（服务端实时探测卷是否挂载）
 */
async function vMissShow(img, it) {
  img.style.opacity = '.08';
  const box = $('vMiss');
  const title = $('vMissTitle');
  const desc = $('vMissDesc');
  const btn = $('vMissRetry');
  if (!box) return;

  // 先给一个保守文案，避免接口也失败时空白
  title.textContent = '原图读不到';
  desc.textContent = '缩略图能显示是因为它存在内部存储；原图所在的存储可能没连上。';
  box.hidden = false;

  let d = null;
  try {
    const r = await fetch(`/api/detail/${it.id}`);
    if (r.ok) d = await r.json();
  } catch (_) { /* 网络异常就用上面的保守文案 */ }

  const mounted = d ? d.mounted !== false : (it.mounted !== false);
  const vol = (d && d.volume) || it.vol_label || '该存储';

  if (!mounted) {
    title.textContent = `「${vol}」未挂载`;
    desc.innerHTML = '';
    desc.appendChild(mkText(
      '这个卷所在的存储（通常是 SD 卡）现在没连上，缩略图存在内部存储所以还能看到，' +
      '但原图读不回来。插回卡后点「重试」，或稍等片刻再试。'));
  } else {
    title.textContent = '原图不在了';
    desc.innerHTML = '';
    desc.appendChild(mkText(
      '存储是连着的，但这个文件已经找不到（可能被删掉或改名了）。' +
      '跑一次索引（'));
    const c = document.createElement('code');
    c.textContent = 'index_lib.py';
    desc.appendChild(c);
    desc.appendChild(mkText('）会把失效记录清掉。'));
  }

  btn.onclick = async () => {
    btn.disabled = true;
    try {
      // 探一下卷是否回来了；服务端有 3 秒缓存，这里等一会儿再问
      await new Promise(r => setTimeout(r, 400));
      const r = await fetch(`/api/detail/${it.id}`, { cache: 'no-store' });
      if (r.ok) {
        const nd = await r.json();
        if (nd.mounted !== false) {
          vMissHide();
          img.onerror = () => vMissShow(img, it);
          img.src = `/img/${it.id}&r=${Date.now()}`;
          return;
        }
      }
      btn.textContent = '还没连上，再试一次';
      setTimeout(() => { btn.textContent = '重试'; }, 2000);
    } finally {
      btn.disabled = false;
    }
  };
}

function mkText(t) { return document.createTextNode(t); }

/* ---------- 侧栏：操作区 + 开关 ---------- */

/** 操作区：下载 / 新窗口打开 / 复制链接 */
function renderActions(it) {
  const box = $('vActions');
  box.innerHTML = '';

  const dl = el('a', null, '↓ 下载');
  dl.href = `/dl/${it.id}`;
  dl.setAttribute('download', it.name || '');
  box.appendChild(dl);

  const open = el('a', null, '↗ 新窗口');
  open.href = `/img/${it.id}`;
  open.target = '_blank'; open.rel = 'noopener';
  box.appendChild(open);

  const cp = el('button', null, '⧉ 复制链接');
  cp.onclick = async () => {
    const url = location.origin + `/img/${it.id}`;
    try {
      await navigator.clipboard.writeText(url);
      cp.textContent = '✓ 已复制';
      setTimeout(() => { cp.textContent = '⧉ 复制链接'; }, 1400);
    } catch {
      // 剪贴板不可用（非 https / 无权限）：退回选中提示
      cp.textContent = '复制失败';
      setTimeout(() => { cp.textContent = '⧉ 复制链接'; }, 1600);
    }
  };
  box.appendChild(cp);

  if (it.illust_id) {
    const px = el('a', null, 'P pixiv');
    px.href = 'https://www.pixiv.net/artworks/' + it.illust_id;
    px.target = '_blank'; px.rel = 'noopener';
    box.appendChild(px);
  }
}

/* 侧栏开合：状态记在 localStorage，窄屏默认收起 */
const SIDE_KEY = 'vside-open';
const SIDE_NARROW = 760;

function sideWanted() {
  const v = localStorage.getItem(SIDE_KEY);
  if (v === '1') return true;
  if (v === '0') return false;
  return window.innerWidth > SIDE_NARROW;   // 没存过：宽屏默认开，窄屏默认关
}

function sideSet(open, remember = true) {
  const viewer = $('viewer');
  if (!viewer) return;
  viewer.classList.toggle('side-off', !open);
  if (remember) localStorage.setItem(SIDE_KEY, open ? '1' : '0');
  // 窄屏才需要遮罩（侧栏盖住图片），宽屏不需要
  const narrow = window.innerWidth <= SIDE_NARROW;
  $('vSideMask').hidden = !(open && narrow);
}

function sideToggle() {
  sideSet($('viewer').classList.contains('side-off'));
}

/** 窗口尺寸变化时重新判断：从窄屏拖宽，若用户没手动设过就自动展开 */
function sideOnResize() {
  if (localStorage.getItem(SIDE_KEY) === null) {
    sideSet(window.innerWidth > SIDE_NARROW, false);
  } else {
    const narrow = window.innerWidth <= SIDE_NARROW;
    const open = !$('viewer').classList.contains('side-off');
    $('vSideMask').hidden = !(open && narrow);
  }
}

async function showViewer() {
  const it = vList[vIdx];
  if (!it) return;
  $('viewer').hidden = false;
  document.body.style.overflow = 'hidden';
  sideSet(sideWanted(), false);   // 每次打开按记住的状态恢复，不改写偏好

  const stage = $('vStage');
  const img = $('vImg');
  // 切换图片时重置缩放与手势状态
  Z.pts.clear();
  Z.moved = false;
  Z.lastTap = 0;
  zReset(false);

  // 先用数据库里的尺寸占位，避免加载时面板抖动
  if (it.width > 0 && it.height > 0) {
    img.style.aspectRatio = `${it.width} / ${it.height}`;
  } else {
    img.style.aspectRatio = '';
  }

  // 标题：图集内显示「图集名 · 第M/N张」，单图显示文件名
  if (vMode === 'series' && vList.length > 1) {
    const nm = vSeriesTitle || (it.name || '').replace(/[_-]\d{2,3}(\.[A-Za-z0-9]+)?$/, '');
    $('vTitle').textContent = `${nm} · ${vIdx + 1}/${vList.length}`;
  } else {
    $('vTitle').textContent = it.name;
  }
  // 原图加载失败要给出人能看懂的原因：
  // SD 卡被拔出时缩略图（存内部）照常显示，只有大图读不到，
  // 不给提示会让人以为图片坏了。
  vMissHide();
  img.onerror = null;
  img.onload = () => { vMissHide(); };
  img.onerror = () => vMissShow(img, it);
  img.src = `/img/${it.id}`;
  renderActions(it);

  // 上一张/下一张可用性：图集内部本地判断，边界看扁平序列还有没有相邻格子
  // 禁用状态跟着「方向」走而不跟「位置」走：开了翻页调换后，
  // 左键是下一张，那它该在末尾变灰，而不是在开头变灰。
  navSyncGlyph();
  navSyncDisabled();

  const meta = $('vMeta');
  meta.innerHTML = '';
  if (it.illust_id) {
    const a = el('a', null, 'pixiv #' + it.illust_id);
    a.href = 'https://www.pixiv.net/artworks/' + it.illust_id;
    a.target = '_blank'; a.rel = 'noopener';
    meta.appendChild(a);
  }
  if (it.user_name) {
    const sp = el('span', 't', '作者 ' + it.user_name);
    sp.onclick = () => { S.author = it.user_name; closeViewer(); refresh(); };
    meta.appendChild(sp);
  }
  // 本地完整性：collect/FANBOX 里带 pixiv ID 的图，有一部分只是付费内容的预览。
  // 不标出来会被误认为本地存的是完整 pixiv 作品。
  const REL = {
    preview:  ['预览图', 'kprev',
               'pixiv 上只有前几张，本地多出来的是 FANBOX 付费内容。标签取自该 pixiv 作品。'],
    partial:  ['下载不全', 'kpart', 'pixiv 页数比本地多，可能没下全。'],
    complete: ['完整', 'kfull', '本地张数与 pixiv 页数一致。'],
  };
  const rl = REL[it.relation];
  if (rl) {
    const sp = el('span', 'relchip ' + rl[1], rl[0]);
    sp.title = rl[2];
    meta.appendChild(sp);
  }
  const sn2 = it.series_n || it.series_visible;
  if (vMode === 'series' && vList.length > 1) {
    meta.appendChild(el('span', null, `图集 ${vIdx + 1}/${vList.length}`));
  } else if (sn2 > 1) {
    meta.appendChild(el('span', null, `图集 ${sn2} 张 · 第 ${(it.series_seq ?? 0) + 1} 张`));
  }
  if (it.width && it.height) {
    meta.appendChild(el('span', 'dim', `${it.width}×${it.height}`));
    const ar = it.height / it.width;
    if (ar > 3) meta.appendChild(el('span', 'dim', `长图 ${ar.toFixed(1)}:1`));
  }
  if (it.size) meta.appendChild(el('span', 'dim', (it.size / 1024 / 1024).toFixed(1) + ' MB'));
  // 目录路径："." 表示卷根目录，没有信息量，不显示（否则会多出一个孤零零的 "." chip）
  if (it.dir_path && it.dir_path !== '.' && it.dir_path !== '') {
    meta.appendChild(el('span', 'dim', it.dir_path));
  }

  // 同系列其他页
  const sib = $('vSiblings');
  sib.innerHTML = '';
  try {
    const d = await getJSON('/api/detail/' + it.id);
    const tagBox = $('vTags');
    tagBox.innerHTML = '';
    if (d && d.tags) {
      tagCnHarvest(d.tags);        // 查看器里见到的译名也存下来，供过滤 chip 复用
      for (const t of d.tags) {
        const hasCn = t.cn && t.cn !== t.name;
        const sp = el('span', 't' + tagKindClass(t.kind));
        sp.title = `${t.name}` + (hasCn ? `\n译名：${t.cn}` : '')
                 + `\n来源：${kindLabel(t.kind)}`;
        // 来源角标放最前
        sp.appendChild(el('i', 'k', kindMark(t.kind)));
        // 双语：有译名时中文在前、原文虚字在后；无译名只显示原名
        if (hasCn) {
          sp.appendChild(el('span', 'cn', t.cn));
          sp.appendChild(el('span', 'orig', t.name));
        } else {
          sp.appendChild(el('span', 'cn', t.name));
        }
        sp.onclick = () => { addTag(t.name); closeViewer(); };
        tagBox.appendChild(sp);
      }
    }
    // 目录元信息
    const dmBox = $('vDirmeta');
    const dmWrap = $('vDirmetaWrap');
    dmBox.innerHTML = '';
    if (d && d.dir_meta) {
      const dm = d.dir_meta;
      if (dm.name) dmBox.appendChild(el('span', null, '目录 ' + dm.name));
      if (dm.source) dmBox.appendChild(el('span', null, '来源 ' + dm.source));
      if (dm.note) dmBox.appendChild(el('span', null, dm.note));
    }
    dmWrap.hidden = !dmBox.children.length;
    // 缩略图条：图集模式下直接用 vList 渲染（不依赖 detail，避免两套数据源错位）
    const strip = (vMode === 'series' && vList.length > 1) ? vList
                : (d && d.siblings && d.siblings.length > 1 ? d.siblings : []);
    if (strip.length > 1) {
      for (let i = 0; i < strip.length; i++) {
        const sb = strip[i];
        const im = el('img');
        im.src = `/thumb/${sb.key}.jpg`;
        im.alt = sb.name || '';
        im.loading = 'lazy';
        if (sb.id === it.id) im.classList.add('on');
        im.onerror = () => { im.style.opacity = '.15'; };
        im.onclick = () => {
          // 图集内：条带顺序就是 vList 顺序
          if (vMode === 'series' && vList.length > 1) {
            vIdx = i; vFlatSeq = i;
            showViewer();
            return;
          }
          // 单图模式下详情接口给的 siblings（同一作品的其它张）：按 id 定位后走扁平导航
          if (sb.id === it.id) return;
          openViewer(sb);
        };
        sib.appendChild(im);
      }
    }
    $('vSibWrap').hidden = !sib.children.length;
  } catch { }
}

/* ================= 查看器缩放：双指无级缩放 + 单指拖拽 ================= */
const Z = {
  MIN: 1,          // 最小：适配屏幕
  MAX: 8,          // 最大 8 倍
  scale: 1,
  tx: 0,
  ty: 0,
  // 手势过程量
  pts: new Map(),  // 活跃指针 id -> {x,y}
  baseDist: 0,     // 双指起始间距
  baseScale: 1,
  baseTx: 0,
  baseTy: 0,
  baseCx: 0,
  baseCy: 0,
  panX: 0,         // 单指拖拽起点
  panY: 0,
  panTx: 0,
  panTy: 0,
  moved: false,    // 本次手势是否发生过位移（用于区分点击与拖拽）
  lastTap: 0,
};

function zApply(anim) {
  const img = $('vImg');
  if (!img) return;
  img.classList.toggle('anim', !!anim);
  img.style.transform =
    `translate(${Z.tx.toFixed(2)}px, ${Z.ty.toFixed(2)}px) scale(${Z.scale.toFixed(4)})`;
  zoomed = Z.scale > 1.001;
  $('vStage').classList.toggle('zoomed', zoomed);
}

/* 把平移限制在「图片边缘不越过容器」范围内 */
function zClamp() {
  const img = $('vImg');
  const stage = $('vStage');
  if (!img || !stage) return;
  const bw = img.offsetWidth;    // 布局尺寸（未缩放）
  const bh = img.offsetHeight;
  const sw = stage.clientWidth;
  const sh = stage.clientHeight;
  // 缩放后图片相对容器的溢出量（居中布局，两侧各溢出一半）
  const overX = Math.max(0, (bw * Z.scale - sw) / 2);
  const overY = Math.max(0, (bh * Z.scale - sh) / 2);
  Z.tx = Math.min(overX, Math.max(-overX, Z.tx));
  Z.ty = Math.min(overY, Math.max(-overY, Z.ty));
}

function zReset(anim) {
  Z.scale = 1;
  Z.tx = 0;
  Z.ty = 0;
  zApply(anim);
}

/* 以容器内某点为锚点缩放：锚点下的图像内容保持不动 */
function zScaleAt(nextScale, cx, cy, anim) {
  const s = Z.scale;
  const ns = Math.min(Z.MAX, Math.max(Z.MIN, nextScale));
  if (ns === s) return;
  const stage = $('vStage');
  const rect = stage.getBoundingClientRect();
  // 锚点相对容器中心
  const px = cx - (rect.left + rect.width / 2);
  const py = cy - (rect.top + rect.height / 2);
  // 缩放前该点的图像坐标 -> 缩放后保持在同一屏幕位置
  Z.tx = px - (px - Z.tx) * (ns / s);
  Z.ty = py - (py - Z.ty) * (ns / s);
  Z.scale = ns;
  if (ns <= Z.MIN * 1.001) { Z.scale = Z.MIN; Z.tx = 0; Z.ty = 0; }
  zClamp();
  zApply(anim);
}

function zDist() {
  const [a, b] = [...Z.pts.values()];
  return Math.hypot(a.x - b.x, a.y - b.y);
}

function zCenter() {
  const [a, b] = [...Z.pts.values()];
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
}

const vStageEl = $('vStage');
const vImgEl = $('vImg');

vStageEl.addEventListener('pointerdown', e => {
  if ($('viewer').hidden) return;
  // 只处理落在图片或舞台上的指针
  if (e.target !== vImgEl && e.target !== vStageEl) return;
  vStageEl.setPointerCapture?.(e.pointerId);
  Z.pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
  Z.moved = false;

  if (Z.pts.size === 1) {
    Z.panX = e.clientX; Z.panY = e.clientY;
    Z.panTx = Z.tx; Z.panTy = Z.ty;
    vImgEl.classList.add('grabbing');
  } else if (Z.pts.size === 2) {
    // 进入双指模式：记录基准
    Z.baseDist = zDist();
    Z.baseScale = Z.scale;
    Z.baseTx = Z.tx;
    Z.baseTy = Z.ty;
    const c = zCenter();
    Z.baseCx = c.x;
    Z.baseCy = c.y;
    vImgEl.classList.remove('grabbing');
  }
});

vStageEl.addEventListener('pointermove', e => {
  if (!Z.pts.has(e.pointerId)) return;
  Z.pts.set(e.pointerId, { x: e.clientX, y: e.clientY });

  if (Z.pts.size >= 2) {
    e.preventDefault();
    const d = zDist();
    if (Z.baseDist > 0) {
      const ratio = d / Z.baseDist;
      const target = Z.baseScale * ratio;
      const c = zCenter();
      const stage = vStageEl;
      const rect = stage.getBoundingClientRect();
      const ns = Math.min(Z.MAX, Math.max(Z.MIN, target));
      // 用「起始中点」相对容器中心的位置作锚点，再叠加中点的位移，
      // 这样双指边缩放边移动时，指下内容不会漂移。
      const px0 = Z.baseCx - (rect.left + rect.width / 2);
      const py0 = Z.baseCy - (rect.top + rect.height / 2);
      Z.scale = ns;
      Z.tx = px0 - (px0 - Z.baseTx) * (ns / Z.baseScale)
             + (c.x - Z.baseCx);
      Z.ty = py0 - (py0 - Z.baseTy) * (ns / Z.baseScale)
             + (c.y - Z.baseCy);
      zClamp();
      zApply(false);
    }
    if (Math.abs(d - Z.baseDist) > 4) Z.moved = true;
  } else if (Z.pts.size === 1 && Z.scale > 1.001) {
    // 单指拖拽（仅放大时）
    e.preventDefault();
    const dx = e.clientX - Z.panX;
    const dy = e.clientY - Z.panY;
    if (Math.abs(dx) > 4 || Math.abs(dy) > 4) Z.moved = true;
    Z.tx = Z.panTx + dx;
    Z.ty = Z.panTy + dy;
    zClamp();
    zApply(false);
  }
});

function zPointerEnd(e) {
  if (!Z.pts.has(e.pointerId)) return;
  const wasSingle = Z.pts.size === 1;
  const cancelled = e.type === 'pointercancel';
  Z.pts.delete(e.pointerId);
  vImgEl.classList.remove('grabbing');

  if (Z.pts.size === 1) {
    // 双指 -> 单指：把剩下的那根当新的拖拽起点，避免跳变
    const rest = [...Z.pts.values()][0];
    Z.panX = rest.x; Z.panY = rest.y;
    Z.panTx = Z.tx; Z.panTy = Z.ty;
  } else if (Z.pts.size === 0) {
    // 缩放回落到 1 附近则吸附复位
    if (Z.scale <= Z.MIN * 1.02) zReset(true);
    // 单指快速点击（没拖动、且不是被系统取消）-> 双击检测
    if (wasSingle && !Z.moved && !cancelled) {
      const now = Date.now();
      if (now - Z.lastTap < 300) {
        // 双击：在 1 倍与 2.5 倍之间切换
        if (Z.scale > 1.001) {
          zReset(true);
        } else {
          zScaleAt(2.5, e.clientX, e.clientY, true);
        }
        Z.lastTap = 0;
      } else {
        Z.lastTap = now;
      }
    } else {
      Z.lastTap = 0;
    }
  }
}
vStageEl.addEventListener('pointerup', zPointerEnd);
vStageEl.addEventListener('pointercancel', zPointerEnd);

/* 桌面端滚轮缩放 */
vStageEl.addEventListener('wheel', e => {
  if ($('viewer').hidden) return;
  if (e.target !== vImgEl && e.target !== vStageEl) return;
  e.preventDefault();
  const factor = Math.exp(-e.deltaY * 0.0015);
  zScaleAt(Z.scale * factor, e.clientX, e.clientY);
}, { passive: false });

/* 双击（鼠标）也走同一套 */
vStageEl.addEventListener('dblclick', e => {
  if ($('viewer').hidden) return;
  if (e.target !== vImgEl && e.target !== vStageEl) return;
  e.preventDefault();
  if (Z.scale > 1.001) zReset(true);
  else zScaleAt(2.5, e.clientX, e.clientY, true);
});

/* 禁用浏览器对舞台的默认手势/右键菜单/长按菜单 */
vStageEl.addEventListener('gesturestart', e => e.preventDefault());
vStageEl.addEventListener('gesturechange', e => e.preventDefault());
vStageEl.addEventListener('gestureend', e => e.preventDefault());
vStageEl.addEventListener('contextmenu', e => e.preventDefault());
vStageEl.addEventListener('dragstart', e => e.preventDefault());

/* ---------- 全面禁用浏览器强制缩放 ---------- */
// ① 多点触控的 touchmove 一律拦掉（避免浏览器拿去做页面缩放）
document.addEventListener('touchmove', e => {
  if (e.touches && e.touches.length > 1) e.preventDefault();
}, { passive: false });

// ② iOS Safari 的整页双指缩放
['gesturestart', 'gesturechange', 'gestureend'].forEach(t => {
  document.addEventListener(t, e => e.preventDefault(), { passive: false });
});

// ③ 双击缩放（300ms 内的第二次点击）
let _lastTouchEnd = 0;
document.addEventListener('touchend', e => {
  const now = Date.now();
  if (now - _lastTouchEnd <= 300) e.preventDefault();
  _lastTouchEnd = now;
}, { passive: false });

// ④ Ctrl+滚轮缩放（桌面浏览器）
document.addEventListener('wheel', e => {
  if (e.ctrlKey) e.preventDefault();
}, { passive: false });

// ⑤ 键盘 Ctrl +/- 缩放
document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && ['+', '-', '=', '0'].includes(e.key)) {
    e.preventDefault();
  }
});

/* 窗口尺寸变化时重新夹紧平移量 */
window.addEventListener('resize', () => { zClamp(); zApply(false); });
$('vImg').addEventListener('load', () => {
  // 图片真实尺寸已知后校正占位比例，防止极个别元数据不准
  const img = $('vImg');
  if (img.naturalWidth && img.naturalHeight) {
    img.style.aspectRatio = `${img.naturalWidth} / ${img.naturalHeight}`;
  }
});

function closeViewer() {
  Z.pts.clear();
  Z.moved = false;
  zReset(false);
  $('viewer').hidden = true;
  $('vImg').src = '';
  document.body.style.overflow = '';
}

/* 翻页：在扁平序列上线性前进/后退，跨越图集边界自然衔接 */
async function step(d) {
  // 图集内部还有下一页/上一页 -> 就地移动
  if (vMode === 'series' && vList.length > 1) {
    const n = vIdx + d;
    if (n >= 0 && n < vList.length) {
      vIdx = n;
      vFlatSeq = n;
      await showViewer();
      return;
    }
  }
  // 走到图集头尾（或本来就是单图）-> 移到扁平序列的相邻格子
  flatBuild();
  let fi = vFlatIdx + d;
  while (fi >= 0 && fi < flatList.length) {
    const node = flatList[fi];
    if (node.kind === 'single') {
      await gotoFlat(fi, 0);
      return;
    }
    // 图集：跳到它的首张（前进）或末张（后退）
    await flatFileAt(fi);
    const files = node.files || [];
    if (files.length) {
      await gotoFlat(fi, d > 0 ? 0 : files.length - 1);
      return;
    }
    fi += d;   // 空图集，继续找下一个
  }
  // 到头了：不动作
}
/* ---------- 翻页方向 ----------
   默认：左键 = 上一张(-1)，右键 = 下一张(+1)。
   开启「翻页调换」后：左键 = 下一张(+1)，右键 = 上一张(-1)。
   按钮只管位置（左/右），方向由这里统一解析 —— 手势、键盘、按钮
   都走同一份映射，避免以后改一处漏三处。
*/
const NAV_SWAP_KEY = 'nav-swap';

function navSwapped() {
  return !!S.swapNav;
}

/** 左/右按钮对应的步进方向：-1 上一张，+1 下一张 */
function navDirOf(side) {          // side: 'left' | 'right'
  const base = side === 'left' ? -1 : 1;
  return navSwapped() ? -base : base;
}

/** 把按钮的可用性同步到方向（禁用状态跟着方向走，不跟着位置走） */
function navSyncDisabled() {
  const firstBlocked = vAtFirst();
  const lastBlocked = vAtLast();
  $('vPrev').disabled = navDirOf('left') < 0 ? firstBlocked : lastBlocked;
  $('vNext').disabled = navDirOf('right') < 0 ? firstBlocked : lastBlocked;
}

/** 箭头字形跟着方向走：左键是「下一张」就画 ›，是「上一张」就画 ‹ */
function navSyncGlyph() {
  const g = { 1: '›', '-1': '‹' };
  const pl = $('vPrevGlyph'), pn = $('vNextGlyph');
  if (pl) pl.textContent = g[navDirOf('left')];
  if (pn) pn.textContent = g[navDirOf('right')];
}

/** 当前是否已在序列最前 / 最后（含图集内部边界） */
function vAtFirst() {
  const atFirstOfSeries = (vMode !== 'series') || vIdx <= 0;
  flatBuild();
  return atFirstOfSeries && vFlatIdx <= 0;
}

function vAtLast() {
  const atLastOfSeries = (vMode !== 'series') || vIdx >= vList.length - 1;
  flatBuild();
  return atLastOfSeries && vFlatIdx >= flatList.length - 1;
}

/** 调换开关落库到 localStorage，刷新后保持 */
function navApplyPref() {
  const on = localStorage.getItem(NAV_SWAP_KEY) === '1';
  S.swapNav = on;
  const box = $('swapNav');
  if (box) box.checked = on;
  navSyncGlyph();
  navSyncDisabled();
}

/* 翻页调换开关：纯前端偏好，不触发重新加载列表 */
$('swapNav').onchange = e => {
  S.swapNav = e.target.checked;
  localStorage.setItem(NAV_SWAP_KEY, S.swapNav ? '1' : '0');
  navSyncGlyph();
  navSyncDisabled();
};

$('vClose').onclick = closeViewer;
$('vPrev').onclick = () => step(navDirOf('left'));
$('vNext').onclick = () => step(navDirOf('right'));
/* 信息侧栏开合 */
$('vInfoBtn').onclick = sideToggle;
$('vSideClose').onclick = () => sideSet(false);
$('vSideMask').onclick = () => sideSet(false);
window.addEventListener('resize', () => {
  if (!$('viewer').hidden) sideOnResize();
});
/* 点空白关闭：放大后单指拖拽/双击不能误关 */
$('viewer').onclick = e => {
  if (e.target.id !== 'viewer' && e.target.id !== 'vStage') return;
  if (Z.moved) { Z.moved = false; return; }   // 刚拖过，不算点击
  if (Z.scale > 1.001) return;                 // 放大状态点空白不关闭
  closeViewer();
};
document.addEventListener('keydown', e => {
  if ($('viewer').hidden) return;
  // 侧栏开着时，Esc 先收侧栏，再按一次才关查看器
  if (e.key === 'Escape') {
    if (!$('viewer').classList.contains('side-off') &&
        window.innerWidth <= SIDE_NARROW) {
      sideSet(false);
      return;
    }
    closeViewer();
    return;
  }
  if (e.key === 'i' || e.key === 'I') { sideToggle(); return; }
  // 方向键跟着屏幕上的左右按钮走：开了翻页调换后，← 就是下一张
  if (e.key === 'ArrowLeft') step(navDirOf('left'));
  if (e.key === 'ArrowRight') step(navDirOf('right'));
});

/* ---------- 清单报告 ---------- */
async function openReport() {
  const modal = $('reportModal');
  const body = $('reportBody');
  modal.hidden = false;
  body.innerHTML = '<div style="color:var(--fg3)">加载中…</div>';
  try {
    const d = await getJSON('/api/report');
    body.innerHTML = '';
    const tabs = el('div', 'repacts');
    const mkTab = (txt, fn) => {
      const b = el('button', 'iconbtn', txt);
      b.onclick = fn; tabs.appendChild(b);
    };
    mkTab('已删除作品', () => renderDeleted(body, d.deleted));
    mkTab('重复图片', () => renderDup(body, d.dup));
    if (d.deleted) {
      const a = el('a', 'iconbtn', '下载删除清单');
      a.href = '/report/deleted'; tabs.appendChild(a);
    }
    if (d.dup) {
      const a = el('a', 'iconbtn', '下载重复清单');
      a.href = '/report/dup'; tabs.appendChild(a);
    }
    body.appendChild(tabs);
    $('reportTitle').textContent = '清单';
    // 默认展示已删除
    if (d.deleted) renderDeleted(body, d.deleted);
    else if (d.dup) renderDup(body, d.dup);
    else body.appendChild(el('div', null, '还没有生成清单，跑一下 scripts/report.py'));
  } catch (e) {
    body.textContent = '加载失败: ' + e.message;
  }
}

function repStat(host, items) {
  const box = el('div', 'repstat');
  for (const [v, k] of items) {
    const d = el('div');
    d.appendChild(el('b', null, v));
    d.appendChild(el('span', null, k));
    box.appendChild(d);
  }
  host.appendChild(box);
}

function renderDeleted(host, r) {
  // 清掉上一次的内容（保留 tabs）
  [...host.children].forEach(c => { if (!c.classList.contains('repacts')) c.remove(); });
  $('reportTitle').textContent = '已删除作品清单';
  if (!r) { host.appendChild(el('div', null, '未生成')); return; }
  repStat(host, [
    [r.deleted_ids.length.toLocaleString(), '已删除作品'],
    [r.affected_files.toLocaleString(), '受影响文件'],
    [(r.affected_bytes / 1024 / 1024 / 1024).toFixed(2) + ' GB', '占用空间'],
  ]);
  const note = el('div', null, '这些作品已被作者删除，无法获取标签；图片仍在本地，可正常浏览。');
  note.style.cssText = 'color:var(--fg3);font-size:12px;margin-bottom:12px';
  host.appendChild(note);
  for (const g of r.groups) {
    const det = document.createElement('details');
    det.className = 'repgroup';
    const sum = document.createElement('summary');
    sum.appendChild(el('span', null, '#' + g.illust_id));
    sum.appendChild(el('span', null, g.count + ' 个文件'));
    det.appendChild(sum);
    const fl = el('div', 'files');
    for (const f of g.files) {
      const a = el('a', '', `${f.volume}/${f.rel}`);
      a.href = `/img/${f.id}`; a.target = '_blank';
      fl.appendChild(a);
    }
    det.appendChild(fl);
    host.appendChild(det);
  }
}

function renderDup(host, r) {
  [...host.children].forEach(c => { if (!c.classList.contains('repacts')) c.remove(); });
  $('reportTitle').textContent = '哈希重复图片清单';
  if (!r) { host.appendChild(el('div', null, '未生成')); return; }
  repStat(host, [
    [r.total_files.toLocaleString(), '可见文件'],
    [r.unique_content.toLocaleString(), '唯一内容'],
    [r.dup_groups.toLocaleString(), '重复组'],
    [(r.reclaimable_bytes / 1024 / 1024).toFixed(1) + ' MB', '可回收'],
  ]);
  const note = el('div', null, '同一内容以不同文件名存在多份。绿色建议保留，橙色可删。');
  note.style.cssText = 'color:var(--fg3);font-size:12px;margin-bottom:12px';
  host.appendChild(note);
  for (let i = 0; i < r.groups.length; i++) {
    const g = r.groups[i];
    const det = document.createElement('details');
    det.className = 'repgroup';
    const sum = document.createElement('summary');
    sum.appendChild(el('span', null, `组 ${i + 1}`));
    sum.appendChild(el('span', null, `${g.count} 份 × ${(g.size / 1024).toFixed(0)} KB`));
    det.appendChild(sum);
    const fl = el('div', 'files');
    g.files.forEach((f, j) => {
      const a = el('a', j === 0 ? 'keep' : 'del',
                   (j === 0 ? '✓ ' : '✗ ') + `${f.volume}/${f.rel}`);
      a.href = `/img/${f.id}`; a.target = '_blank';
      a.title = j === 0 ? '建议保留' : '可删除';
      fl.appendChild(a);
    });
    det.appendChild(fl);
    host.appendChild(det);
  }
}

$('reportBtn').onclick = openReport;
$('reportClose').onclick = () => { $('reportModal').hidden = true; };
$('reportModal').onclick = e => { if (e.target.id === 'reportModal') $('reportModal').hidden = true; };

/* ---------- 启动 ---------- */
(async function init() {
  $('pageSize').value = String(S.size);
  navApplyPref();          // 翻页调换偏好要在首屏渲染前就位
  await loadFacets();
  await loadPage(true);
  fillViewport();
})();
