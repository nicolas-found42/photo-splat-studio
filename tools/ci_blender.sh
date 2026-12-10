#!/usr/bin/env bash
set -euo pipefail

runner_temp=$1
proof_dir=$2
cache="$runner_temp/studio-blender-cache"
mountpoint="$runner_temp/studio-blender-mount"
release_dir="$runner_temp/studio-blender-release"
archive_name=blender-5.3.0-macos-arm64.dmg
archive="$cache/$archive_name"
expected=2d802b54766741e612cead50b03ebbc8eb64dadc71eda932573d256b8a784720

mkdir -p "$cache" "$mountpoint" "$release_dir"
if [[ ! -f "$archive" ]]; then
  curl --fail --location --retry 3 --max-time 180 \
    "https://download.blender.org/release/Blender5.3/$archive_name" -o "$archive.partial"
  mv "$archive.partial" "$archive"
fi
(
  cd "$cache"
  printf '%s  %s\n' "$expected" "$archive_name" | shasum -a 256 -c -
)
hdiutil attach -readonly -nobrowse -mountpoint "$mountpoint" "$archive"
trap 'hdiutil detach "$mountpoint"' EXIT

blender="$mountpoint/Blender.app/Contents/MacOS/Blender"
export BLENDER_USER_RESOURCES="$runner_temp/studio-blender-profile"
mkdir -p "$BLENDER_USER_RESOURCES"
"$blender" --version
zip="$release_dir/photo-splat-studio-blender.zip"
"$blender" --command extension build --source-dir blender_extension --output-filepath "$zip"
"$blender" --command extension validate "$zip"
"$blender" --offline-mode --command extension install-file --repo user_default --enable "$zip"
"$blender" --offline-mode --background --python-exit-code 1 --python tools/ci_blender.py -- "$proof_dir"
