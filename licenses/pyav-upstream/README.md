# PyAV and FFmpeg corresponding source

Photo Splat Studio bundles PyAV 19.0.2 and shared libraries from FFmpeg 9.0.2. PyAV's Python binding is BSD-3-Clause. The wheel's BSD metadata covers the binding. The FFmpeg libraries and their bundled codec libraries carry separate license terms.

All three wheels include x264 and x265 under GPL-2.0-or-later. Their GPL notices and FFmpeg's GPL and LGPL notices are in this directory. PyAV's FFmpeg vendor recipe changes FFmpeg's license classification of those two libraries, so the embedded LGPL string alone does not describe the terms of all the code being redistributed. The project release uses the GNU GPL version 3 or later for its own source code. Refer to each component's own license in the corresponding source archive.

Get `photo-splat-studio-sources.tar` from the [binary's matching release](https://github.com/nicolas-found42/photo-splat-studio/releases). Run this command from the project checkout with the release tag set in `RELEASE_TAG`.

```sh
python tools/build_corresponding_source.py --project-ref "$RELEASE_TAG" --output artifacts/photo-splat-studio-sources.tar
```

The builder verifies every source archive's SHA-256 and byte count. It stores the video sources under `sources/pyav/` with the source inventory, license texts, and configure flags under `documentation/pyav/`. It also includes the PyCOLMAP sources and the project code at the supplied tag.

## How the wheel sources correspond

- [PyAV 19.0.2 release](https://github.com/PyAV-Org/PyAV/releases/tag/v19.0.2) supplies the Windows x64, Linux x64, and macOS arm64 wheels. Their hashes and native file inventories are in `source-lock.json`. The pinned PyAV Git tree includes its wheel assembly workflows and the FFmpeg version reference. The PyPI source distribution also includes generated C.
- [PyAV FFmpeg 9.0.2-1 vendor recipe](https://github.com/PyAV-Org/pyav-ffmpeg/tree/bac889417e26be29615cb6a3f38318151fed55cd) includes the complete build scripts and patches. Use `scripts/pkg.py`, `scripts/build-ffmpeg.py`, `.github/workflows/build-ffmpeg.yml`, and `patches/` in that archive together with the source inputs. Compare the resulting configuration against the corresponding `ffmpeg-*-configure.txt` from the pinned wheel. The separate `FFmpeg-upstream-configure.patch` is a copy of the vendor's FFmpeg patch.
- The pinned source archives contain FFmpeg, x264, x265, the LAME fork, Opus, dav1d, SVT-AV1, libvpx, libwebp, and VMAF, plus the platform-dependent ALSA, GnuTLS, Nettle, GMP, libunistring, libvpl, and supporting headers and tools named by the vendor recipe. The LAME archive is pinned at commit `3ffd14f5531e0e5078e31eba4b2fb6ccc277b843` after the upstream repository rename. Its source tree was compared with the archive used by the vendor build. All 91 entries beneath the archive root matched by path, content, mode, and link target. For the vendor recipe, place this archive in `source/lamer-3.101.0.tar.gz` and set the lamer package SHA-256 in `scripts/pkg.py` to the value for the bwlame archive in `source-lock.json` before running `scripts/grab.py`.
- The [published vendor build logs](https://github.com/PyAV-Org/pyav-ffmpeg/actions/runs/35461333227) show the Windows GCC, MinGW-w64 runtime, libiconv, and zlib package versions. The matching MSYS2 source archives are included. The Linux x64 build used `quay.io/pypa/manylinux_2_28_x86_64@sha256:53390351aeb4688114b02c36a23b3e6ce1166ee9b7afc5df1a4f776354fc764c`. The archive includes the Linux image's source RPMs for libxcb, libXau, libdrm, libpciaccess, and zlib. FFmpeg also uses the host operating-system loader and GPU drivers.

The archive supplies the upstream source and build inputs used for the packaged wheels. It records checksums for identifying the published wheel bytes and sources for rebuilding.
