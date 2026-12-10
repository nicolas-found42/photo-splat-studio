"""Stage Tauri release artifacts and locate the worker from an installed copy."""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def checked(command):
    subprocess.run(command, check=True, timeout=300)


def only(paths, description):
    matches = sorted(paths)
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one {description}, found {matches!r}")
    return matches[0]


def macos(bundle, output, test_root):
    app = only((bundle / "macos").glob("*.app"), "Tauri .app")
    if not os.environ.get("APPLE_SIGNING_IDENTITY"):
        checked(["codesign", "--force", "--sign", "-", "--timestamp=none", str(app)])
    checked(["codesign", "--verify", "--deep", "--strict", str(app)])
    archive = output / "photo-splat-studio-macos-arm64.zip"
    image = output / "photo-splat-studio-macos-arm64.dmg"
    checked(["ditto", "-c", "-k", "--keepParent", str(app), str(archive)])
    with tempfile.TemporaryDirectory(prefix="photo-splat-dmg-") as directory:
        staged = Path(directory)
        checked(["ditto", str(app), str(staged / app.name)])
        (staged / "Applications").symlink_to("/Applications", target_is_directory=True)
        checked([
            "hdiutil", "create", "-ov", "-volname", "Photo Splat Studio",
            "-srcfolder", str(staged), "-format", "UDZO", str(image),
        ])
    checked(["hdiutil", "verify", str(image)])
    with tempfile.TemporaryDirectory(prefix="photo-splat-dmg-mount-") as directory:
        mount = Path(directory)
        checked(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", str(mount), str(image)])
        try:
            checked(["ditto", str(mount / app.name), str(test_root / app.name)])
        finally:
            checked(["hdiutil", "detach", str(mount)])
    checked(["codesign", "--verify", "--deep", "--strict", str(test_root / app.name)])
    return (
        only(test_root.rglob("photo-splat-worker"), "worker in the app copied from the DMG"),
        test_root / app.name / "Contents" / "MacOS" / "photo-splat-studio",
    )


def windows(bundle, output, test_root):
    installer = only((bundle / "nsis").glob("*.exe"), "Tauri NSIS installer")
    archive = output / "photo-splat-studio-windows-x64-setup.exe"
    shutil.copy2(installer, archive)
    # NSIS requires /D to be last, and treats the unquoted remainder as its path.
    checked(f'"{archive}" /S /D={test_root}')
    return (
        only(test_root.rglob("photo-splat-worker.exe"), "worker installed by NSIS"),
        only(test_root.rglob("photo-splat-studio.exe"), "desktop executable installed by NSIS"),
    )


def linux(bundle, output, test_root):
    package = only((bundle / "deb").glob("*.deb"), "Tauri Debian package")
    archive = output / "photo-splat-studio-linux-x64.deb"
    shutil.copy2(package, archive)
    checked(["dpkg-deb", "--extract", str(archive), str(test_root)])
    return (
        only(test_root.rglob("photo-splat-worker"), "worker in the extracted .deb"),
        test_root / "usr" / "bin" / "photo-splat-studio",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=("macos-arm64", "windows-x64", "linux-x64"))
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--test-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    output = args.output.resolve()
    test_root = args.test_root.resolve()
    output.mkdir(parents=True, exist_ok=True)
    test_root.mkdir(parents=True, exist_ok=False)
    stage = {"macos-arm64": macos, "windows-x64": windows, "linux-x64": linux}[args.target]
    worker, desktop = stage(bundle, output, test_root)
    if not desktop.is_file():
        raise RuntimeError(f"Missing desktop executable: {desktop}")
    print(f"Packaged desktop: {desktop}\nPackaged worker: {worker}")
    if args.manifest:
        assets = {}
        for product in sorted(output.iterdir()):
            if product.is_file():
                with product.open("rb") as stream:
                    assets[product.name] = file_digest(stream, "sha256").hexdigest()
        args.manifest.write_text(
            json.dumps({"platform": args.target, "assets": assets}, indent=2) + "\n",
            encoding="utf-8",
        )
    if environment := os.environ.get("GITHUB_ENV"):
        with open(environment, "a", encoding="utf-8") as stream:
            stream.write(f"PACKAGED_WORKER={worker}\nPACKAGED_DESKTOP={desktop}\n")


if __name__ == "__main__":
    main()
