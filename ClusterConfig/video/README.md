# Render a 21-second video

Put your photos and videos directly in `source` under a private Windows folder. Put one UTF-8 `prompt.txt` next to `source`.

```text
D:\Video\Beach\
  prompt.txt
  source\
    01-arrival.jpg
    02-waves.mov
    03-sunset.png
```

With the cluster in `video-abliterated`, run this from `ClusterConfig`:

```powershell
.\video\render.ps1 'D:\Video\Beach'
```

Open the new **`D:\Video\Beach\film-*.mp4`**. One enabled worker handles the whole render. The script prints its name and both output paths. Use `-Node p520` to select a worker or `-Preview` to check the source count and destination.

Use any mix of photos and videos, including just one. The silent, 512×288 movie divides 21 seconds evenly across the files in filename order. Number files as above to choose the sequence. The prompt animates each photo, for example *Slowly push the camera forward. Preserve the faces and afternoon light.* Videos play from the beginning; short clips hold their last frame.

Supported photos: JPG/JPEG, PNG, WebP, BMP, TIFF. Supported videos: MOV, MP4, M4V, WebM, MKV, AVI. Export HEIC photos as JPEG. Other files and nested folders are skipped. A missing source folder or one with no supported media gives `no source` before any upload.
