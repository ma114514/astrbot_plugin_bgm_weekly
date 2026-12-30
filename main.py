"""One manual command; a local weekly job updates the cached poster."""

# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools, register

from .models import WeeklyError
from .service import Settings, WeeklyService

PLUGIN_NAME = "astrbot_plugin_bgm_weekly"


@register(PLUGIN_NAME, "ma114514", "BGM 本周日本 TV 动画七列海报墙", "1.1.1")
class BgmWeeklyPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | dict | None = None):
        super().__init__(context)
        self.config = config if config is not None else {}
        self._service: WeeklyService | None = None
        self._init_lock = asyncio.Lock()
        self._closed = False

    async def initialize(self) -> None:
        async with self._init_lock:
            if self._service is not None or self._closed:
                return
            settings = Settings.from_config(self.config)
            data_dir = await asyncio.to_thread(StarTools.get_data_dir, PLUGIN_NAME)
            self._service = WeeklyService(Path(data_dir), settings, logger=logger)
            self._service.start()

    async def terminate(self) -> None:
        self._closed = True
        async with self._init_lock:
            if self._service is not None:
                await self._service.close()

    @filter.command("本周新番")
    async def weekly(self, event: AstrMessageEvent):
        """查看 BGM 当前放送的日本 TV 动画海报墙。"""
        try:
            await self.initialize()
            if self._closed or self._service is None:
                return
            result = await self._service.get_wall()
            if self._closed:
                return
            yield event.image_result(str(result.path))
            if result.note:
                yield event.plain_result(result.note)
        except WeeklyError as exc:
            yield event.plain_result(str(exc))
        except Exception:
            logger.exception("[BGM周历] 手动查询失败")
            yield event.plain_result(
                "本周新番查询失败，请稍后重试；详细原因见 AstrBot 日志。"
            )
