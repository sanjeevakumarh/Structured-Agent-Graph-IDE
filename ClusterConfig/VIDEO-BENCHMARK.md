# Measure and choose video generation per node

This guide times Wan 2.2 A14B on each video worker (gmini, p520, z820), checks the output, and assigns each node the bundle it runs best. Run it after changing `media_models`, the ComfyUI or PyTorch pins in `config/profiles/media.yaml`, or drivers.

## What gets measured

`.\cluster.ps1 calibrate <mode>` renders each Wan family in the node's bundle (`i2v` and `t2v`) at these sizes, all with the 4-step LoRA:

| Shape | Purpose |
|---|---|
| 320×192, 5 and 9 frames; 480×320, 9 frames | Catch breakage fast |
| 832×480, 81 frames, `repeat: 1` | Real 5-second clip. Includes model load and expert swap |
| 832×480, 81 frames, `repeat: 2` | **The number to compare nodes on** (warm) |

Each row in `report.json` records `seconds` for the whole job: both experts, VAE decode, and queueing.

## 1. Prepare

1. Commit the config change and push it, so every node gets the same manifest.
2. Check disk space. Each video bundle is about 67–69 GB (`wan22-production` and `wan22-community` share the VAE, text encoder, and text-to-video experts). gmini was 90% full at the last inventory.
3. On each worker, preview what setup will download and delete:
   ```bash
   ./setup-gmini.sh --dry-run    # likewise setup-p520.sh, setup-z820.sh
   ```
4. Run setup for real: `.\cluster.ps1 setup -Pull`.
   - p520 has `media_review_required: true`. Its setup asks you to open sample clips through the ComfyUI tunnel and type `yes`. Video mode refuses to start on p520 until that passes.

## 2. Run the benchmark

Video modes take gmini and p520 off LLM serving. Stop OpenCode and other clients first.

```powershell
.\cluster.ps1 calibrate video                # all three workers in parallel
.\cluster.ps1 calibrate video-abliterated
.\cluster.ps1 calibrate video -OnlyNode p520 # rerun one node
```

Each node prints its report path, `~/inference/benchmarks/<mode>-calibrate-<id>/report.json`. A job that runs past 30 minutes fails the suite.

Switch back when done: `.\cluster-mode.ps1 general`.

## 3. Read the results

On each node, print the rows:

```bash
python3 -c "import json,sys; r=json.load(open(sys.argv[1])); print(r['passed'], r.get('error','')); [print(x['family'], f\"{x['width']}x{x['height']}x{x['frames']}\", 'run', x.get('repeat'), x['seconds'], 's') for x in r['results']]" ~/inference/benchmarks/<dir>/report.json
```

Fill in this table with the `repeat: 2` rows:

| Node | Bundle | i2v warm (s) | t2v warm (s) | i2v cold (s) | Passed |
|---|---|---|---|---|---|
| gmini | | | | | |
| p520 | | | | | |
| z820 | | | | | |

The cold minus warm difference is mostly model loading. A large gap points to disk or, on z820, PCIe 3.0.

## 4. Check quality

Speed is worthless if the output is broken. The benchmark discards its frames, so check by eye:

1. Switch to the mode: `.\cluster-mode.ps1 video`.
2. Open a tunnel to one worker and browse to `http://127.0.0.1:8188`:
   ```powershell
   ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8188:127.0.0.1:8188 <worker>
   ```
3. Load the built-in **Wan 2.2 14B Image to Video** template with the 4-step LoRA. Use the same input image, prompt, seed, 832×480 and 81 frames on every node.
4. Look for colour noise in the first frames, smearing, frozen motion, and slow-motion drift. Non-CUDA backends can be fast and still produce noise.

## 5. Decide

Apply these rules to the warm numbers:

- **Fails, times out, or looks wrong:** take the node out of the mode. Assign `wan22-5b`, or leave it on its last good bundle.
- **Within about 2× of the fastest node:** keep it on the same bundle. Three nodes clear the queue faster than one fast node.
- **Slower than 2× the fastest:** use the node for short previews (`wan22-5b`) or exclude it, unless tuning in step 7 closes the gap.
- **video-abliterated:** a node must pass both speed and the quality check on `wan22-community`. The R1 image-to-video experts are a fine-tune, so a backend that handles stock Wan can still break on them.

## 6. Apply the choice

1. Edit `modes.video.nodes` or `modes.video-abliterated.nodes` in `config/cluster-models.yaml`.
2. Preview: `./cluster-mode.sh video --dry-run`.
3. Run `.\cluster.ps1 setup -Pull`. Setup deletes weights that no mode uses any more.
4. Run `.\cluster.ps1 calibrate video` again to confirm.

## 7. Tune (optional, needs a runtime change)

Every node currently starts ComfyUI with the same flags: `--use-pytorch-cross-attention --lowvram --disable-all-custom-nodes` (`media_unit` in `common/modes.py`). The biggest published gains need per-node flags or packages, so treat each one as a code change. Change one thing at a time, rerun step 2, and keep it only if the warm number improves and step 4 still passes.

| Node | Change to try | Published effect |
|---|---|---|
| all | Drop `--lowvram` on gmini (unified memory) and p520 (32 GB) | Untested here. Fewer weight transfers per step |
| gmini | `--use-flash-attention` with the ROCm CK flash-attention build | AMD measured Wan 2.2 4-step from 2.8 to 1.79 min on Strix Halo. Experimental on RDNA |
| gmini | Avoid SageAttention | AMD measured it slower than the default on Strix Halo |
| z820 | SageAttention 2 (`--use-sage-attention`) | 1.64× on Wan 2.2 720p on an H200. Gain on Ampere unmeasured |
| p520 | Intel LLM-Scaler-Omni or comfyui-b70-xpu kernels, INT8 weights instead of FP8 | FP8 runs as FP16 emulation on Battlemage. 4-step Wan 14B measured at about 83 s warm with Intel kernels |

Sources:
- AMD attention backends on Strix Halo: https://rocm.blogs.amd.com/software-tools-optimization/comfyui-fa-backends/README.html
- SageAttention 2 on Wan 2.2: https://www.tokenwatt.io/blog/wan2-2-image-to-video-h200-720p.html
- Arc Pro B70 kernels and FP8 caveat: https://github.com/wildersa/ComfyUI-Intel-Arc-XPU
- B70 on Linux: https://github.com/igerry/comfyui-b70-xpu
