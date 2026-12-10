# Photo Splat Studio

Turn photos, videos, or a mix of both into a Gaussian splat you can open in Blender. Choose the files and Studio works out how to process them. One photo gives you a limited-view depth preview. For multiple views, Studio selects frames, estimates camera positions and trains a splat on your computer.

**[Download the desktop app, Blender extension, and sample captures](https://github.com/nicolas-found42/photo-splat-studio/releases/latest)**

![Studio photo and video selection with the captured bowl comparison](docs/screenshots/studio.png)

## Install

| Your computer | Download from the app release | Open it |
| --- | --- | --- |
| Windows x64 | `photo-splat-studio-windows-x64-setup.exe` | Run the installer, then open **Photo Splat Studio** from Start. |
| Apple Silicon Mac | `photo-splat-studio-macos-arm64.dmg` | Open the disk image, drag the app into Applications, then launch it from Applications. |
| Ubuntu 24.04 x64 | `photo-splat-studio-linux-x64.deb` | Open the package in your software installer. |

The app includes its depth model and worker. One-photo previews use the CPU. Training from video or several photos requires a compatible local graphics driver for Brush (Metal on Apple Silicon, Vulkan on Windows and Linux). Install Blender **5.3.1 or later** to view the output. If you have several versions installed, choose a compatible Blender in the app. [Download Blender](https://www.blender.org/download/)

This preview uses an ad-hoc signature on Mac and ships without a Windows publisher certificate. The Mac package is not notarized. Either OS may show a publisher warning. Compare the file against the release’s SHA-256 checksums before choosing whether to open it. [Apple’s guide to opening downloaded apps](https://support.apple.com/en-us/102445) · [Microsoft SmartScreen overview](https://learn.microsoft.com/en-us/windows/security/operating-system-security/virus-and-threat-protection/microsoft-defender-smartscreen/)

## Try the sample first

1. Download and extract **Sample-Photos-Bowl.zip** from the release. For a video example, extract **Sample-Video-Plant.zip** and select the MP4 inside it.
2. In Studio, click **Choose files** and select **one** bowl image. Create the preview. Once it finishes, choose **Open in Blender**. Begin at the photographed angle. A small side-to-side move gives a sense of depth. Larger moves reveal gaps.
3. From the completed preview choose **Add more views**, select the other bowl photos, and choose **Standard**. This makes a new reconstruction and keeps the first preview in History. To try video, select the sample MP4 on its own. The app estimates the camera positions and trains a splat. This takes longer than a preview. Check **History** for progress and capture warnings.
4. Open the completed reconstruction in Blender. The photographed table is part of the capture. Save the Blender scene as a `.blend` file, or use Studio’s folder action to find the original Gaussian `.ply`.

![The sample source photo and native Blender render from its saved camera](docs/screenshots/sample-in-blender.jpg)

In one Standard run, 40 of the 47 photos formed a connected reconstruction with 13,218 Gaussians. Some garnish and reflections softened in Blender. The app reports how much of your own capture registered. [Sample job history](docs/screenshots/history.png) · [Sample image credits](docs/research/results/README.md#image-credits)

## Work inside Blender

Open the desktop app once from its installed location. In Blender, open **Edit → Preferences → Get Extensions**, use the menu at the upper right, select **Install from Disk**, and choose the **Blender extension ZIP** from the release. Keep the ZIP intact. Open the 3D Viewport, press **N**, and select **Splat Studio**.

Select photos, videos, or both in the sidebar to start a job, or choose a completed Studio job and import it into the current scene. Both interfaces read the same job history. The standalone **Open in Blender** action works without installing the sidebar extension.

Two overlapping photos can also produce a limited reconstruction when the camera moved between exposures. The app checks whether it can triangulate points from the pair. For a wider viewing range, take more photos around the subject.

## Capture your own scene

- **Walk around a subject.** Keep the scene still and move around it. Keep recognizable details in neighboring shots, take a second ring at a different height, and include the back if you want to see it. The worker also reconstructs visible surroundings.
- **Walk through a space.** Use the normal 1× lens and keep it fixed. Move the camera through the space, facing overlapping details. Include doorframes, textured furnishings and corners. Turning in place gives little information about depth. Blank walls, reflective surfaces and moving people often leave gaps. Export a perspective view before submitting fisheye or 360° panoramic captures. [See a reconstructed lounge in Blender](docs/research/results/README.md#room-through-the-product-worker)
- **Video.** Choose a continuous shot of the same scene. Walk steadily, keep it in focus, and let details remain visible between adjacent views. You can mix a clip with nearby photographs or add several overlapping clips. The app accepts MP4, MOV, M4V, WebM, MKV and AVI with a supported video track. Shorter clips with clear camera movement are easier to reconstruct. For this release, use up to eight clips per job, each up to three minutes and 4 GiB. The decoder follows the clip’s orientation and processes frames locally. Standard can try a denser set of video frames when the recovered camera path has a large gap.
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

The [one-photo and multi-view quality study](docs/research/quality-from-one-or-more-views.md) shows real before-and-after Blender renders, how adding overlapping views changes the output, and which models were tested.

The [multiview dataset, compact model and paper study](docs/research/testing-diverse-captures.md) covers outdoor captures, video and local feature matching. The [Hugging Face developer study](docs/research/hugging-face-for-photo-splat-studio.md) includes an orbitable public example, depth calibration fixtures, and an offline test on refractive objects.

## License

Photo Splat Studio's original code is licensed under the GNU General Public License, version 3 or any later version. The installer release includes the project source and the corresponding source for its bundled native libraries. Third-party software, model weights and sample images retain their own terms. [GPL license](LICENSE) · [Third-party notices](licenses/THIRD-PARTY-NOTICES.txt) · [Source bundle](licenses/pycolmap-upstream/README.md)
