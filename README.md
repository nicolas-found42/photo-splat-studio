# Photo Splat Studio

Turn photos of a still object or room into a Gaussian splat you can open in Blender. Use one photo for a limited-view depth preview. Use overlapping photos taken from different positions for a reconstruction you can move around. Photo processing runs on your computer, including camera recovery and training.

**[Download the desktop app, Blender extension, and sample photos](https://github.com/nicolas-found42/photo-splat-studio/releases/tag/v0.1.0)**

![Studio photo selection and captured bowl comparison](docs/screenshots/studio.png)

## Install

| Your computer | Download from the app release | Open it |
| --- | --- | --- |
| Windows x64 | `photo-splat-studio-windows-x64-setup.exe` | Run the installer, then open **Photo Splat Studio** from Start. |
| Apple Silicon Mac | `photo-splat-studio-macos-arm64.dmg` | Open the disk image, drag the app into Applications, then launch it from Applications. |
| Ubuntu 24.04 x64 | `photo-splat-studio-linux-x64.deb` | Open the package in your software installer. |

The app includes its depth model and worker. One-photo previews use the CPU. Multi-photo training requires a compatible local graphics driver for Brush (Metal on Apple Silicon, Vulkan on Windows and Linux). Install Blender **5.3.1 or later** to view the output. If you have several versions installed, choose a compatible Blender in the app. [Download Blender](https://www.blender.org/download/)

## Try the sample first

1. Download and extract **Sample-Photos-Bowl.zip** from the app release.
2. In Studio, use the photo picker to select **one** image from the extracted Photos folder. Choose **Object** and create the preview. Once it finishes, choose **Open in Blender**. Begin at the photographed angle. A small side-to-side move gives a sense of depth. Larger moves reveal gaps.
3. Start a new job, select **all 47 photos** in the folder, and use **Object** and **Standard**. The app estimates the camera positions and trains a splat. This takes longer than a preview. Check **History** for progress and capture warnings.
4. Open the completed reconstruction in Blender. The photographed table is part of the capture. Save the Blender scene as a `.blend` file, or use Studio’s folder action to find the original Gaussian `.ply`.

![Completed single-photo and multi-photo sample jobs with coverage warnings](docs/screenshots/history.png)

## Work inside Blender

Open the desktop app once from its installed location. In Blender, open **Edit → Preferences → Get Extensions**, use the menu at the upper right, select **Install from Disk**, and choose the **Blender extension ZIP** from the release. Keep the ZIP intact. Open the 3D Viewport, press **N**, and select **Splat Studio**.

Select photos in the sidebar to start a job, or choose a completed Studio job and import it into the current scene. Both interfaces read the same job history. The standalone **Open in Blender** action works without installing the sidebar extension.

## Capture your own subject

- **Object.** Keep the subject still and move around it. Keep recognizable details in neighboring shots, take a second ring at a different height, and include the back if you want to see it. The worker also reconstructs visible surroundings.
- **Room.** Walk through the room with the camera facing overlapping details. Include doorframes, textured furnishings and corners. Turning in place gives little information about depth. Blank walls, reflective surfaces and moving people often leave gaps.
- **Photos.** Start with JPEG, PNG, WebP, TIFF, or BMP. Export HEIC, RAW and unsupported formats as JPEG. Keep the original files in place until the job finishes. Multiple crops of one exposure cannot supply the missing viewpoints.
- **Quality.** Start with Standard to inspect coverage. High spends more time on the selected capture. Missing geometry usually benefits more from additional viewpoints. The [held-out room and object comparisons](docs/research/results/README.md) show this difference.

## Develop on a Mac

Use native Python 3.13, Node 24, a Rust toolchain and the host's Tauri build prerequisites. The build scripts verify the model and Brush downloads against pinned SHA-256 hashes. The installed application processes photos offline. The native CI workflow builds Windows x64 packages from the same source on GitHub-hosted Windows.

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r worker/requirements-build-macos-arm64.lock
python tools/build_worker.py
npm ci --prefix desktop
npm run --prefix desktop tauri -- build --bundles app
```

On a source checkout, run the worker regression tests with `PYTHONPATH=worker python -m unittest discover -s worker/tests -v`. Packaged previews and real Blender imports have separate integration checks. See the [native workflow](.github/workflows/native-packages.yml), [engine and platform research](docs/research/photo-to-gaussian-splats.md), [measurements](docs/research/evidence.json), and [dependency notices](licenses/THIRD-PARTY-NOTICES.txt).
