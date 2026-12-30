"""Contract tests using minimal substitutes for the AstrBot 4.28.0 API.

These verify plugin behavior, not actual AstrBot loading or IM delivery.
"""

import asyncio
import importlib
import json
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from astrbot_plugin_bgm_weekly.models import WeeklyError, build_weekly_data
from astrbot_plugin_bgm_weekly.service import WallResult
from test_models import NOW, snapshot


class PluginContractTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        api = types.ModuleType("astrbot.api")
        api.AstrBotConfig = dict
        api.logger = logging.getLogger("bgm-weekly-tests")
        event = types.ModuleType("astrbot.api.event")
        event.AstrMessageEvent = object

        def command(name):
            def decorate(func):
                func.command_name = name
                return func

            return decorate

        event.filter = types.SimpleNamespace(command=command)
        star = types.ModuleType("astrbot.api.star")

        class Star:
            def __init__(self, context):
                self.context = context

        star.Star = Star
        star.Context = object
        star.StarTools = types.SimpleNamespace(get_data_dir=Mock())
        star.register = lambda *args: lambda cls: cls
        cls.stubs = patch.dict(
            sys.modules,
            {
                "astrbot": types.ModuleType("astrbot"),
                "astrbot.api": api,
                "astrbot.api.event": event,
                "astrbot.api.star": star,
            },
        )
        cls.stubs.start()
        cls.plugin_module = importlib.import_module("astrbot_plugin_bgm_weekly.main")

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("astrbot_plugin_bgm_weekly.main", None)
        cls.stubs.stop()

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.plugin_module.StarTools.get_data_dir.reset_mock()
        self.plugin_module.StarTools.get_data_dir.return_value = self.root
        self.event = types.SimpleNamespace(
            image_result=lambda path: ("image", path),
            plain_result=lambda text: ("plain", text),
        )
        self.plugin = self.plugin_module.BgmWeeklyPlugin(object(), {})
        # Real scheduler behavior is covered by service tests; contract stubs
        # must never launch real network requests in the background.
        self.start_patch = patch("astrbot_plugin_bgm_weekly.main.WeeklyService.start")
        self.start_mock = self.start_patch.start()

    async def asyncTearDown(self):
        await self.plugin.terminate()
        self.start_patch.stop()
        self.tmp.cleanup()

    async def test_only_command_returns_local_image_without_automatic_push(self):
        self.assertEqual(self.plugin.weekly.command_name, "本周新番")
        await self.plugin.initialize()
        path = self.root / "wall.png"
        path.write_bytes(b"png")
        data = build_weekly_data(snapshot(), NOW)
        with patch.object(
            self.plugin._service,
            "get_wall",
            new=AsyncMock(return_value=WallResult(path, data)),
        ):
            result = [value async for value in self.plugin.weekly(self.event)]
        self.assertEqual(result, [("image", str(path))])
        self.plugin_module.StarTools.get_data_dir.assert_called_once_with(
            "astrbot_plugin_bgm_weekly"
        )

    async def test_partial_data_note_and_user_readable_error(self):
        await self.plugin.initialize()
        data = build_weekly_data(snapshot({1: [1, 2]}), NOW)
        with patch.object(
            self.plugin._service,
            "get_wall",
            new=AsyncMock(return_value=WallResult(self.root / "wall.png", data)),
        ):
            result = [value async for value in self.plugin.weekly(self.event)]
        self.assertEqual([item[0] for item in result], ["image", "plain"])
        self.assertIn("不完整", result[1][1])
        with patch.object(
            self.plugin._service,
            "get_wall",
            new=AsyncMock(side_effect=WeeklyError("网络请求失败")),
        ):
            result = [value async for value in self.plugin.weekly(self.event)]
        self.assertEqual(result, [("plain", "网络请求失败")])

    async def test_initialize_starts_exactly_one_local_update_job(self):
        await asyncio.gather(*(self.plugin.initialize() for _ in range(5)))
        self.assertIsNone(self.plugin._service._client)
        self.assertIsNone(self.plugin._service._task)
        self.plugin_module.StarTools.get_data_dir.assert_called_once()
        self.start_mock.assert_called_once()

    async def test_no_reply_after_unload(self):
        await self.plugin.terminate()
        self.assertEqual([value async for value in self.plugin.weekly(self.event)], [])

    def test_config_contains_only_three_settings(self):
        schema = json.loads(
            (Path(__file__).resolve().parents[1] / "_conf_schema.json").read_text()
        )
        self.assertEqual(set(schema), {"proxy", "request_timeout", "max_retries"})


if __name__ == "__main__":
    unittest.main()
