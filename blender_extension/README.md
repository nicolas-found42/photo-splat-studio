# Photo Splat Studio for Blender

Open Photo Splat Studio once to connect the worker. In Blender 5.3.1 or newer, use **Edit → Preferences → Get Extensions → Install from Disk** and choose the Photo Splat Studio ZIP. In the 3D Viewport, press **N** and open **Splat Studio**.

Choose **Add Photos or Videos** and select photos, videos, or both. You can use the picker again to add files from another folder. Choose a quality setting, then **Reconstruct** to start a job. Studio adjusts to your photos and videos automatically.

Photos can be JPEG, PNG, WebP, TIFF, or BMP. Videos can be MP4, MOV, M4V, WebM, MKV, or AVI. Studio extracts video frames locally. Open the current Studio desktop app before submitting video from Blender.

The sidebar and desktop app share job history. When a job is **Ready**, select it and choose **Import Gaussian Splat**. The import is into the current scene and preserves its existing render camera. Save the Blender project to retain the splat and the import record.

If Studio is disconnected after an update, open the desktop app and refresh the sidebar.
