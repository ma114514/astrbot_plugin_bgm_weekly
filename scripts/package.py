"""Build an AstrBot ZIP containing source, bundled font and licenses."""

# SPDX-License-Identifier: AGPL-3.0-or-later
import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.search(
    r"^version:\s*(v\d+\.\d+\.\d+)\s*$",
    (ROOT / "metadata.yaml").read_text(),
    re.MULTILINE,
).group(1)
PLUGIN = "astrbot_plugin_bgm_weekly"
FILES = (
    "__init__.py",
    "main.py",
    "models.py",
    "pillow_helpers.py",
    "renderer.py",
    "schedule.py",
    "service.py",
    "metadata.yaml",
    "_conf_schema.json",
    "requirements.txt",
    "LICENSE",
    "README.md",
    "CHANGELOG.md",
    "THIRD_PARTY.md",
    "VERIFICATION.md",
    "fonts/NotoSansCJKsc-Regular.otf",
    "fonts/OFL.txt",
    "licenses/Apache-2.0.txt",
)


def package(output: Path) -> None:
    files = {f"{PLUGIN}/{name}": ROOT / name for name in FILES}
    for folder in ("scripts", "tests"):
        for path in sorted((ROOT / folder).glob("*.py")):
            files[f"{PLUGIN}/{folder}/{path.name}"] = path
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w") as archive:
        for name, path in files.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o100644 << 16
            archive.writestr(
                info,
                path.read_bytes(),
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            )
    with zipfile.ZipFile(output) as archive:
        if (
            archive.testzip()
            or archive.namelist() != list(files)
            or any(
                archive.read(name) != path.read_bytes() for name, path in files.items()
            )
        ):
            raise RuntimeError("ZIP contents differ from source")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(".zip.sha256").write_text(
        f"{digest}  {output.name}\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "path": str(output.resolve()),
                "files": len(files),
                "bytes": output.stat().st_size,
                "sha256": digest,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT.parent / f"{PLUGIN}-{VERSION}.zip"
    )
    package(parser.parse_args().output)
