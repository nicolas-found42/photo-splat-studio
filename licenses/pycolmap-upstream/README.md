# PyCOLMAP 4.2.1 source bundle

The worker redistributes the CPython 3.13 PyCOLMAP wheels on Apple Silicon, Windows x64, and Linux x64. The [PyCOLMAP release workflow](https://github.com/colmap/colmap/actions/runs/36578853312/attempts/1) and the wheel attestations associate all three wheels with COLMAP commit `bd1fcf654d2dd8fefa1466999c190a246f83f4b9`. Each exact wheel digest, the resolved upstream vcpkg triplet and every source archive digest are in [source-lock.json](source-lock.json).

The wheel's BSD notice covers COLMAP. All three upstream build plans enable Ceres with SuiteSparse, including CHOLMOD MatrixOps and Supernodal and SPQR. These are the GPL-enabled variants from SuiteSparse v7.13.0. The SuiteSparse license texts accompany this file. The three `*-vcpkg-plan.txt` files record the resolved port versions, features and recipe tree identifiers from that release run. The source archive includes the upstream COLMAP checkout, its build workflow and scripts, the configured COLMAP build inputs, the vcpkg baseline's port recipes and patches, and the downloaded dependency source archives. Source assets with available recipe hashes were checked against the pinned vcpkg registry and COLMAP overlays. Host build programs in upstream proprietary/system environments are obtained through the upstream instructions.

Platform-specific native dependencies

- **macOS arm64.** The wheel repair log copied Homebrew's arm64 Sonoma OpenMP 23.1.0 library to `pycolmap/.dylibs/libomp.dylib`. This archive contains the installed bottle's `libomp.rb` build formula and the exact LLVM release source tarball with the formula's SHA-256. The code license is included. The static vcpkg sources include the macOS-only `sse2neon` port.
- **Windows x64.** The repaired wheel carries CHOLMOD, SPQR and its other native libraries in `pycolmap.libs`. Its GCC and Fortran inputs are the MSYS2 15.2.0-8 source release, and the CRT/Winpthreads inputs are the exact MSYS2 13.0.0.r391.g848cce552-1 source release. These archives include the respective package recipes and patches. Microsoft's Visual C++ redistributable has separate vendor terms. [Visual C++ redistribution](https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files)
- **Linux x64.** The exact upstream manylinux image supplied the GCC 8.5.0-28.el8_10.alma.1 runtimes. Their original hashes have the same prefixes that auditwheel used in the wheel's three native sidecar names. `manylinux-runtime.log` records all three original names, SHA-256 and exact source RPM. The archive includes both that source RPM and the GCC Toolset 12 compiler source RPM used by the release job.

## Get the source

Open the [Photo Splat Studio release page](https://github.com/nicolas-found42/photo-splat-studio/releases) for the version of the installed application. Fetch the PyCOLMAP source archive and its SHA-256 from the same release as the binary package. Extract the archive with any tar utility. Read `documentation/source-lock.json` for each archived filename, platform wheel digest and upstream source URL. Provide the matching source archive as a direct public attachment, without relying on a written offer.

## Rebuild inputs

1. Extract the pinned COLMAP archive. Its `.github/workflows/build-pycolmap.yml`, `pyproject.toml`, `vcpkg-configuration.json`, `cmake/vcpkg/ports`, and `python/ci` directories contain the upstream wheel commands and platform overlays.
2. Use the relevant compiler and triplet from the recorded job. Observe its `CUDA_ENABLED=OFF`, `ONNX_ENABLED=OFF`, GUI, CGAL and LSD settings, and its target CPython ABI. The sources tar includes the versioned dependency archives under the same names as vcpkg's release downloads. Populate `VCPKG_DOWNLOADS` with those files to use them without fresh downloads.
3. Use the archived vcpkg registry manifest and patches with the exact upstream baseline. A normal upstream rebuild resolves that baseline through the vcpkg Git registry. For a local archive-only build, use the extracted pinned port tree and COLMAP overrides as overlay ports. The archived MSYS2 source packages, AlmaLinux source RPMs and Homebrew formula record the relevant runtime build inputs. The supplied logs and manifests document the build, and byte-identical wheel regeneration has not been measured.

## Prepare the release attachment

Run `python tools/build_corresponding_source.py --project-ref <candidate-tag>` from the project checkout. The script verifies all source SHA-256 values and optionally archives tracked project source from that exact candidate ref. An already populated cache can be supplied using `--cache`. Attach the generated `pycolmap-4.2.1-sources.tar` and its printed SHA-256 to each binary release that uses these specific wheels. Verify the public download and checksum before announcing installer availability.

This archive documents the source coverage for PyCOLMAP and the bundled GCC/OpenMP libraries used by that wheel. Other third-party components have their own notices in the worker. Pairing the archive with the actual published installer and confirming the release's combined license obligations are separate release steps.
