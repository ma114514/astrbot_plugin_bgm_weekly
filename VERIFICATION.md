# 验证说明

## v1.1.2

在仓库的上一级目录运行。使用 Python 3.12、Ruff 和已安装依赖的 AstrBot 4.28.0 环境。若使用 AstrBot 源码，将源码根目录加入 `PYTHONPATH`。

```bash
plugin=astrbot_plugin_bgm_weekly
zip="$plugin-v1.1.2.zip"
python -m pip install -r "$plugin/requirements.txt"
ruff check "$plugin"
ruff format --check "$plugin"
python -m compileall -q "$plugin"
python -m unittest discover -s "$plugin/tests" -v
python "$plugin/scripts/package.py" --output "$zip"
sha256sum -c "$zip.sha256"
python -m zipfile -t "$zip"
cache=$(mktemp -d)
python "$plugin/scripts/preview.py" --data-dir "$cache"
python "$plugin/tests/integration_astrbot.py" "$zip" "$cache"
```

打包脚本只收录插件源码、测试、说明文档、字体与许可证。安装包应包含字体、完整许可证和源码，不包含预览缓存、已下载的封面或本地运行数据。

单元测试使用模拟网络和可控时钟，覆盖日本 TV 动画筛选、周一 01:00 切换、失败重试、缓存恢复、并发查询、中文和日文排版、PNG 和 JPEG 两种海报格式。

缓存回归在同一实例中分别截断、清空、等长覆盖、保留修改时间替换和删除文件。每种情况发起 32 个并发查询，检查只重建一次、原快照和评分不变、没有重新请求日历或条目。另测仅修改时间时只复核一次摘要、校验期间被替换、保存失败、旧图回退和跨周重试。

预览脚本读取公开的 Bangumi 日历、作品信息和封面。使用新的缓存目录，确认本周有符合条件的条目，检查缺失详情数和生成的图片。接口暂时无法访问时，检查网络和代理。

集成测试在独立的临时目录安装 ZIP，读取上述预览缓存。先通过模拟 OneBot 群聊查询，再等长破坏临时海报。群聊与私聊同时查询应只重绘一次。随后复查群聊并在重载后通过私聊查询。测试解码全部五次收到的图片，核对目标会话、尺寸、SHA-256 和快照，确认未重新请求 Bangumi。真实平台的发送限制需在部署时确认。

## v1.1.0 — 2026-10-14

**50 项不重复的自动化测试全部通过**，包含原有模型/封面/渲染/命令接口验证与新增周缓存、调度验证。

验证北京时间周一 00:59:59 与 01:00 的切换、服务器不同时区、跨年更新周期、超过 6 小时及多天内同一图片复用、重启后同一原图恢复、无需查询的后台更新、错过周一后补做、损坏图片从冻结数据修复、更新失败保留原图/原缓存记录，以及失败后的重试。

2026-10-14 用真实 BGM 数据生成了本周 74 部作品的新预览，七列数量仍为 6 / 8 / 8 / 6 / 8 / 17 / 21。使用该真实 PNG 的持久缓存，在新进程和受控时钟两天后再次查询：图片路径及 SHA-256 完全相同，且禁止网络请求与重新渲染的检查通过。

v1.1.0 的周缓存与调度测试使用受控时钟和模拟网络；真实平台发送仍需安装后验证。
