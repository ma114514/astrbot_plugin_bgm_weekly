"""Install the release ZIP and send this week's preview through a local OneBot peer."""

import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

NAME = "astrbot_plugin_bgm_weekly"


async def exercise(root: Path, archive: Path, cache: Path):
    from aiocqhttp import Event
    from aiocqhttp.api_impl import ResultStore
    from astrbot import __version__
    from astrbot.api.star import Context
    from astrbot.core import astrbot_config as config
    from astrbot.core import db_helper, sp
    from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.scheduler import PipelineScheduler
    from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import (
        AiocqhttpAdapter,
    )
    from astrbot.core.provider.manager import ProviderManager
    from astrbot.core.star.star_manager import PluginManager
    from astrbot.core.umop_config_router import UmopConfigRouter
    from astrbot.core.utils.metrics import Metric

    assert __version__ == "4.28.0"
    dest = root / "data" / "plugin_data" / NAME
    dest.mkdir(parents=True)
    shutil.copyfile(cache / "weekly-wall.json", dest / "weekly-wall.json")
    state = json.loads((dest / "weekly-wall.json").read_text(encoding="utf-8"))
    name = state["image_name"]
    assert name == Path(name).name and name.startswith("weekly-")
    (dest / "images").mkdir()
    shutil.copyfile(cache / "images" / name, dest / "images" / name)
    if (cache / "covers").is_dir():
        shutil.copytree(cache / "covers", dest / "covers")
    received = []

    class Peer:
        async def send(self, data):
            op = json.loads(data)
            params = op["params"]
            for segment in params.get("message", []):
                if segment["type"] != "image":
                    continue
                uri = segment["data"]["file"]
                assert uri.startswith("base64://")
                content = base64.b64decode(uri.removeprefix("base64://"), validate=True)
                assert hashlib.sha256(content).hexdigest() == state["image_sha256"]
                with Image.open(io.BytesIO(content)) as image:
                    image.load()
                    assert image.width == 2240 and image.height > 1000
                    print(op["action"], image.format, image.size, len(content), "bytes")
                received.append(
                    (op["action"], params.get("group_id"), params.get("user_id"))
                )
            asyncio.get_running_loop().call_soon(
                ResultStore.add,
                {
                    "status": "ok",
                    "retcode": 0,
                    "data": {"message_id": len(received)},
                    "echo": op["echo"],
                },
            )

    config["wake_prefix"] = ["/"]
    config["provider_settings"]["enable"] = False
    config["platform_settings"]["rate_limit"]["count"] = 0
    router = UmopConfigRouter(sp)
    await router.initialize()
    profiles = AstrBotConfigManager(config, router, sp)
    await profiles.initialize()
    adapter = AiocqhttpAdapter(
        {"id": "local-qq", "ws_reverse_host": "localhost", "ws_reverse_port": 0},
        {},
        asyncio.Queue(),
    )
    adapter.bot._wsr_api_clients["11"] = Peer()
    personas = SimpleNamespace(default_persona="")
    context = Context(
        asyncio.Queue(),
        config,
        db_helper,
        ProviderManager(profiles, db_helper, personas),
        SimpleNamespace(platform_insts=[adapter]),
        Mock(),
        Mock(),
        personas,
        profiles,
        Mock(),
        Mock(),
    )
    manager = PluginManager(context, config)
    manager.reserved_plugin_path = str(root / "no-builtins")
    copy = root / archive.name
    shutil.copyfile(archive, copy)

    async def dispatch(kind, message_id):
        text = "/本周新番"
        raw = {
            "time": int(time.time()),
            "self_id": 11,
            "post_type": "message",
            "message_type": kind,
            "sub_type": "normal" if kind == "group" else "friend",
            "message_id": message_id,
            "user_id": 22,
            "sender": {"user_id": 22, "nickname": "测试"},
            "message": [{"type": "text", "data": {"text": text}}],
            "raw_message": text,
        }
        if kind == "group":
            raw["group_id"] = 123
        message = await adapter.convert_message(Event(raw))
        await scheduler.execute(adapter.create_event(message))

    with (
        patch.object(Metric, "upload", new=AsyncMock()),
        patch(
            "httpx.AsyncClient.stream",
            side_effect=AssertionError("Unexpected network request"),
        ) as network,
    ):
        await manager.install_plugin_from_file(str(copy))
        meta = context.get_registered_star(NAME)
        try:
            assert meta.activated and meta.star_cls._service is not None
            assert meta.name == NAME and meta.version == "v1.1.2"
            assert Path(meta.module.__file__).is_relative_to(root / "data/plugins")
            assert meta.config["proxy"] == ""
            scheduler = PipelineScheduler(
                PipelineContext(config, manager, "default", db_helper)
            )
            await scheduler.initialize()
            await dispatch("group", 1)
            assert received == [("send_group_msg", 123, None)], received
            # Damage the in-memory hit without changing its length. Two actual
            # command invocations must share one redraw of the frozen snapshot.
            service = meta.star_cls._service
            module = sys.modules[type(service).__module__]
            poster = dest / "images" / name
            with poster.open("r+b") as stream:
                stream.write(b"damaged")
            with patch.object(
                module, "render_wall", wraps=module.render_wall
            ) as render:
                await asyncio.gather(dispatch("group", 2), dispatch("private", 3))
                render.assert_called_once()
                assert len(received) == 3, received
                assert ("send_group_msg", 123, None) in received[1:]
                assert ("send_private_msg", None, 22) in received[1:]
                await dispatch("group", 4)
                assert received[3:] == [("send_group_msg", 123, None)], received
                render.assert_called_once()
            repaired = json.loads(
                (dest / "weekly-wall.json").read_text(encoding="utf-8")
            )
            assert repaired["snapshot"] == state["snapshot"]
            assert repaired["image_sha256"] == state["image_sha256"]
            assert repaired["image_name"] != name
            assert await manager.reload(NAME) == (True, None)
            await dispatch("private", 5)
            assert received[4:] == [("send_private_msg", None, 22)], received
            after_reload = json.loads(
                (dest / "weekly-wall.json").read_text(encoding="utf-8")
            )
            assert after_reload == repaired
            network.assert_not_called()
        finally:
            await manager.turn_off_plugin(NAME)


async def run(root, archive, cache):
    from astrbot.core import db_helper, sp

    try:
        await db_helper.initialize()
        await sp.initialize()
        await asyncio.wait_for(exercise(root, archive, cache), timeout=60)
    finally:
        await sp.close()
        await db_helper.engine.dispose()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for folder in ("plugins", "config"):
            (root / "data" / folder).mkdir(parents=True)
        os.environ["ASTRBOT_ROOT"] = directory
        sys.path.insert(0, directory)
        asyncio.run(run(root, Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))
    print(
        "AstrBot 4.28.0 ZIP installation, single repair, group/private delivery and reload passed."
    )
