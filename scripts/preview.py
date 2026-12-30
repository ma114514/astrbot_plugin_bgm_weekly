"""Generate a real Bangumi preview without installing AstrBot."""

# SPDX-License-Identifier: AGPL-3.0-or-later
import argparse
import asyncio
import json
import logging
import shutil
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_DIR.parent))


async def preview(args) -> None:
    from astrbot_plugin_bgm_weekly.service import Settings, WeeklyService

    service = WeeklyService(
        args.data_dir,
        Settings.from_config(
            {
                "proxy": args.proxy,
                "request_timeout": args.timeout,
                "max_retries": 3,
            }
        ),
    )
    try:
        print("正在获取 BGM 日历、条目详情和封面；首次生成约需 2–5 分钟。", flush=True)
        result = await service.get_wall()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        output = args.output.with_suffix(result.path.suffix)
        shutil.copyfile(result.path, output)
        report = {
            "source": "https://api.bgm.tv/calendar",
            "week_start": str(result.data.start),
            "week_end": str(result.data.end),
            "fetched_at": result.data.fetched_at,
            "count": result.data.count,
            "missing_details": result.data.missing_details,
            "stale": result.data.stale,
            "covers_downloaded": len(list((args.data_dir / "covers").glob("*.img"))),
            "days": [
                [
                    {"id": item.id, "title": item.title, "score": item.score}
                    for item in day
                ]
                for day in result.data.days
            ],
        }
        output.with_suffix(".json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"图片：{output.resolve()}", flush=True)
        print(
            f"本周：{result.data.start} 至 {result.data.end}，共 {result.data.count} 部",
            flush=True,
        )
        print("七日数量：", [len(day) for day in result.data.days], flush=True)
        if result.data.note:
            print(result.data.note, flush=True)
    finally:
        await service.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proxy", default="", help="可选 HTTP/SOCKS5 代理")
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--data-dir", type=Path, default=PLUGIN_DIR / ".preview-cache")
    parser.add_argument(
        "--output",
        type=Path,
        default=PLUGIN_DIR.parent / "astrbot_plugin_bgm_weekly-preview",
    )
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(preview(parser.parse_args()))
