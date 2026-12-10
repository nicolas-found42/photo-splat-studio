# Photo Splat Studio

Turn photos or a video into a **Gaussian splat** you can open in Blender. Think of a splat as a 3D photograph built from many small, soft shapes. Start with one photo for a preview. Add overlapping angles to cover more of the scene. Studio processes your files on your computer.

**[Download Photo Splat Studio](https://github.com/nicolas-found42/photo-splat-studio/releases/latest)** · **[Read the illustrated guide](https://nicolas-found42.github.io/photo-splat-studio/)** · **[Watch the annotated walkthrough](https://nicolas-found42.github.io/photo-splat-studio/#walkthrough)**

[![Play the annotated walkthrough covering Studio, video import, History, and the Blender sidebar](docs/site/media/walkthrough-poster.webp)](https://nicolas-found42.github.io/photo-splat-studio/#walkthrough)

The walkthrough uses the released app and Blender in isolated headless sessions. It includes on-screen instructions, chapters, and a transcript. [Download the MP4](https://nicolas-found42.github.io/photo-splat-studio/media/walkthrough.mp4) · [Read the transcript](https://nicolas-found42.github.io/photo-splat-studio/#transcript)

## Install

| Computer | File on the release page | How to open it |
| --- | --- | --- |
| Windows x64 | `photo-splat-studio-windows-x64-setup.exe` | Run the installer. Then open **Photo Splat Studio** from Start. |
| Apple Silicon Mac | `photo-splat-studio-macos-arm64.dmg` | Open the disk image. Drag **Photo Splat Studio** into Applications and launch it. |
| Ubuntu 24.04 x64 | `photo-splat-studio-linux-x64.deb` | Open the package in your software installer. |

Install Blender **5.3.1 or later** to see the finished splat. Studio includes its local model and worker. One-photo previews use the CPU. Training from photos or video uses Metal on Apple Silicon or a compatible Vulkan driver on Windows and Linux. [Download Blender](https://www.blender.org/download/) · [Installation guide](https://nicolas-found42.github.io/photo-splat-studio/#start-desktop)

The Windows installer is unsigned and the Mac app uses an ad-hoc signature. If your system displays a publisher message, you can compare the file with the [release checksums](https://github.com/nicolas-found42/photo-splat-studio/releases/latest/download/SHA256SUMS.txt).

## Try the sample first

1. **Get one photo.** Download the bowl sample ZIP and extract it. In **Studio**, click **Choose files** and select any one JPG from the Photos folder. [Download the bowl photos](https://github.com/nicolas-found42/photo-splat-studio/releases/latest/download/Sample-Photos-Bowl.zip)
2. **Create a preview.** Keep **Standard** selected and click **Create preview**. Use the × next to a file to remove it from the draft. **Add files** reopens the picker.
3. **See it in 3D.** When the job finishes, click **Open in Blender**. Start at the recommended camera. A small side-to-side move reveals some depth, and larger moves may expose gaps. If Studio cannot find Blender, click **Choose Blender location**.
4. **Save your work.** Use **File → Save As** in Blender for a `.blend` project. Use **Show output** in Studio to find the original Gaussian `.ply`.

![Studio ready to create a Standard preview from one photo](docs/site/media/one-photo.webp)

### Add more viewpoints

In **History**, select the finished preview and click **Add more views**. Pick the other bowl photos. Studio puts the original photo and the new ones in the draft. Click **Create splat** to submit a new job. The first preview stays in History.

Camera coverage matters more than file count. Move around the scene while keeping recognizable details in neighboring images. Try to photograph each side you want to see. [Guide to adding views](https://nicolas-found42.github.io/photo-splat-studio/#guide-add-views)

![A finished preview in History with the Open in Blender, Show output, and Add more views actions](docs/site/media/history.webp)

### Use a video

In History, click **New splat**, then use **Choose files** to select a video. Add still photos in the same draft if they show overlapping parts of that same scene. Click **Create splat**. Studio selects video frames, estimates cameras, and trains a splat. The completed job shows the selected frame count. [Download the plant sample](https://github.com/nicolas-found42/photo-splat-studio/releases/latest/download/Sample-Video-Plant.zip) · [Video guide](https://nicolas-found42.github.io/photo-splat-studio/#guide-video)

### Check progress or fix a job

Open **History** and select a row for its progress, warnings, and actions. **Cancel job** stops a queued or running job. **Retry** reuses the same inputs after a temporary problem. To improve a capture error, add overlapping views. For an unreadable file, export a fresh copy in a supported format and start with that copy. [Troubleshooting guide](https://nicolas-found42.github.io/photo-splat-studio/#guide-recover)

## Work inside Blender

1. Open the desktop app from its installed location once. Keep the Blender extension ZIP intact. [Download the extension](https://github.com/nicolas-found42/photo-splat-studio/releases/latest/download/photo-splat-studio-blender.zip)
2. In Blender, open **Edit → Preferences → Get Extensions**. Use the upper-right menu and choose **Install from Disk**, then select the extension ZIP.
3. In the 3D Viewport, press **N** and choose **Splat Studio**. Use **Add Photos or Videos**, choose a quality setting, and click **Reconstruct**.
4. Select the finished row under **Studio Jobs** and click **Import Gaussian Splat**. You can use the same list to import a job you created in the desktop app.

![The Splat Studio sidebar inside Blender](docs/site/media/blender-sidebar.webp)

The desktop **Open in Blender** button also works with a standard Blender installation. [Blender quick start](https://nicolas-found42.github.io/photo-splat-studio/#start-blender)

## Capture your own scene

- **Photos.** Move the camera between shots. Keep objects still and preserve overlap. Use light and visible texture where possible.
- **Video.** Walk steadily. Keep the same lens, avoid zooming, and take a shorter clip that covers the area you want to reconstruct.
- **Quality.** Start with **Standard**. Try **High** after you have a set of images that registers well. Check the job’s warnings before adjusting quality.
- **Formats.** Check the list before choosing media. Export HEIC and RAW stills as JPEG. [Format and clip limits](https://nicolas-found42.github.io/photo-splat-studio/#formats)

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

The [one-photo and multi-view quality study](docs/research/quality-from-one-or-more-views.md) shows real before-and-after Blender renders, how adding overlapping views changes the output, and which models were tested.

The [multiview dataset, compact model and paper study](docs/research/testing-diverse-captures.md) covers outdoor captures, video and local feature matching. The [Hugging Face developer study](docs/research/hugging-face-for-photo-splat-studio.md) includes an orbitable public example, depth calibration fixtures, and an offline test on refractive objects.

## License

Photo Splat Studio's original code is licensed under the GNU General Public License, version 3 or any later version. The installer release includes the project source and the corresponding source for its bundled native libraries. Third-party software, model weights and sample images retain their own terms. [GPL license](LICENSE) · [Third-party notices](licenses/THIRD-PARTY-NOTICES.txt) · [Source bundle](licenses/pycolmap-upstream/README.md)
