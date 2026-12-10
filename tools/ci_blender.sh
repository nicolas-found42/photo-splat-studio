#!/usr/bin/env bash
set -euo pipefail

runner_temp=$1
proof_dir=$2
cache="$runner_temp/studio-blender-cache"
mountpoint="$runner_temp/studio-blender-mount"
release_dir="$runner_temp/studio-blender-release"
archive_name=blender-5.3.1-macos-arm64.dmg
archive="$cache/$archive_name"
expected=06033f8b57a87dc29cd93ad0046cb9b8aabfdcc7f03414bf31d652670da7288f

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
detach_blender_image() {
  local delay
  for delay in 0 1 2 4 8; do
    sleep "$delay"
    if hdiutil detach "$mountpoint"; then
      return 0
    fi
  done
  return 1
}

# Blender can leave the disk busy briefly after a background process exits.
# Copy the verified app and eject its read-only volume before running it.
hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$mountpoint" "$archive"
trap 'detach_blender_image' EXIT
ditto "$mountpoint/Blender.app" "$runner_temp/Studio Test Blender.app"
detach_blender_image
trap - EXIT

blender="$runner_temp/Studio Test Blender.app/Contents/MacOS/Blender"
export BLENDER_USER_RESOURCES="$runner_temp/studio-blender-profile"
mkdir -p "$BLENDER_USER_RESOURCES"
"$blender" --version
zip="$release_dir/photo-splat-studio-blender.zip"
"$blender" --command extension build --source-dir blender_extension --output-filepath "$zip"
"$blender" --command extension validate "$zip"
"$blender" --offline-mode --command extension install-file --repo user_default --enable "$zip"
"$blender" --offline-mode --background --python-exit-code 1 --python tools/ci_blender.py -- "$proof_dir"
