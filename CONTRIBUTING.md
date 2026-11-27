# 参与开发

## 环境

只需要 Python 3.8+。生成缩略图要 Pillow：

```bash
pip install Pillow
```

没有构建步骤，改完直接重启 `bash start.sh` 就能看到效果。

## 本地验证

改完之后，从零跑一遍确认没坏：

```bash
cp gallery.conf.example gallery.conf
# 改 [scan] roots 指向一个测试目录，随便放几张图进去，再放个 GALLERY_MARK
bash mark.sh /path/to/testdir

python3 scripts/tagdict.py restore
python3 scripts/index_lib.py
python3 scripts/import_translations.py
python3 scripts/make_thumbs.py
bash start.sh
```

然后打开页面，确认：列表能出来、标签能筛选、缩略图能显示、点开能看原图。

## 改代码时注意

**路径一律走配置。** 从 `scripts/config.py` 的 `CFG` 拿，不要在脚本里写字面量路径。
换机器只需要改 `gallery.conf` 一个文件。

**建表要进 `init_db()`。** 新增的表必须加进 `scripts/index_lib.py` 的 `init_db()`。
只在某个独立脚本里建表的话，跑完 `index_lib.py` 直接进界面会报 `no such table`。

**不要覆盖用户数据。** `GALLERY_MARK` 不只是标记文件，还是元数据载体
（`tags` / `source` / `note` 都在里面）。写它之前先读出来，只改要改的字段。

**别把私有数据提交上去。** `.gitignore` 挡住了 `media.db` / `tags.db` /
`thumbs/` / `downloads/` / `data/manual_illust.json` / `gallery.conf`。
提交前 `git status` 过一眼。

**前后端禁用浏览器缩放是故意的。** 查看器自己接管双指手势，
浏览器缩放会和它打架。别「顺手」把那段删掉。

**跨平台。** 主目标是 Android / Linux。改动里出现 `fcntl`、`os.fork`、`/proc`
这类 POSIX 专有东西时，要么做成可选导入，要么显式判断平台后跳过 ——
不要在模块顶层直接 `import fcntl`，Windows 上会直接 ImportError。
shell 脚本同理，`ps -eo` 这类 GNU 语法在 macOS/BSD 上不认。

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
