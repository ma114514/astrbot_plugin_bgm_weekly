import asyncio
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from PIL import Image

from astrbot_plugin_bgm_weekly.models import WeeklyError, build_weekly_data
from astrbot_plugin_bgm_weekly.service import (
    COVER_TTL,
    Settings,
    WeeklyService,
    atomic_write,
    valid_image,
)
from test_models import NOW, calendar, snapshot, subject


def png_bytes():
    buffer = io.BytesIO()
    Image.new("RGB", (80, 120), "navy").save(buffer, "PNG")
    return buffer.getvalue()


def fake_render(data, covers, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(png_bytes())
    return output


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stamp = [NOW.timestamp()]
        self.calls = []
        self.services = []

    async def asyncTearDown(self):
        for service in self.services:
            await service.close()
        self.tmp.cleanup()

    def make(self, handler=None, settings=None):
        def default(request):
            self.calls.append(request.url.path)
            if request.url.path == "/calendar":
                return httpx.Response(200, json=calendar())
            if request.url.path == "/v0/subjects/1":
                return httpx.Response(200, json=subject())
            return httpx.Response(404)

        service = WeeklyService(
            self.root,
            settings or Settings(max_retries=0),
            logger=Mock(),
            transport=httpx.MockTransport(handler or default),
            clock=lambda: self.stamp[0],
            api_interval=0,
        )
        self.services.append(service)
        return service

    async def test_concurrent_queries_share_generation_and_fresh_cache(self):
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ) as renderer:
            results = await asyncio.gather(*(service.get_wall() for _ in range(8)))
            self.assertEqual(self.calls.count("/calendar"), 1)
            self.assertEqual(self.calls.count("/v0/subjects/1"), 1)
            self.assertEqual(renderer.call_count, 1)
            self.assertTrue(all(result is results[0] for result in results))
            await service.get_wall()
            self.assertEqual(renderer.call_count, 1)
            self.assertEqual(len(self.calls), 2)

    async def test_canceling_one_caller_keeps_shared_task_alive(self):
        service = self.make()
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed():
            entered.set()
            await release.wait()
            return "finished"

        with patch.object(service, "_build", side_effect=delayed) as build:
            first = asyncio.create_task(service.get_wall())
            await entered.wait()
            second = asyncio.create_task(service.get_wall())
            await asyncio.sleep(0)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            self.assertEqual(await second, "finished")
            self.assertEqual(build.call_count, 1)

    async def test_close_cancels_active_request_and_rejects_new_query(self):
        service = self.make()
        entered = asyncio.Event()

        async def delayed():
            entered.set()
            await asyncio.Event().wait()

        with patch.object(service, "_build", side_effect=delayed):
            caller = asyncio.create_task(service.get_wall())
            await entered.wait()
            await service.close()
            with self.assertRaises(asyncio.CancelledError):
                await caller
            with self.assertRaises(WeeklyError):
                await service.get_wall()

    async def test_large_poster_uses_full_resolution_jpeg_and_reloads(self):
        from astrbot_plugin_bgm_weekly.renderer import (
            WIDTH,
            GRID_TOP,
            CARD_HEIGHT,
            ROW_GAP,
        )

        with patch("astrbot_plugin_bgm_weekly.renderer.PNG_THRESHOLD", 1):
            result = await self.make().get_wall()
        self.assertEqual(result.path.suffix, ".jpg")
        self.assertFalse(result.path.with_suffix(".png").exists())
        with Image.open(result.path) as image:
            image.load()
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(
                image.size, (WIDTH, GRID_TOP + CARD_HEIGHT + ROW_GAP + 168)
            )
        self.calls.clear()
        restored = await self.make().get_wall()
        self.assertEqual(restored.path, result.path)
        self.assertFalse(self.calls)

    async def test_disk_cache_survives_service_reload(self):
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ) as renderer:
            first = await service.get_wall()
            await service.close()
            self.calls.clear()
            replacement = self.make()
            second = await replacement.get_wall()
            self.assertEqual(first.path, second.path)
            self.assertEqual(renderer.call_count, 1)
        self.assertEqual(self.calls, [])

    async def test_weekly_update_failure_preserves_previous_image_and_timestamp(self):
        self.stamp[0] = NOW.timestamp()
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            first = await service.get_wall()
        original_metadata = (self.root / "weekly-wall.json").read_bytes()
        original_image = first.path.read_bytes()
        self.stamp[0] = (NOW.replace(day=19, hour=1)).timestamp()
        with patch.object(
            service,
            "_fetch_snapshot",
            new=AsyncMock(side_effect=WeeklyError("网络请求失败")),
        ) as fetch:
            result = await service.get_wall()
            self.assertEqual(result.path, first.path)
            self.assertTrue(result.refresh_failed)
            self.assertEqual(result.data.fetched_at, first.data.fetched_at)
            self.assertIn("更新失败", result.note)
            await service.get_wall()
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(
            (self.root / "weekly-wall.json").read_bytes(), original_metadata
        )
        self.assertEqual(first.path.read_bytes(), original_image)

    async def test_legacy_24_hour_snapshot_is_not_republished_as_this_week(self):
        atomic_write(
            self.root / "snapshot.json",
            json.dumps(snapshot(stamp=self.stamp[0])).encode(),
        )
        service = self.make(lambda req: httpx.Response(503))
        with self.assertRaises(WeeklyError):
            await service.get_wall()

    async def test_partial_details_keep_same_poster_for_whole_week(self):
        def handler(request):
            self.calls.append(request.url.path)
            if request.url.path == "/calendar":
                return httpx.Response(200, json=calendar({1: [1, 2]}))
            if request.url.path.endswith("/1"):
                return httpx.Response(200, json=subject())
            return httpx.Response(404)

        service = self.make(handler)
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            result = await service.get_wall()
            self.assertEqual(result.data.missing_details, 1)
            self.assertIn("不完整", result.data.note)
            await service.get_wall()
            self.assertEqual(self.calls.count("/calendar"), 1)
            self.stamp[0] += 7 * 3600
            repeated = await service.get_wall()
            self.assertEqual(self.calls.count("/calendar"), 1)
            self.assertEqual(repeated.path, result.path)

    async def test_all_details_failed_is_an_error_and_does_not_save_snapshot(self):
        service = self.make(
            lambda req: (
                httpx.Response(200, json=calendar())
                if req.url.path == "/calendar"
                else httpx.Response(404)
            )
        )
        with self.assertRaisesRegex(WeeklyError, "条目详情"):
            await service.get_wall()
        self.assertFalse((self.root / "weekly-wall.json").exists())

    async def test_invalid_calendar_and_invalid_json_have_explicit_errors(self):
        for response in (
            httpx.Response(200, json={}),
            httpx.Response(200, content=b"not json"),
        ):
            with self.subTest(response=response):
                service = self.make(lambda req: response)
                with self.assertRaises(WeeklyError):
                    await service.get_wall()

    async def test_no_matching_tv_returns_text_error(self):
        service = self.make(
            lambda req: (
                httpx.Response(200, json=calendar())
                if req.url.path == "/calendar"
                else httpx.Response(200, json=subject(platform="WEB"))
            )
        )
        with self.assertRaisesRegex(WeeklyError, "没有符合"):
            await service.get_wall()

    async def test_invalid_environment_proxy_has_actionable_message(self):
        service = self.make()
        with patch("httpx.AsyncClient", side_effect=httpx.InvalidURL("invalid")):
            with self.assertRaisesRegex(WeeklyError, "NO_PROXY"):
                await service.get_wall()
        self.assertIsNone(service._client)

    async def test_temporary_failure_retries_but_404_does_not(self):
        statuses = [429, 503, 200]

        def handler(request):
            self.calls.append(request.url.path)
            return httpx.Response(
                statuses.pop(0), headers={"Retry-After": "0"}, content=b"ok"
            )

        service = self.make(handler, Settings(max_retries=2))
        with patch("astrbot_plugin_bgm_weekly.service.asyncio.sleep", new=AsyncMock()):
            self.assertEqual(await service._request("https://api.bgm.tv/test"), b"ok")
        self.assertEqual(len(self.calls), 3)
        self.calls.clear()

        def not_found(request):
            self.calls.append(request.url.path)
            return httpx.Response(404)

        service = self.make(not_found, Settings(max_retries=3))
        with self.assertRaisesRegex(WeeklyError, "404"):
            await service._request("https://api.bgm.tv/test")
        self.assertEqual(len(self.calls), 1)

    async def test_timeout_retries_exact_extra_count(self):
        def timeout(request):
            self.calls.append(request.url.path)
            raise httpx.ReadTimeout("timeout", request=request)

        service = self.make(timeout, Settings(max_retries=2))
        with patch("astrbot_plugin_bgm_weekly.service.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(WeeklyError):
                await service._request("https://api.bgm.tv/test")
        self.assertEqual(len(self.calls), 3)

    async def test_cover_dedup_cache_corruption_and_expiry(self):
        cover_body = png_bytes()

        def handler(request):
            self.calls.append(request.url.path)
            return httpx.Response(200, content=cover_body)

        service = self.make(handler)
        raw = snapshot(
            {1: [1], 7: [1]},
            {"1": subject(images={"large": "https://covers.test/a.png"})},
        )
        data = build_weekly_data(raw, NOW)
        first = await service._download_covers(data)
        self.assertEqual(len(self.calls), 1)
        path = first[1]
        os.utime(path, (self.stamp[0] - 1, self.stamp[0] - 1))
        self.assertEqual(await service._download_covers(data), first)
        self.assertEqual(len(self.calls), 1)
        path.write_bytes(b"broken cover")
        os.utime(path, (self.stamp[0] - 1, self.stamp[0] - 1))
        await service._download_covers(data)
        self.assertEqual(len(self.calls), 2)
        os.utime(path, (self.stamp[0] - COVER_TTL - 1, self.stamp[0] - COVER_TTL - 1))
        await service._download_covers(data)
        self.assertEqual(len(self.calls), 3)

    async def test_bad_cover_response_is_not_cached(self):
        service = self.make(lambda req: httpx.Response(200, content=b"not an image"))
        data = build_weekly_data(
            snapshot(
                subjects={"1": subject(images={"large": "https://covers.test/a.png"})}
            ),
            NOW,
        )
        self.assertEqual(await service._download_covers(data), {})
        self.assertEqual(list((self.root / "covers").glob("*")), [])

    async def test_render_failure_is_user_readable(self):
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall",
            side_effect=OSError("font missing"),
        ):
            with self.assertRaisesRegex(WeeklyError, "海报生成失败"):
                await service.get_wall()

    async def test_publication_metadata_write_failure_is_explicit(self):
        service = self.make()
        with (
            patch(
                "astrbot_plugin_bgm_weekly.service.atomic_write",
                side_effect=PermissionError(),
            ),
            patch(
                "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
            ),
        ):
            with self.assertRaisesRegex(WeeklyError, "缓存保存失败"):
                await service.get_wall()
        self.assertIsNone(service._artifact)
        self.assertFalse((self.root / "weekly-wall.json").exists())

    def test_corrupt_or_wrong_schema_snapshot_is_ignored(self):
        service = self.make()
        for content in (
            b"{",
            b"[]",
            json.dumps(snapshot(subjects={"1": subject(99)})).encode(),
        ):
            atomic_write(self.root / "weekly-wall.json", content)
            self.assertIsNone(service._load_state())

    def test_atomic_write_and_image_validation(self):
        target = self.root / "nested" / "data.json"
        atomic_write(target, b"first")
        atomic_write(target, b"second")
        self.assertEqual(target.read_bytes(), b"second")
        self.assertEqual(list(target.parent.glob("*.tmp")), [])
        self.assertTrue(valid_image(png_bytes()))
        self.assertFalse(valid_image(b"corrupt"))

    def test_settings_defaults_bounds_and_invalid_proxy(self):
        self.assertEqual(Settings.from_config({}), Settings())
        settings = Settings.from_config({"max_retries": -1, "request_timeout": 999})
        self.assertEqual((settings.max_retries, settings.request_timeout), (0, 120))
        self.assertEqual(
            Settings.from_config({"request_timeout": True}).request_timeout, 20
        )
        with self.assertRaises(WeeklyError):
            Settings.from_config({"proxy": "localhost:7890"})


if __name__ == "__main__":
    unittest.main()
