"""Collect the pinned upstream inputs used by the bundled PyCOLMAP wheels."""

import argparse
import hashlib
import json
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path

from build_worker import ROOT, Download, cached_asset


SOURCE_DIR = ROOT / "licenses" / "pycolmap-upstream"
DEFAULT_CACHE = Path.home() / ".cache" / "photo-splat-studio" / "pycolmap-sources"
DEFAULT_OUTPUT = ROOT / "artifacts" / "pycolmap-4.2.1-sources.tar"


def add_file(archive: tarfile.TarFile, path: Path, name: str) -> None:
    header = tarfile.TarInfo(name)
    header.size = path.stat().st_size
    header.mode = 0o644
    with path.open("rb") as data:
        archive.addfile(header, data)


def build(output: Path, cache: Path, project_ref: str | None) -> None:
    manifest = json.loads((SOURCE_DIR / "source-lock.json").read_text(encoding="utf-8"))
    cache.mkdir(parents=True, exist_ok=True)
    assets = []
    for item in manifest["sources"]:
        asset = Download(item["name"], item["url"], item["sha256"])
        if Path(asset.name).name != asset.name or not asset.url.startswith("https://"):
            raise RuntimeError(f"Invalid source download in source-lock.json: {asset.name}")
        path = cached_asset(asset, cache)
        if path.stat().st_size != item["bytes"]:
            raise RuntimeError(f"Unexpected source archive size: {asset.name}")
        assets.append(path)

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".source-build-", dir=output.parent) as temporary:
        stage = Path(temporary)
        staged_archive = stage / output.name
        project = None
        if project_ref:
            revision = subprocess.check_output(
                ["git", "rev-parse", "--verify", "--end-of-options", f"{project_ref}^{{commit}}"],
                cwd=ROOT, text=True,
            ).strip()
            project = stage / f"photo-splat-studio-{revision}.tar.gz"
            subprocess.run(
                ["git", "archive", "--format=tar.gz", f"--prefix=photo-splat-studio-{revision}/",
                 f"--output={project}", revision],
                cwd=ROOT, check=True,
            )
        with tarfile.open(staged_archive, "w", format=tarfile.PAX_FORMAT) as archive:
            for path in sorted(SOURCE_DIR.iterdir()):
                if path.is_file():
                    add_file(archive, path, f"documentation/{path.name}")
            for asset in sorted(assets):
                add_file(archive, asset, f"sources/{asset.name}")
            if project:
                add_file(archive, project, f"sources/{project.name}")
        os.replace(staged_archive, output)

    with output.open("rb") as data:
        digest = hashlib.file_digest(data, "sha256").hexdigest()
    print(f"{digest}  {output.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="Verified source archive cache.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Output source tar path.")
    parser.add_argument("--project-ref", help="Also include tracked project source from this Git tag or commit.")
    args = parser.parse_args()
    try:
        build(args.output.expanduser().resolve(), args.cache.expanduser().resolve(), args.project_ref)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Source archive build failed: {error}\n")


if __name__ == "__main__":
    main()
