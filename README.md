# kuramark

**蔵 (kura) + mark** —— 收藏 + 标记。

本地图片库浏览器。扫描磁盘上的图片目录，建立标签 / 作者 / 目录 / 卷的索引，
在浏览器里按标签筛选、全文搜索、瀑布流浏览、图集连续翻页。

纯 Python 标准库 + 原生前端，**没有第三方依赖，没有构建步骤**。
唯一可选依赖是 Pillow（生成缩略图时用）。

## 平台支持

主要面向 **Android / Linux** 开发与使用，Windows 与 macOS 未经实机验证。

| 平台 | 状态 | 说明 |
|---|---|---|
| Android (Termux) | 主要目标 | 扫描 SD 卡、局域网访问、后台保活都按这个场景设计 |
| Linux | 可用 | 与 Android 同为 POSIX，路径与网络接口逻辑相同 |
| macOS | 预期可用，未验证 | `ps` 语法已做兼容，网络枚举走 POSIX 路径 |
| Windows | 可运行，功能受限 | 见下 |

Windows 上的具体差异：

- **局域网地址枚举会退化。** Windows 没有 `fcntl`，`getifaddrs` / `ifconfig`
  也不可用，只剩 UDP 探测这一条兜底 —— 能拿到默认出口那一个地址，
  不一定是你想让手机访问的那个。启动时若提示「没有检测到局域网地址」属正常。
- **shell 脚本需要 Git Bash 或 WSL。** `start.sh` / `stop.sh` 等是 bash 脚本。
  直接用 `python3 scripts/server.py` 启动则不需要。
- **路径分隔符**已经全部走 `os.path`，`GALLERY_MARK` 的发现逻辑不区分平台。

如果你在 Windows 上跑通并发现了本文未记录的问题，可以开个 issue 记下来。

```
图片目录（你自己整理好的）  →  索引库 media.db  →  浏览器
        ↑                          ↑
   GALLERY_MARK 标记          tags.db（pixiv 元数据，可选）
```

## 特性

- **按标签筛选**：pixiv 作品标签、手动标签、目录级标签三种来源，可混用、可排除
- **标签翻译**：日文/英文标签显示中文译名，原文以虚字并列，不改动原始数据
- **图集聚合**：文件名前缀相同、仅尾部序号不同的图片自动归为一个图集，翻页时单图与图集无缝衔接
- **查看器**：双指无级缩放（1–8×）、拖拽、键盘翻页、可开关的信息侧栏
- **内容哈希**：缩略图与标签绑定内容哈希，同一张图的多份拷贝共用一份缩略图和标签；改名、移动、换挂载点都不会失联
- **卷感知**：路径存「卷标识 + 相对路径」，SD 卡换挂载点不失效；卡拔掉时缩略图照常显示并明确提示原图不可读
- **增量扫描**：只读文件元数据，不读图片内容；上万文件几十秒
- **局域网访问**：启动时动态枚举本机地址，手机当图库服务器，同 WiFi 下其它设备直接浏览

## 快速开始

> 没写过代码、没用过命令行？看 [零基础使用指南](GETTING-STARTED.md)，那篇假定你从没接触过终端。

```bash
git clone https://github.com/TsuA2/kuramark.git && cd kuramark

# 1. 配置（可省略，缺省值同样能跑）
cp gallery.conf.example gallery.conf
$EDITOR gallery.conf          # 改 [scan] roots 为你的图片目录所在位置

# 2. 标记要纳入的目录
bash mark.sh /path/to/your/pictures

# 3. 建索引
python3 scripts/index_lib.py

# 4. 生成缩略图（需要 Pillow：pip install Pillow）
python3 scripts/make_thumbs.py

# 5. 启动
bash start.sh
```

然后浏览器打开 `http://127.0.0.1:8080`。

`web/` 是纯静态前端，页面数据全部来自 `server.py` 的 `/api/*`、`/thumb/*`、`/img/*`；
没有后端就没有内容。`start.sh` 负责起后端，端口被占时自动顺延（默认试 20 个），
实际端口写入 `.server-port`。起始端口可用 `PORT=9000 bash start.sh` 指定。

## 目录标记：哪些目录会被扫描

扫描**不看你放在哪儿**，只看目录里有没有标记文件：

| 标记文件 | 语义 |
|---|---|
| `GALLERY_MARK` 或 `.gallerymark` | 纳入这个目录（**不含**子目录，子目录想纳入要自己再放一个） |
| `.nomedia` | 递归排除，优先级最高 |

没有标记的目录一律不扫。所以扫描根可以给得很宽（比如整个内部存储），
而只索引你真正想看的那些目录。

```bash
bash mark.sh /path/to/dir              # 标记
bash mark.sh /path/to/dir "显示名称"    # 标记并给个名字
python3 scripts/discover.py list       # 看当前标记了哪些
python3 scripts/discover.py unmark /path/to/dir   # 撤销
```

## `GALLERY_MARK` 也是元数据载体

标记文件里可以写这个目录的显示名、来源、标签、备注。信息跟着文件夹走 ——
整个目录拷到别的设备、发给别人，元数据都还在，不依赖本机的索引库。

两种格式都支持，自动识别：

```
# 简单 key=value（手写友好）
name=某个合集
source=manual
tags=初音ミク, VOCALOID, 白发
note=2024 年收的一批
locked=1
```

```json
{
  "name": "某个合集",
  "source": "manual",
  "tags": ["初音ミク", "VOCALOID"],
  "note": "...",
  "locked": 1
}
```

| 字段 | 说明 |
|---|---|
| `name` | 显示名 |
| `source` | 来源标记，自由字符串（`pixiv` / `twitter` / `manual` / …） |
| `tags` | 目录级标签，会铺到该目录下所有文件 |
| `note` | 备注 |
| `locked` | `1` = 不允许脚本回写（保护手工编辑） |

## 标签从哪里来

三条来源，界面上用颜色和角标区分：

| 来源 | 数据表 | 怎么产生 |
|---|---|---|
| pixiv 作品标签 | `file_tag` ← `illust_tag` | `fetch_pixiv_tags.py` 抓取后由 `index_lib.py` 导入 |
| 手动标签 | `file_tag_manual` | 直接写库，或工具脚本写入 |
| 目录标签 | `file_tag_dir` ← `GALLERY_MARK` 的 `tags` | `index_lib.py` 扫描时铺开 |

文件名里的 pixiv 作品 ID 会被自动解析（`作者名_123456789_00.jpg` 这种格式），
从而把作品标签挂到文件上。文件名不规范也没关系，仍然能靠目录标签和手动标签组织。

内容的哈希合并是额外一层：同一张图存在多份时，各份共享标签并集 ——
文件名丢了 pixiv ID 也能通过同内容的兄弟文件拿回标签。

## pixiv 元数据（可选）

要让「标签」真正有用，需要 pixiv 的作品元数据（标题、作者、标签）。

```bash
# 扫描已标记目录，提取文件名里的作品 ID，抓取元数据到 tags.db
python3 scripts/fetch_pixiv_tags.py
```

这一步需要能访问 pixiv 的 API。取图有多个第三方反代可用（见 `scripts/netdetect.py`），
但**元数据接口只能走官方域名**，被阻断时需要自备代理：

```bash
export https_proxy=http://127.0.0.1:7890
python3 scripts/fetch_pixiv_tags.py
```

抓不到也不影响浏览 —— 只是标签少一部分。跳过这一步，你仍然可以用目录标签和手动标签组织图片。

### 关于 pixiv token

全部作品都是 R-18 的作者，未登录的网页接口会**直接返回空列表**（不是把 R-18 标成普通作品），
所以这类作者必须走 App API。需要自备一个 refresh_token：

```bash
export PIXIV_TOKEN=<你的 refresh_token>
python3 scripts/pixiv_author_dl.py <uid>
```

本仓库**不包含任何凭据**，也不提供获取 token 的工具。
普通作者不需要 token，网页接口就够。

### 按作者批量下载（可选）

```bash
python3 scripts/pixiv_author_dl.py <uid>              # 或主页 URL
python3 scripts/pixiv_author_dl.py <uid> --dry-run    # 只看要下多少
python3 scripts/pixiv_author_dl.py <uid> --limit 5
python3 scripts/pixiv_author_dl.py <uid> --proxy 127.0.0.1:7890 --workers 3
```

下载器会测速排序候选源（反代优先、原站兜底），按「作者名_作品ID_序号」落盘，
并支持断点续传、作者改名自动跟随、作品级排除清单。

## 标签翻译

标签译名来自社区维护的 [pixiv 标签中英对照表](https://github.com/ffdkj/Pixiv_Tag-Chinese-English-Translation-Table)（约 17 万条）。

仓库只带**压缩后的文本版**（`data/tag_zh.tsv.xz`，1.7MB），不带 16MB 的 sqlite 原件。
首次使用时把它解出来：

```bash
python3 scripts/tagdict.py restore    # data/tag_zh.tsv.xz -> work/tag_zh.sqlite
```

想更新到上游最新版：

```bash
python3 scripts/fetch_tag_dict.py     # 重新下载并整理成 work/tag_zh.sqlite
python3 scripts/tagdict.py export     # 再打包回 data/tag_zh.tsv.xz
```

之后 `import_translations.py` 会自动用它。没有词典时翻译会退化成
「已经是中文的标签自翻译」，覆盖率明显下降，但功能不中断。

翻译流程还包含**同义标签归一**（多种语言写法合并到规范名），
别名表在 `scripts/import_translations.py` 顶部的 `ALIAS` 常量里，可以自己加。

## 完整重建流程

`media.db` 是纯产物，随时可删可重建：

```bash
python3 scripts/tagdict.py restore       # ① 解出翻译词典（仓库自带压缩包）
python3 scripts/index_lib.py             # ② 扫标记目录 + 从 tags.db 导入
python3 scripts/import_translations.py   # ③ 标签翻译 + 同义归一
python3 scripts/build_series.py          # ④ 图集聚合
python3 scripts/import_manual_illust.py  # ⑤ 补回 tags.db 里没有的作品（可选）
python3 scripts/make_thumbs.py           # ⑥ 缩略图（最慢的一步）
bash start.sh
```

增量刷新（日常用这个）：

```bash
bash refresh.sh
```

### 改代码后怎么验

改动涉及数据库结构时，先删掉 `media.db` 再从零跑一遍 —— 否则旧库能跑、
新建库缺表的问题发现不了。

```bash
rm -f media.db
python3 scripts/tagdict.py restore
python3 scripts/index_lib.py
python3 scripts/import_translations.py
python3 scripts/make_thumbs.py
bash start.sh
```

检查列表渲染、标签筛选、缩略图、原图查看四项。提交前：

```bash
for f in scripts/*.py; do python3 -m py_compile "$f" || echo "FAIL $f"; done
for f in *.sh; do bash -n "$f" || echo "FAIL $f"; done
```

## 配置

路径、端口、凭据集中在 `gallery.conf`（参考 `gallery.conf.example`）。
优先级：**环境变量 > gallery.conf > 代码默认值**。

```bash
python3 scripts/config.py           # 打印当前生效配置
python3 scripts/config.py --init    # 生成 gallery.conf
```

常用环境变量：`PORT`、`HOST`、`GALLERY_SCAN_ROOTS`、`MEDIA_DB`、`TAGS_DB`、
`MEDIA_THUMBS`、`PIXIV_TOKEN`、`PIXIV_COOKIE`、`PYTHON`。

## 架构

```
scripts/
  config.py              集中配置（唯一的路径来源）
  server.py              HTTP 服务：REST API + 静态文件 + Range 原图
  index_lib.py           索引器：扫描、解析作品 ID、建库、导入标签
  discover.py            标记文件发现
  metadata.py            GALLERY_MARK 读写
  make_thumbs.py         缩略图批量生成
  build_series.py        图集聚合
  import_translations.py 标签翻译 + 同义归一
  tagdict.py             翻译词典的打包 / 还原
  fetch_tag_dict.py      翻译词典下载
  netdetect.py           图片源探测（官方 / 第三方反代）
  fetch_pixiv_tags.py    pixiv 元数据抓取
  pixiv_author_dl.py     作者作品批量下载
  lanip.py               局域网地址枚举
  rename_files.py        文件名规范化
  report.py              清单报告（已删除作品 / 重复图片）
  set_dir_author.py      按目录批量指定作者
web/                     前端（原生 JS，无构建）
```

### 关键设计

**路径存「卷 + 相对路径」。** 直接存绝对路径的话，SD 卡换挂载点、换 UUID，
整库文件全部失效。所以拆成卷标识和相对路径两段。

**缩略图 key = 内容哈希（blake2b-128）。** 改名、移动、换卷都不影响。
同一张图的多份拷贝共用一张缩略图，只解码一次。

**Range 请求。** 原图动辄几 MB，手机上整包下载体验很差。
支持 Range 后，浏览器只取需要的部分。

**实时卷探测。** 索引库里的「已挂载」是上次扫描的快照，卡拔掉后不会自动变。
所以请求时实时 `os.path.isdir`（带 3 秒缓存），比库里的标记更可信。

**前端禁用浏览器缩放。** 查看器自己接管手势，否则双指缩放会和浏览器页面缩放打架。

### 数据库结构

`media.db` 主要表：

| 表 | 用途 |
|---|---|
| `volume` | 存储卷（内部存储 / SD 卡 / 任意目录） |
| `file` | 图片文件；`uuid + rel_path` 唯一 |
| `illust` / `tag` / `illust_tag` | pixiv 作品元数据（从 `tags.db` 导入） |
| `file_tag` | 文件 ← 作品标签（含同哈希兄弟的并集） |
| `file_tag_manual` / `file_tag_dir` | 手动标签 / 目录标签 |
| `tag_alias` / `tag_trans` | 同义归一 / 中文译名 |
| `artist` | 作者聚合（加速按作者筛选） |
| `file_author` | 人工指定作者（作品已删除或本地图集时用） |
| `series` / `file_series` | 图集聚合 |
| `dir_meta` | 目录元数据（从 `GALLERY_MARK` 读取） |
| `illust_local` | 本地完整性 / 预览关系 |

### API

| 端点 | 说明 |
|---|---|
| `GET /api/files` | 列表，支持 `q` `tag` `x` `author` `dir` `volume` `illust` `ar` `has_tags` `series` `tagkind` `collapse` `sort` `page` `size` |
| `GET /api/facets` | 侧栏聚合（标签 / 作者 / 目录 / 图集 / 卷 / 统计） |
| `GET /api/suggest?q=` | 搜索补全 |
| `GET /api/tags` | 标签列表 |
| `GET /api/detail/<id>` | 单个文件详情（标签、目录元数据、同系列） |
| `GET /api/series/<id>` | 图集全部文件 |
| `GET /api/report` | 清单报告 JSON |
| `GET /api/net` | 网络源状态 |
| `GET /thumb/<key>.jpg` | 缩略图 |
| `GET /img/<id>` | 原图（支持 Range） |
| `GET /dl/<id>` | 原图下载（带 Content-Disposition） |

## 已知限制

- **缩略图生成需要 Pillow。** 没装的话 `make_thumbs.py` 会全部失败，网格里只有占位。
- **`tags.jsonl` 不会自动入库。** `fetch_pixiv_tags.py` 写的是 JSONL，
  需要再走一次 `import` 流程（见脚本内注释）。
- **图集靠文件名前缀识别。** 命名完全不规律的目录聚合不出来，但不影响单独浏览。
- **单进程、单机。** 没有用户系统，没有权限控制 —— 设计前提是「自己家里局域网用的工具」。
  放到公网上需要自己加一层反向代理和认证。

## 数据与许可

- 本仓库**不含任何图片**，也不含任何人的图库索引、标签库、作品清单。
  这些都在 `.gitignore` 里，由使用者自己生成。
- 使用者自己的图库数据（`media.db` / `tags.db` / `thumbs/` / `downloads/`）
  默认不入库。想连 `tags.db` 一起备份，把 `.gitignore` 里对应两行注释掉。
- 代码以 MIT 许可发布，见 [LICENSE](LICENSE)。
- 标签翻译词典来自 [ffdkj/Pixiv_Tag-Chinese-English-Translation-Table](https://github.com/ffdkj/Pixiv_Tag-Chinese-English-Translation-Table)（同样是 MIT）。
  它以压缩文本形式随仓库分发（`data/tag_zh.tsv.xz`，1.7MB），删掉不影响功能，详见
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

第三方服务（pixiv 官方接口、各图片反代站）各有自己的服务条款，
使用本项目访问它们时请自行遵守。

## 文档

| 文档 | 面向 |
|---|---|
| [README.md](README.md) | 技术读者：完整功能、架构、API、开发约束 |
| [GETTING-STARTED.md](GETTING-STARTED.md) | 零基础：手把手走完第一次使用 |
