import asyncio
import datetime as dt
import hashlib
import unittest
from unittest.mock import patch

from astrbot_plugin_bgm_weekly.models import BEIJING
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
