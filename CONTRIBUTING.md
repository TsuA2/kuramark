# 开发笔记

这个仓库没有外部贡献者。这份文档不是「欢迎参与」的招募说明，
而是给**未来的自己和执行改动的助手**看的约束清单 ——
记的是那些不写下来就会重复踩的坑。

GitHub 会自动把 `CONTRIBUTING.md` 识别为贡献指南，
沿用这个文件名只是因为它是约定位置，不代表这里有社区在协作。

## 环境

Python 3.8+。缩略图生成依赖 Pillow：

```bash
pip install Pillow
```

无构建步骤，重启 `bash start.sh` 即生效。

## 改完怎么验

准备一个测试目录（内含若干图片及一个 `GALLERY_MARK`），从零跑完整链路：

```bash
cp gallery.conf.example gallery.conf   # [scan] roots 指向测试目录
bash mark.sh /path/to/testdir

python3 scripts/tagdict.py restore
python3 scripts/index_lib.py
python3 scripts/import_translations.py
python3 scripts/make_thumbs.py
bash start.sh
```

检查项：列表渲染、标签筛选、缩略图、原图查看。

改动涉及数据库结构时，先删掉 `media.db` 再跑一遍 ——
否则旧库能跑、新库缺表的问题发现不了。

## 设计约束

以下每一条都对应一个曾真实发生的问题，不是风格偏好。

**路径走配置。** 从 `scripts/config.py` 的 `CFG` 取值，不写字面量路径 ——
换机器只改 `gallery.conf` 一处。

**建表统一进 `init_db()`。** 新增表必须加进 `scripts/index_lib.py` 的 `init_db()`；
散落在独立脚本里建表会导致 `index_lib.py` 跑完后接口报 `no such table`。
（`illust_local` 和 `tag_trans` 都犯过这个错，后者让整个列表接口返回 500。）

**写入前先读。** `GALLERY_MARK` 同时是元数据载体（`tags` / `source` / `note`），
写入时应先读出原有内容、只改目标字段。整文件覆盖会静默删掉用户手写的标签。

**失败要有原因。** 依赖缺失、格式不支持这类常见问题，必须在报错里说清楚缺什么、
怎么补。只打印 `fail=82` 而不说原因，等于没报错。

**退出码要正确。** `main()` 的返回值必须传给 `sys.exit`，否则出错也返回 0，
调用方无从判断。

**禁用浏览器缩放是刻意的。** 查看器自行接管双指手势，
放开浏览器缩放会与手势处理冲突。

**跨平台但只保证 Android/Linux。** `fcntl`、`os.fork`、`/proc` 这类
POSIX 专有依赖应做可选导入或按平台跳过 —— 顶层直接 `import fcntl`
在 Windows 上会 ImportError。shell 脚本同理，`ps -eo` 在 macOS/BSD 上不可用。

**私有数据不入库。** `.gitignore` 已排除 `media.db` / `tags.db` / `thumbs/` /
`downloads/` / `data/manual_illust.json` / `gallery.conf`。

## 提交前自检

```bash
for f in scripts/*.py; do python3 -m py_compile "$f" || echo "FAIL $f"; done
for f in *.sh; do bash -n "$f" || echo "FAIL $f"; done
git status --short
```

## 目录

```
scripts/    后端与工具脚本
web/        前端（原生 JS，无构建）
data/       词典压缩包与数据模板
```

各脚本职责见 README 的「架构」一节。
