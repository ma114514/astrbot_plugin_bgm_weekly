import asyncio
import datetime as dt
import hashlib
import json
import os
import unittest
from unittest.mock import patch

from astrbot_plugin_bgm_weekly.models import BEIJING, WeeklyError
from astrbot_plugin_bgm_weekly.schedule import next_update, publication_week
from astrbot_plugin_bgm_weekly.service import REFRESH_RETRY
import test_service as service_tests

fake_render = service_tests.fake_render


class ScheduleTests(unittest.TestCase):
    def test_monday_before_and_at_one_am(self):
        before = dt.datetime(2026, 10, 19, 0, 59, 59, tzinfo=BEIJING)
        boundary = dt.datetime(2026, 10, 19, 1, tzinfo=BEIJING)
        self.assertEqual(publication_week(before), dt.date(2026, 10, 12))
        self.assertEqual(next_update(before), boundary)
        self.assertEqual(publication_week(boundary), dt.date(2026, 10, 19))
        self.assertEqual(
            next_update(boundary), dt.datetime(2026, 10, 26, 1, tzinfo=BEIJING)
        )

    def test_utc_and_other_host_timezones_use_beijing_boundary(self):
        instant = dt.datetime(2026, 10, 18, 17, tzinfo=dt.timezone.utc)
        other = instant.astimezone(dt.timezone(dt.timedelta(hours=-5)))
        self.assertEqual(publication_week(instant), dt.date(2026, 10, 19))
        self.assertEqual(publication_week(other), dt.date(2026, 10, 19))
        self.assertEqual(next_update(instant), next_update(other))

    def test_new_year_publication_cycle(self):
        now = dt.datetime(2027, 1, 4, 0, 30, tzinfo=BEIJING)
        self.assertEqual(publication_week(now), dt.date(2026, 12, 28))
        self.assertEqual(next_update(now), dt.datetime(2027, 1, 4, 1, tzinfo=BEIJING))


class WeeklyCacheTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = service_tests.ServiceTests.asyncSetUp
    asyncTearDown = service_tests.ServiceTests.asyncTearDown
    make = service_tests.ServiceTests.make

    async def test_whole_week_reuses_exact_bytes_after_six_hours_and_days(self):
        self.stamp[0] = dt.datetime(2026, 10, 12, 2, tzinfo=BEIJING).timestamp()
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ) as renderer:
            first = await service.get_wall()
            digest = hashlib.sha256(first.path.read_bytes()).hexdigest()
            for now in (
                dt.datetime(2026, 10, 12, 10, tzinfo=BEIJING),
                dt.datetime(2026, 10, 15, 18, tzinfo=BEIJING),
                dt.datetime(2026, 10, 19, 0, 59, 59, tzinfo=BEIJING),
            ):
                self.stamp[0] = now.timestamp()
                result = await service.get_wall()
                self.assertEqual(result.path, first.path)
                self.assertEqual(
                    hashlib.sha256(result.path.read_bytes()).hexdigest(), digest
                )
            self.assertEqual(renderer.call_count, 1)
            self.assertEqual(self.calls.count("/calendar"), 1)

    async def test_exact_boundary_refreshes_once_and_reuses_afterwards(self):
        self.stamp[0] = dt.datetime(2026, 10, 19, 0, 30, tzinfo=BEIJING).timestamp()
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ) as renderer:
            old = await service.get_wall()
            self.assertEqual(old.data.start, dt.date(2026, 10, 12))
            self.stamp[0] = dt.datetime(2026, 10, 19, 1, tzinfo=BEIJING).timestamp()
            fresh = await service.get_wall()
            self.assertEqual(fresh.data.start, dt.date(2026, 10, 19))
            self.assertNotEqual(fresh.path, old.path)
            repeated = await service.get_wall()
            self.assertEqual(fresh.path, repeated.path)
            self.assertEqual(renderer.call_count, 2)
            self.assertEqual(self.calls.count("/calendar"), 2)

    async def test_restart_after_days_uses_same_disk_image_without_network_or_render(
        self,
    ):
        self.stamp[0] = dt.datetime(2026, 10, 12, 2, tzinfo=BEIJING).timestamp()
        first_service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            first = await first_service.get_wall()
        await first_service.close()
        self.stamp[0] = dt.datetime(2026, 10, 18, 23, tzinfo=BEIJING).timestamp()
        self.calls.clear()
        replacement = self.make()
        with patch("astrbot_plugin_bgm_weekly.service.render_wall") as renderer:
            result = await replacement.get_wall()
        self.assertEqual(result.path, first.path)
        self.assertEqual(result.data.fetched_at, first.data.fetched_at)
        self.assertEqual(self.calls, [])
        renderer.assert_not_called()

    async def test_missing_image_rebuilds_using_frozen_snapshot(self):
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            first = await service.get_wall()
            first.path.unlink()
            self.calls.clear()
            second = await service.get_wall()
            self.assertEqual(second.data.fetched_at, first.data.fetched_at)
            self.assertEqual(self.calls, [])
            self.assertTrue(second.path.is_file())

    async def test_in_memory_damage_is_rebuilt_once_for_concurrent_queries(self):
        service = self.make()
        metadata = self.root / "weekly-wall.json"
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ) as renderer:
            wall = await service.get_wall()
            original = wall.path.read_bytes()
            frozen = json.loads(metadata.read_bytes())["snapshot"]
            self.calls.clear()
            self.stamp[0] += 3600
            for damage in ("truncate", "empty", "overwrite", "replace", "delete"):
                with self.subTest(damage=damage):
                    path = wall.path
                    renderer.reset_mock()
                    if damage == "delete":
                        path.unlink()
                    elif damage == "truncate":
                        path.write_bytes(original[:12])
                    elif damage == "empty":
                        path.write_bytes(b"")
                    elif damage == "overwrite":
                        path.write_bytes(b"X" * len(original))
                    else:
                        # Even a same-size replacement with a preserved mtime
                        # must not inherit trust from the old inode.
                        info = path.stat()
                        tmp = path.with_suffix(".tmp")
                        tmp.write_bytes(b"Y" * len(original))
                        os.utime(tmp, ns=(info.st_atime_ns, info.st_mtime_ns))
                        os.replace(tmp, path)
                    results = await asyncio.gather(
                        *(service.get_wall() for _ in range(32))
                    )
                    repaired = results[0]
                    self.assertTrue(all(item is repaired for item in results))
                    self.assertFalse(repaired.refresh_failed)
                    self.assertEqual(repaired.path.read_bytes(), original)
                    self.assertEqual(repaired.data, wall.data)
                    state = json.loads(metadata.read_bytes())
                    self.assertEqual(state["image_name"], repaired.path.name)
                    self.assertEqual(state["snapshot"], frozen)
                    self.assertEqual(
                        state["image_sha256"], hashlib.sha256(original).hexdigest()
                    )
                    self.assertEqual((await service.get_wall()).path, repaired.path)
                    renderer.assert_called_once()
                    self.assertFalse(self.calls)
                    wall = repaired
            renderer.reset_mock()
            restored = await self.make().get_wall()
            self.assertEqual(restored.path, wall.path)
            renderer.assert_not_called()
            self.assertFalse(self.calls)

    async def test_unchanged_file_skips_hash_and_timestamp_change_only_rechecks_once(
        self,
    ):
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ) as renderer:
            wall = await service.get_wall()
            self.calls.clear()
            with patch("hashlib.file_digest", wraps=hashlib.file_digest) as digest:
                for _ in range(3):
                    self.assertEqual((await service.get_wall()).path, wall.path)
                digest.assert_not_called()
                info = wall.path.stat()
                os.utime(wall.path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000))
                for _ in range(3):
                    self.assertEqual((await service.get_wall()).path, wall.path)
                digest.assert_called_once()
            renderer.assert_called_once()
            self.assertFalse(self.calls)

    async def test_replacement_during_hash_does_not_cache_a_mismatched_stamp(self):
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ) as renderer:
            first = await service.get_wall()
            original = first.path.read_bytes()
            self.calls.clear()
            info = first.path.stat()
            os.utime(
                first.path, ns=(info.st_atime_ns, info.st_mtime_ns + 2_000_000_000)
            )
            file_digest = hashlib.file_digest

            def replace_after_hash(stream, algorithm):
                digest = file_digest(stream, algorithm)
                if stream.name == str(first.path):
                    tmp = first.path.with_suffix(".other")
                    tmp.write_bytes(b"Z" * len(original))
                    os.replace(tmp, first.path)
                return digest

            with patch("hashlib.file_digest", side_effect=replace_after_hash):
                result = await service.get_wall()
            self.assertEqual(renderer.call_count, 2)
            self.assertEqual(result.path.read_bytes(), original)
            self.assertEqual((await service.get_wall()).path, result.path)
            self.assertFalse(self.calls)

    async def test_failed_repair_never_returns_corruption_or_overwrites_snapshot(self):
        service = self.make()
        metadata = self.root / "weekly-wall.json"
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            first = await service.get_wall()
            original = first.path.read_bytes()
            frozen = metadata.read_bytes()
            first.path.write_bytes(b"truncated")
            self.calls.clear()
            with patch(
                "astrbot_plugin_bgm_weekly.service.atomic_write",
                side_effect=PermissionError(),
            ):
                with self.assertRaisesRegex(WeeklyError, "缓存保存失败"):
                    await service.get_wall()
            self.assertEqual(metadata.read_bytes(), frozen)
            self.assertEqual(list(first.path.parent.iterdir()), [first.path])
            with patch(
                "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=OSError()
            ):
                with self.assertRaisesRegex(WeeklyError, "海报生成失败"):
                    await service.get_wall()
            self.assertEqual(metadata.read_bytes(), frozen)
            repaired = await service.get_wall()
            self.assertFalse(repaired.refresh_failed)
            self.assertEqual(repaired.path.read_bytes(), original)
            self.assertFalse(self.calls)

    async def test_bad_renderer_output_never_becomes_trusted(self):
        def broken_render(data, covers, path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"invalid image")
            return path

        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=broken_render
        ):
            with self.assertRaisesRegex(WeeklyError, "缓存保存失败"):
                await service.get_wall()
        self.assertFalse((self.root / "weekly-wall.json").exists())
        self.assertEqual(list((self.root / "images").iterdir()), [])

    async def test_damaged_fallback_is_repaired_without_resetting_weekly_backoff(self):
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ) as renderer:
            first = await service.get_wall()
            original = first.path.read_bytes()
            self.calls.clear()
            self.stamp[0] = dt.datetime(2026, 10, 19, 1, tzinfo=BEIJING).timestamp()

            async def fail_refresh():
                first.path.write_bytes(b"damaged during refresh")
                raise WeeklyError("offline")

            with patch.object(
                service, "_fetch_snapshot", side_effect=fail_refresh
            ) as fetch:
                fallback = await service.get_wall()
                self.assertTrue(fallback.refresh_failed)
                self.assertEqual(fallback.data, first.data)
                self.assertIn("2026-10-12", fallback.note)
                self.assertEqual(fallback.path.read_bytes(), original)
                fallback.path.unlink()
                self.stamp[0] += REFRESH_RETRY - 1
                second = await service.get_wall()
                self.assertTrue(second.refresh_failed)
                self.assertEqual(second.path.read_bytes(), original)
                self.assertEqual((await service.get_wall()).path, second.path)
                fetch.assert_awaited_once()
                self.assertEqual(renderer.call_count, 3)
                self.assertFalse(self.calls)
            self.stamp[0] += 1
            fresh = await service.get_wall()
            self.assertFalse(fresh.refresh_failed)
            self.assertEqual(fresh.data.start, dt.date(2026, 10, 19))
            self.assertEqual(self.calls.count("/calendar"), 1)

    async def test_corrupt_image_on_restart_rebuilds_without_refetching_week_data(self):
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            first = await service.get_wall()
            await service.close()
            first.path.write_bytes(b"corrupt png")
            self.calls.clear()
            replacement = self.make()
            second = await replacement.get_wall()
        self.assertEqual(second.data.fetched_at, first.data.fetched_at)
        self.assertEqual(self.calls, [])
        self.assertNotEqual(second.path.read_bytes(), b"corrupt png")

    async def test_retry_after_failed_update_and_preserve_publication_on_render_failure(
        self,
    ):
        self.stamp[0] = dt.datetime(2026, 10, 12, 2, tzinfo=BEIJING).timestamp()
        service = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            first = await service.get_wall()
        metadata = (self.root / "weekly-wall.json").read_bytes()
        self.stamp[0] = dt.datetime(2026, 10, 19, 1, tzinfo=BEIJING).timestamp()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall",
            side_effect=OSError("disk error"),
        ):
            failed = await service.get_wall()
        self.assertEqual(failed.path, first.path)
        self.assertTrue(failed.refresh_failed)
        self.assertEqual((self.root / "weekly-wall.json").read_bytes(), metadata)
        self.stamp[0] += REFRESH_RETRY
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            fresh = await service.get_wall()
        self.assertEqual(fresh.data.start, dt.date(2026, 10, 19))
        self.assertFalse(fresh.refresh_failed)

    async def test_scheduler_updates_at_one_without_any_command(self):
        self.stamp[0] = dt.datetime(2026, 10, 19, 0, 59, 59, tzinfo=BEIJING).timestamp()
        service = self.make()
        published = []
        complete = asyncio.Event()

        def render(data, covers, output):
            fake_render(data, covers, output)
            published.append(data.start)
            return output

        sleeps = 0

        async def sleep(seconds):
            nonlocal sleeps
            sleeps += 1
            if sleeps == 1:
                self.assertEqual(seconds, 1)
                self.stamp[0] += seconds
            else:
                complete.set()
                await asyncio.Event().wait()

        with (
            patch("astrbot_plugin_bgm_weekly.service.render_wall", side_effect=render),
            patch("astrbot_plugin_bgm_weekly.service.asyncio.sleep", side_effect=sleep),
        ):
            service.start()
            initial_scheduler = service._scheduler
            service.start()
            self.assertIs(initial_scheduler, service._scheduler)
            await asyncio.wait_for(complete.wait(), timeout=3)
            await service.close()
        self.assertEqual(published, [dt.date(2026, 10, 12), dt.date(2026, 10, 19)])
        self.assertTrue(initial_scheduler.done())

    async def test_scheduler_catches_up_when_started_after_missed_monday(self):
        self.stamp[0] = dt.datetime(2026, 10, 12, 2, tzinfo=BEIJING).timestamp()
        previous = self.make()
        with patch(
            "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
        ):
            await previous.get_wall()
        await previous.close()
        self.stamp[0] = dt.datetime(2026, 10, 20, 8, tzinfo=BEIJING).timestamp()
        replacement = self.make()
        waiting = asyncio.Event()

        async def sleep(seconds):
            waiting.set()
            await asyncio.Event().wait()

        with (
            patch(
                "astrbot_plugin_bgm_weekly.service.render_wall", side_effect=fake_render
            ),
            patch("astrbot_plugin_bgm_weekly.service.asyncio.sleep", side_effect=sleep),
        ):
            replacement.start()
            await asyncio.wait_for(waiting.wait(), timeout=3)
            self.assertEqual(replacement._artifact.data.start, dt.date(2026, 10, 19))
            await replacement.close()


if __name__ == "__main__":
    unittest.main()
