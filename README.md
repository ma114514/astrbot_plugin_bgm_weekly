# BGM 本周新番

在群聊或私聊发送 **`/本周新番`**，机器人返回一张日本 TV 动画海报墙：周一至周日七列，每张卡片包含封面、作品名称和 BGM 评分。

每周一 **北京时间 01:00** 自动更新本地海报，整周所有查询使用同一张图片，重启或重载后也复用已保存的原图。后台任务只更新本地缓存，发送海报仍由 `/本周新番` 手动触发。复用来源及许可证见 [THIRD_PARTY.md](THIRD_PARTY.md)。

## 安装

要求 **AstrBot 4.28.0 至 4.x、Python 3.12+**。

1. 下载 [v1.1.1 安装包](https://github.com/ma114514/astrbot_plugin_bgm_weekly/releases/download/v1.1.1/astrbot_plugin_bgm_weekly-v1.1.1.zip)，在 AstrBot 的插件管理页面选择从本地文件安装，上传 ZIP。
2. 等待依赖安装，确认插件已启用。ZIP 内已包含中文/日文字体，无需浏览器或文转图服务。
3. 如果服务器不能直连 BGM，在插件配置中填写 `proxy`，保存并重载插件。
4. 在已接入机器人的群聊或私聊发送 `/本周新番`。如修改了 AstrBot 的指令前缀，应使用对应前缀。

也可将 `astrbot_plugin_bgm_weekly` 文件夹放到 `AstrBot/data/plugins/`，在 **AstrBot 实际运行的 Python 环境** 中安装依赖后重载：

```bash
python -m pip install -r data/plugins/astrbot_plugin_bgm_weekly/requirements.txt
```

Docker 部署时，应在容器内安装依赖。字体、源码、许可证必须保持完整；不要只复制 `main.py`。

更新时先停用插件，替换 `data/plugins/astrbot_plugin_bgm_weekly/` 中的源码并重载。保留 `data/plugin_data/astrbot_plugin_bgm_weekly/` 可以继续使用本周的缓存。

## 配置

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `proxy` | 空 | 可选 HTTP/SOCKS5 代理，如 `http://mihomo:7890`；空值遵循 HTTP_PROXY/HTTPS_PROXY 等环境配置，未配置则直连 |
| `request_timeout` | `20` | 每次请求的超时秒数，范围 1–120 |
| `max_retries` | `3` | 首次请求失败后的额外重试次数，范围 0–5；0 表示只请求一次 |

无需 BGM Token 或 API Key。代理里的 `127.0.0.1` 指 AstrBot 所处环境；在 Docker 中跨容器访问代理时应使用容器服务名或可达地址。若日志提示无法解析代理，请检查 `NO_PROXY` 和 `no_proxy`，部分 HTTPX 版本需要将 IPv6 回环地址写成 `::1`，而非 `::1/128`。

## 数据口径

- 数据来自 `https://api.bgm.tv/calendar` 和 `/v0/subjects/{id}`。仅收录动画类型、TV 分类、公共标签包含“日本”的条目；地区标签缺失的作品不会通过筛选。
- 本周按北京时间周一至周日计算，列归属沿用 BGM 日历的星期，不推算日本深夜节目时刻。相同星期内按评分降序排列，无评分排末尾。
- 排除明确在本周之后首播、或本周之前结束的作品。完整日期支持 `YYYY-MM-DD`、`YYYY/MM/DD` 和 `YYYY年M月D日`；日期缺失或含糊时沿用日历。
- 采用 **BGM 当前常规放送安排**，不逐集核对章节日期，因此临时休播、特别节目或维护滞后可能与实际放送不同。跨星期重复放送的作品可在对应列分别出现，但详情和封面只请求一次。
- 名称优先中文，否则使用原名，最多三行；长标题省略。评分为 0、缺失或无人评分时显示“暂无评分”；缺失/损坏的封面显示占位图。

首次查询会按约每秒一次的间隔读取条目详情，并最多五并发下载封面，一般需要 2–5 分钟；网络异常或较多重试会延长等待。已有缓存时会明显更快。并发查询共享生成任务，不重复抓取同一批数据。

插件启用后会在后台准备尚未生成的本周海报；以后每周一 01:00 开始获取新数据和制作下一张，完成后切换。周一 00:00–00:59 继续使用上一周的图片。服务器时区不影响这一时间；若周一更新时服务器未运行，恢复后会补做当前周海报。第一次安装、尚无任何历史海报时，会立即生成当前更新周期的图片。

## 缓存与故障处理

缓存保存在 `data/plugin_data/astrbot_plugin_bgm_weekly/`，不会写进插件源码目录：

- `weekly-wall.json` 保存本周更新周期、固定数据快照、图片名称和校验值；海报保存在 `images/`。本周内重复请求直接读取同一张图片，不请求 BGM、不重新排版，也不因重启或重载而重绘。
- 数据与评分只在新周更新时重新获取。某些详情获取失败时暂时跳过，并提示数据可能不完整；已经成功制作的周海报会保持固定，不在周中补项或重新打分。
- 周更新失败时保留上一张成功的海报，并在回复中标明仍在使用哪一周的图片，每 10 分钟重试。只有完整写入新海报 和缓存记录后才切换，避免把旧数据伪装成本周更新。
- 本周图片损坏或被删除时，使用已冻结的数据快照重建；缓存记录也丢失时重新获取数据。目录不可写时返回错误，不能保证持久缓存。
- 封面缓存 30 天；损坏文件会删除并重新下载；封面 URL 改变会生成新缓存。过期封面和超过 30 天的旧海报在下一次生成时清理，当前使用中的海报始终保留。
- 网络异常、HTTP 429 以及 500/502/503/504 重试，其他 HTTP 错误直接报告。缓存写入失败不会将部分内容当作有效文件。
- 海报宽 2240 像素，高度根据作品数量调整。生成的 PNG 超过 8 MiB 时，改用相同分辨率的 JPEG，减少上传流量。实际文件大小和发送限制取决于当周内容及消息平台。

生成失败时查看 AstrBot 日志，并确认 `fonts/NotoSansCJKsc-Regular.otf` 存在、插件数据目录可写。无法连接 BGM 时检查代理、容器网络及 DNS。

## 本地预览和验证

在仓库的上一级目录运行以下命令，即可生成当周海报和作品清单。默认缓存位于插件的 `.preview-cache/`。预览脚本支持 `--proxy`、`--data-dir` 和 `--output`，输出文件后缀随图片格式自动选择。

```bash
python -m pip install -r astrbot_plugin_bgm_weekly/requirements.txt
python -m unittest discover -s astrbot_plugin_bgm_weekly/tests -v
python astrbot_plugin_bgm_weekly/scripts/preview.py
```

完整的打包和 AstrBot 宿主测试见 [验证说明](VERIFICATION.md)。部署后请在目标平台分别用群聊和私聊发送 `/本周新番`，确认图片可打开且内容完整。

## 许可证

插件按 [AGPL-3.0-or-later](LICENSE) 分发，Pillow 工具采用 [Apache-2.0](licenses/Apache-2.0.txt)，随包字体采用 [SIL OFL 1.1](fonts/OFL.txt)。安装包包含源码和许可证。
