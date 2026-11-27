# 第三方声明

本项目代码以 MIT 许可发布（见 [LICENSE](LICENSE)）。
以下第三方资源由本项目引用或附带，各自遵循其原始许可。

## 1. 标签翻译词典

**文件**：`data/tag_zh.tsv.xz`（压缩文本，约 1.7 MB）

**来源**：[ffdkj/Pixiv_Tag-Chinese-English-Translation-Table](https://github.com/ffdkj/Pixiv_Tag-Chinese-English-Translation-Table)

**许可**：MIT

**说明**：pixiv 标签的日中英对照表，约 17 万条，上游基于 pixiv 官方 wiki 词条整理。
本项目把它转成 TSV 并用 xz 压缩，以便随仓库分发。

**你完全可以不带它**：删掉这个文件即可。功能不受影响，
只是标签译名覆盖率会从约 90% 降到「已经是中文的标签自翻译」那一档。
需要时用 `python3 scripts/fetch_tag_dict.py` 重新下载。

```
MIT License

Copyright (c) ffdkj/Pixiv_Tag-Chinese-English-Translation-Table contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 2. pixiv App API 客户端标识

`scripts/pixiv_author_dl.py` 里的 `CLIENT_ID` / `CLIENT_SECRET` 是 pixiv 官方
iOS 客户端的 OAuth 标识，公开在众多开源项目中，**不是任何个人账号的凭据**。
它们用于让脚本以 App 身份请求公开作品数据。

这两个值可以用环境变量 `PIXIV_CLIENT_ID` / `PIXIV_CLIENT_SECRET` 覆盖。

本项目与 pixiv 官方无关联。使用本项目访问第三方服务时，请自行遵守其服务条款。

## 3. 图片反向代理

`scripts/netdetect.py` 与 `scripts/pixiv_author_dl.py` 里列出的第三方图片反代站
（`i.pixiv.re` / `i.pixiv.cat` / `i.pixiv.nl` 等）由各自运营者提供，与本项目无关。
本项目只是按运行时测速结果排列候选源，不保证任何一方的可用性或合法性。
