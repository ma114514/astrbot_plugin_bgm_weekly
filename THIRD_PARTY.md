# 上游代码与字体

本插件是精简后的独立衍生作品，整体按 **AGPL-3.0-or-later** 分发。所有实现源码随安装包提供。

## NoFizz / astrbot_plugin_bangumi_calendar

- 仓库：https://github.com/NoFizz/astrbot_plugin_bangumi_calendar
- 固定提交：`eba34b4fbcb0cddcaa876d6d272fbd7b33919f2c`
- 原始文件：`service.py`；Copyright 2026 NoFizz；AGPL-3.0-or-later。
- 复用日历请求的连接复用、重试、受限并发下载及封面原子缓存结构。
- 改动：合并为持久客户端，增加日本 TV 分类、日期过滤、统一限速、响应/图片校验、快照缓存与回退；本地图片替代 base64/HTML；去除排名标签、定时任务和主动推送功能。
- 许可证全文：根目录 `LICENSE`。
- v1.1.0 的北京时间周一更新、整周图片持久缓存及失败恢复逻辑由本插件新增；后台任务只制作本地海报，不包含上游主动推送功能。

## united-pooh / astrbot_plugin_bangumi

- 仓库：https://github.com/united-pooh/astrbot_plugin_bangumi
- 固定提交：`57638eb9a549c987bb1081dd703ab3c7c322acd3`
- 原始文件：`src/render/pillow_utils.py`；作者及版权归上游贡献者所有；Apache-2.0。
- `pillow_helpers.py` 直接提取七个独立函数：`measure_text`、`line_height`、`wrap_text`、`measure_text_block`、`draw_text_block`、`round_image`、`fit_cover`。
- 移除其余依赖，保留这些函数主体；不导入字体下载、字体选择、全局 ImageDraw 修改、数据库或浏览器渲染。
- 七列周历布局参考其 `src/render/calendar_renderer.py`，本插件按 2240 像素、名称和评分重新实现。
- 许可证全文：`licenses/Apache-2.0.txt`。提取文件保留 Apache-2.0 标识。

## Noto Sans CJK

- 字体：https://github.com/notofonts/noto-cjk/tree/main/Sans/OTF/SimplifiedChinese
- 文件：`NotoSansCJKsc-Regular.otf`，未经修改，支持中文及日文。
- SHA-256：`2c76254f6fc379fddfce0a7e84fb5385bb135d3e399294f6eeb6680d0365b74b`。
- 字体按 **SIL Open Font License 1.1** 单独分发，全文见 `fonts/OFL.txt`。
- 字体随包携带；安装、查询、生成海报均不需要网络下载字体。

动画名称、封面和评分来自 Bangumi 的公开接口，其内容权利归对应权利人；本插件与 Bangumi、AstrBot 及上游插件作者无官方隶属关系。
