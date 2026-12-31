"""Bangumi networking, bounded disk caches and shared image generation.

Calendar retries and concurrent/atomic cover caching are adapted from NoFizz's
service.py, commit eba34b4fbcb0cddcaa876d6d272fbd7b33919f2c. HTML/data URI,
rank fetching and scheduling have been removed. All requests now share a client;
classification, response validation, snapshot fallback and rate limiting added.
"""

# Copyright 2026 NoFizz
# Copyright 2026 ma114514
# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import io
import json
import logging
import math
import os
import stat
import time
import uuid
import warnings
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

import httpx
from PIL import Image

from .models import (
    BEIJING,
    WeeklyData,
    WeeklyError,
    build_weekly_data,
    calendar_days,
    valid_id,
)
from .renderer import render_wall
from .schedule import next_update, publication_week

API_BASE = "https://api.bgm.tv"
USER_AGENT = "ma114514/astrbot_plugin_bgm_weekly/1.1.2 (https://github.com/ma114514/astrbot_plugin_bgm_weekly)"
REFRESH_RETRY = 10 * 60
COVER_TTL = 30 * 86400
MAX_BYTES = 8 * 1024 * 1024
TRANSIENT = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class Settings:
    proxy: str = ""
    request_timeout: int = 20
    max_retries: int = 3

    @classmethod
    def from_config(cls, config: dict) -> Settings:
        def number(key: str, default: int, low: int, high: int) -> int:
            value = config.get(key, default)
            if isinstance(value, bool):
                return default
            try:
                return min(high, max(low, int(value)))
            except (TypeError, ValueError, OverflowError):
                return default

        proxy = str(config.get("proxy") or "").strip()
        if proxy and not proxy.startswith(
            ("http://", "https://", "socks5://", "socks5h://")
        ):
            raise WeeklyError(
                "代理地址格式无效，请配置 http://、https:// 或 socks5:// 地址。"
            )
        return cls(
            proxy, number("request_timeout", 20, 1, 120), number("max_retries", 3, 0, 5)
        )


@dataclass(frozen=True)
class WallResult:
    path: Path
    data: WeeklyData
    refresh_failed: bool = False

    @property
    def note(self) -> str:
        extra = (
            f"本周海报更新失败，暂用 {self.data.start:%Y-%m-%d} 周的海报，稍后自动重试。"
            if self.refresh_failed
            else ""
        )
        return " ".join(part for part in (self.data.note, extra) if part)


@dataclass(frozen=True, slots=True)
class _ImageStamp:
    size: int
    mtime_ns: int
    ctime_ns: int
    device: int
    inode: int

    @classmethod
    def read(cls, path: Path) -> _ImageStamp:
        info = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise ValueError("Missing or empty poster")
        return cls(
            info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino
        )


def _inspect_poster(
    path: Path, expected: str | None = None, previous: _ImageStamp | None = None
) -> tuple[_ImageStamp, str]:
    """Only trust unchanged files verified in this process."""
    stamp = _ImageStamp.read(path)
    if expected is not None and stamp == previous:
        return stamp, expected

    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if expected is not None and digest != expected:
            raise ValueError("Poster digest mismatch")
        stream.seek(0)
        with Image.open(stream) as image:
            image.verify()
    if _ImageStamp.read(path) != stamp:
        raise OSError("Poster changed during verification")
    return stamp, digest


def atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_bytes(content)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def valid_image(content: bytes) -> bool:
    """Reject corrupt/oversized covers before caching or decoding."""
    if not content or len(content) > MAX_BYTES:
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                if image.width * image.height > 16_000_000:
                    return False
                image.verify()
            with Image.open(io.BytesIO(content)) as image:
                image.load()
        return True
    except (
        OSError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        return False


class WeeklyService:
    def __init__(
        self,
        data_dir: Path,
        settings: Settings,
        *,
        logger=None,
        transport=None,
        clock: Callable[[], float] = time.time,
        api_interval: float = 1.0,
    ):
        self.data_dir = Path(data_dir)
        self.settings = settings
        self.log = logger if logger is not None else logging.getLogger(__name__)
        self.clock = clock
        self.api_interval = api_interval
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._flight_lock = asyncio.Lock()
        self._rate_lock = asyncio.Lock()
        self._next_api_slot = 0.0
        self._task: asyncio.Task | None = None
        self._state: dict | None = None
        self._artifact: WallResult | None = None
        self._stamp: _ImageStamp | None = None
        self._scheduler: asyncio.Task | None = None
        self._retry_at = 0.0
        self._closed = False

    def start(self) -> None:
        """Prepare a missing week's poster and update at Monday 01:00 Beijing."""
        if not self._closed and (self._scheduler is None or self._scheduler.done()):
            self._scheduler = asyncio.create_task(
                self._schedule(), name="bgm-weekly:scheduler"
            )

    async def _schedule(self) -> None:
        while not self._closed:
            try:
                result = await self.get_wall()
                now = dt.datetime.fromtimestamp(self.clock(), BEIJING)
                if result.data.start == publication_week(now):
                    wake_at = next_update(now).timestamp()
                else:
                    # If a slow first generation crossed Monday 01:00, catch
                    # up immediately; failed refreshes keep the retry backoff.
                    wake_at = self.clock() + (
                        REFRESH_RETRY if result.refresh_failed else 0
                    )
            except Exception as exc:
                self.log.warning("[BGM周历] 周海报更新失败：%s", exc)
                wake_at = self.clock() + REFRESH_RETRY
            # Recheck the wall clock each minute so system suspend/time changes
            # cannot defer a missed publication boundary until the following week.
            while not self._closed:
                delay = wake_at - self.clock()
                if delay <= 0:
                    break
                await asyncio.sleep(min(60, delay))

    async def close(self) -> None:
        self._closed = True
        if self._scheduler is not None:
            self._scheduler.cancel()
            await asyncio.gather(self._scheduler, return_exceptions=True)
        async with self._flight_lock:
            if self._task is not None and not self._task.done():
                self._task.cancel()
                await asyncio.gather(self._task, return_exceptions=True)
            if self._client is not None:
                await self._client.aclose()

    async def get_wall(self) -> WallResult:
        async with self._flight_lock:
            if self._closed:
                raise WeeklyError("插件正在卸载，请稍后重试。")
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(
                    self._build(), name="bgm-weekly:render"
                )
                # A canceled caller must not cancel everyone's generation or leave
                # an unobserved task exception when all callers have gone away.
                self._task.add_done_callback(
                    lambda task: None if task.cancelled() else task.exception()
                )
            task = self._task
        return await asyncio.shield(task)

    async def _rate_limit(self) -> None:
        async with self._rate_lock:
            now = time.monotonic()
            delay = max(0.0, self._next_api_slot - now)
            if delay:
                await asyncio.sleep(delay)
            self._next_api_slot = time.monotonic() + self.api_interval

    async def _request(self, url: str, *, is_api: bool = True) -> bytes:
        if self._client is None:
            try:
                self._client = httpx.AsyncClient(
                    headers={"User-Agent": USER_AGENT},
                    timeout=self.settings.request_timeout,
                    follow_redirects=True,
                    proxy=self.settings.proxy or None,
                    transport=self._transport,
                    limits=httpx.Limits(max_connections=5, max_keepalive_connections=5),
                )
            except (httpx.InvalidURL, ValueError) as exc:
                raise WeeklyError(
                    "无法解析代理地址，请检查插件代理和环境变量 HTTP_PROXY、HTTPS_PROXY、NO_PROXY。"
                ) from exc
        for attempt in range(self.settings.max_retries + 1):
            retry_after = None
            try:
                if is_api:
                    await self._rate_limit()
                async with self._client.stream("GET", url) as response:
                    if response.status_code == 200:
                        result = bytearray()
                        async for chunk in response.aiter_bytes():
                            result.extend(chunk)
                            if len(result) > MAX_BYTES:
                                raise WeeklyError("BGM 返回的数据或封面过大。")
                        return bytes(result)
                    if response.status_code not in TRANSIENT:
                        raise WeeklyError(
                            f"BGM 请求失败（HTTP {response.status_code}）。"
                        )
                    value = response.headers.get("Retry-After", "")
                    if value.isdigit():
                        retry_after = min(60, int(value))
            except httpx.HTTPError as exc:
                # Keep proxy credentials and query parameters out of log messages.
                self.log.warning("[BGM周历] 网络请求失败：%s", type(exc).__name__)
            if attempt < self.settings.max_retries:
                await asyncio.sleep(
                    retry_after if retry_after is not None else min(8, 2**attempt)
                )
        raise WeeklyError("BGM 网络请求失败，请检查网络或代理后重试。")

    async def _json(self, path: str) -> object:
        content = await self._request(API_BASE + path)
        try:
            return json.loads(content)
        except (ValueError, UnicodeDecodeError) as exc:
            raise WeeklyError("BGM 返回了无效的数据，请稍后重试。") from exc

    def _load_state(self) -> dict | None:
        """Load publication metadata; weekly data is not governed by a 6h TTL."""
        path = self.data_dir / "weekly-wall.json"
        try:
            if path.stat().st_size > MAX_BYTES:
                return None
            raw = json.loads(path.read_bytes())
            if not isinstance(raw, dict) or raw.get("version") != 2:
                return None
            cycle = dt.date.fromisoformat(raw["cycle_start"])
            if cycle.weekday() != 0:
                return None
            snapshot = raw["snapshot"]
            stamp = snapshot["fetched_at"]
            if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
                return None
            filename = raw["image_name"]
            if (
                not isinstance(filename, str)
                or Path(filename).name != filename
                or "/" in filename
                or "\\" in filename
                or not filename.startswith(f"weekly-{cycle}-")
                or not filename.endswith((".png", ".jpg"))
            ):
                return None
            digest = raw["image_sha256"]
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
            ):
                return None
            ids = {
                aid
                for values in calendar_days(snapshot["calendar"]).values()
                for aid in values
            }
            subjects = snapshot["subjects"]
            if not isinstance(subjects, dict):
                return None
            for key, value in subjects.items():
                if (
                    not isinstance(value, dict)
                    or not valid_id(value.get("id"))
                    or key != str(value["id"])
                    or value["id"] not in ids
                ):
                    return None
            data = build_weekly_data(
                snapshot, dt.datetime.combine(cycle, dt.time(1), BEIJING)
            )
            return raw if data.count else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError, WeeklyError):
            return None

    async def _saved_wall(self, state: dict, cycle: dt.date) -> WallResult:
        path = self.data_dir / "images" / state["image_name"]
        try:
            stamp, _ = await asyncio.to_thread(
                _inspect_poster, path, state["image_sha256"], self._stamp
            )
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            # Keep the frozen snapshot but never return the damaged artifact,
            # even if saving its replacement fails.
            self._artifact = None
            self._stamp = None
            return await self._publish(cycle)

        if self._artifact is None:
            data = await asyncio.to_thread(
                build_weekly_data,
                state["snapshot"],
                dt.datetime.combine(cycle, dt.time(1), BEIJING),
            )
            self._artifact = WallResult(path.absolute(), data)
        self._stamp = stamp
        return self._artifact

    async def _fetch_snapshot(self) -> dict:
        calendar = await self._json("/calendar")
        days = calendar_days(calendar)
        ids = sorted({aid for values in days.values() for aid in values})
        sem = asyncio.Semaphore(5)

        async def fetch_one(aid: int) -> tuple[str, dict | None]:
            async with sem:
                try:
                    body = await self._json(f"/v0/subjects/{aid}")
                    if (
                        not isinstance(body, dict)
                        or not valid_id(body.get("id"))
                        or body["id"] != aid
                    ):
                        raise WeeklyError("条目详情格式无效。")
                    # Keep only fields used by filtering and rendering.
                    return str(aid), {
                        key: body.get(key)
                        for key in (
                            "id",
                            "type",
                            "platform",
                            "meta_tags",
                            "date",
                            "infobox",
                            "name",
                            "name_cn",
                            "rating",
                            "images",
                        )
                    }
                except WeeklyError as exc:
                    self.log.warning("[BGM周历] 条目 %s 暂缺：%s", aid, exc)
                    return str(aid), None

        pairs = await asyncio.gather(*(fetch_one(aid) for aid in ids))
        subjects = {key: value for key, value in pairs if value is not None}
        if ids and not subjects:
            raise WeeklyError(
                "暂时无法获取 BGM 条目详情，未能筛选日本 TV 动画，请稍后重试。"
            )
        snapshot = {
            "version": 1,
            "fetched_at": self.clock(),
            "calendar": calendar,
            "subjects": subjects,
        }
        return snapshot

    def _read_cover(self, path: Path) -> Path | None:
        try:
            if (
                0 <= self.clock() - path.stat().st_mtime < COVER_TTL
                and path.stat().st_size <= MAX_BYTES
            ):
                if valid_image(path.read_bytes()):
                    return path
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    async def _download_covers(self, data: WeeklyData) -> dict[int, Path]:
        items = {item.id: item for day in data.days for item in day}
        sem = asyncio.Semaphore(5)

        async def fetch(item):
            if not item.cover_url:
                return item.id, None
            digest = hashlib.sha256(item.cover_url.encode()).hexdigest()[:16]
            path = self.data_dir / "covers" / f"{item.id}-{digest}.img"
            async with sem:
                cached = await asyncio.to_thread(self._read_cover, path)
                if cached is not None:
                    return item.id, cached
                try:
                    content = await self._request(item.cover_url, is_api=False)
                    if not await asyncio.to_thread(valid_image, content):
                        raise WeeklyError("封面内容无效。")
                    await asyncio.to_thread(atomic_write, path, content)
                    return item.id, path
                except (WeeklyError, OSError):
                    self.log.warning("[BGM周历] 封面 %s 获取失败，使用占位图", item.id)
                    return item.id, None

        pairs = await asyncio.gather(*(fetch(item) for item in items.values()))
        return {aid: path for aid, path in pairs if path is not None}

    def _cleanup(self) -> None:
        for subdir, ttl in (("covers", COVER_TTL), ("images", 30 * 86400)):
            folder = self.data_dir / subdir
            if folder.exists():
                for path in folder.iterdir():
                    try:
                        if (
                            subdir == "images"
                            and self._state is not None
                            and path.name == self._state["image_name"]
                        ):
                            continue
                        if path.is_file() and self.clock() - path.stat().st_mtime > ttl:
                            path.unlink()
                    except OSError:
                        pass

    async def _build(self) -> WallResult:
        now = dt.datetime.fromtimestamp(self.clock(), BEIJING)
        cycle = publication_week(now)
        if self._state is None:
            self._state = await asyncio.to_thread(self._load_state)
        if self._state is None:
            return await self._publish(cycle)

        saved_cycle = dt.date.fromisoformat(self._state["cycle_start"])
        if saved_cycle == cycle:
            return await self._saved_wall(self._state, saved_cycle)

        if self.clock() >= self._retry_at:
            try:
                fresh = await self._publish(cycle)
            except Exception as exc:
                self._retry_at = self.clock() + REFRESH_RETRY
                self.log.warning(
                    "[BGM周历] 新一周更新失败，尝试使用上次海报：%s", type(exc).__name__
                )
            else:
                self._retry_at = 0.0
                return fresh

        # Recheck after a potentially slow refresh, including during backoff.
        # Repairing the previous week must not reset this week's retry timer.
        fallback = await self._saved_wall(self._state, saved_cycle)
        return replace(fallback, refresh_failed=True)

    async def _publish(self, cycle: dt.date) -> WallResult:
        # If a current poster was deleted/damaged, rebuild from that week's frozen
        # snapshot, instead of changing the week's catalogue or scores.
        snapshot = (
            self._state["snapshot"]
            if self._state is not None and self._state["cycle_start"] == str(cycle)
            else await self._fetch_snapshot()
        )
        data = build_weekly_data(
            snapshot, dt.datetime.combine(cycle, dt.time(1), BEIJING)
        )
        if data.count == 0:
            if data.missing_details:
                raise WeeklyError(
                    "条目详情不完整，暂未找到符合条件的日本 TV 动画，请稍后重试。"
                )
            raise WeeklyError("BGM 当前放送日历中没有符合本周条件的日本 TV 动画。")
        await asyncio.to_thread(self._cleanup)
        covers = await self._download_covers(data)
        path = self.data_dir / "images" / f"weekly-{cycle}-{uuid.uuid4().hex[:16]}.png"
        try:
            path = await asyncio.to_thread(render_wall, data, covers, path)
        except Exception as exc:
            self.log.exception("[BGM周历] 海报渲染失败")
            raise WeeklyError(
                "海报生成失败，请检查插件字体文件和数据目录权限。"
            ) from exc
        try:
            stamp, digest = await asyncio.to_thread(_inspect_poster, path)
            state = {
                "version": 2,
                "cycle_start": str(cycle),
                "image_name": path.name,
                "image_sha256": digest,
                "snapshot": snapshot,
            }
            await asyncio.to_thread(
                atomic_write,
                self.data_dir / "weekly-wall.json",
                json.dumps(state, ensure_ascii=False).encode(),
            )
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise WeeklyError(
                "周海报缓存保存失败，请检查图片文件和数据目录权限。"
            ) from exc
        self._state = state
        self._artifact = WallResult(path.absolute(), data)
        self._stamp = stamp
        return self._artifact
