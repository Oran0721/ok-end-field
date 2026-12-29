"""Install just the verified MapNavigator data and inference runtime, without starting MaaEnd."""

import argparse
import hashlib
import json
import shutil
import tempfile
import urllib.request
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "src/nav/maaend_current/locator/resources.json"
# This release contains byte-identical blobs from the pinned MaaEnd and MaaEnd-AI trees.
# Only paths in MANIFEST are extracted. No release navigation binaries are used.
URL = "https://github.com/MaaEnd/MaaEnd/releases/download/v3.7.0/MaaEnd-win-x86_64-v3.7.0.zip"
ARCHIVE_SHA256 = "841e6f7bf3ec8208a1f677a0bf3de1696dada685917554227ece66d172121d55"


def validate(root, manifest):
    for name, expected in manifest.items():
        path = root / name
        if path.suffix == ".json":
            digest = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        else:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected:
            raise ValueError(f"文件版本不符，{path}")


def install(root, archive=None):
    manifest = json.loads(MANIFEST.read_bytes())
    destination = root / "data/maaend_navigation/b7c5f435"
    if destination.exists():
        validate(destination, manifest)
        return destination
    for cache in (root / "data/combat_720p/v3.7.0", root / "data/maaend/v3.7.0"):
        if cache.is_dir():
            try:
                validate(cache, manifest)
            except (OSError, ValueError):
                continue
            return cache
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        work = Path(temp)
        if archive is None:
            archive = work / "resources.zip"
            with urllib.request.urlopen(URL, timeout=120) as response, archive.open("xb") as output:
                while chunk := response.read(1024 * 1024):
                    if output.tell() + len(chunk) > 337818474:
                        raise ValueError("资源压缩包长度异常")
                    output.write(chunk)
        staged = work / "verified"
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != ARCHIVE_SHA256:
                raise ValueError("资源压缩包校验失败")
            with ZipFile(stream) as package:
                for name in manifest:
                    file = staged / name
                    file.parent.mkdir(exist_ok=True, parents=True)
                    with package.open(name) as source, file.open("xb") as output:
                        shutil.copyfileobj(source, output)
        validate(staged, manifest)
        staged.rename(destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="离线使用已下载的 MaaEnd-win-x86_64-v3.7.0.zip")
    print(f"MapNavigator 资源校验通过，{install(ROOT, parser.parse_args().archive)}")
