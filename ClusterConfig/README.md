# Local AI cluster

The Mac mini is the gateway (LiteLLM on port 4001) and must stay on. Gmini, P520 and Z820 serve language models (llama.cpp) or video (ComfyUI). Nano and Ventuno Q run small chat models. You control everything from Windows (PowerShell) or the Mac (bash). Run all commands from `ClusterConfig`.

## Quickstart

**1. Prepare each machine (once).**
- Put the same commit of this repo on every machine (`git pull --ff-only`). Setup refuses to run if a node's version differs from the controller's.
- Install the GPU driver, Tailscale, curl, and Python 3.9+ with PyYAML (or uv). The Mac also needs uv and Ollama.
- On the controller, copy `config/cluster.example.json` to `config/cluster.local.json`, then set the SSH target for each node and the remote checkout path. The controller needs passwordless SSH to every node.
- For video workers, set `media_storage` in `config/<node>.yaml` to private storage that isn't synced to the cloud.

**2. Set up.** From Windows:
```powershell
.\cluster.ps1 setup
```
On Mac, use `./cluster.sh setup`. Setup checks each selected checkout, attempts each eligible worker, then sets up the Mac, and distributes the shared key. To set up a single machine instead, run `./setup-<node>.sh` on it (workers first, the Mac last). Add `--dry-run` to preview. The first setup deletes the legacy paths listed under `legacy_cleanup` in that node's YAML, so review them first.

During first setup, workers configured for media review prompt you to inspect their sample clips through the worker’s ComfyUI tunnel.

Use `.\cluster.ps1 health` or `./cluster.sh health` for a per-node health summary. Setup and health finish with one result per server, including unreachable workers. Both controllers use the Mac inventory.

**3. Choose a mode.** Pause new submissions before switching. The switch unloads idle LLMs immediately. If a worker has an outstanding request or a queued render, retry after it finishes.

| | Windows | Mac |
|---|---|---|
| Show current state | `.\cluster-mode.ps1 status` | `./cluster-mode.sh status` |
| Switch | `.\cluster-mode.ps1 general` | `./cluster-mode.sh general` |
| One node only | `.\cluster-mode.ps1 video -Node z820` | `./cluster-mode.sh video --node z820` |
| Preview | `.\cluster-mode.ps1 video -DryRun` | `./cluster-mode.sh video --dry-run` |

The modes are `general`, `general-abliterated`, `video` and `video-abliterated`. [config/cluster-models.yaml](config/cluster-models.yaml) defines what each node runs in each mode.

**4. Check.**
```powershell
.\cluster.ps1 health
.\cluster.ps1 SmokeTest general
```

**Make a video:** [Render a 21-second movie from a Windows folder](video/README.md).

## Routine and maintenance

| When | Do |
|---|---|
| After a code change | Run `git pull --ff-only` on the controller, the Mac and every node, then `.\cluster.ps1 setup`. |
| After a catalog edit | With workers idle, run `.\cluster.ps1 setup -SyncCatalog`. Then commit the catalog. |
| Daily check | `.\cluster.ps1 health`. `DEGRADED` means the gateway is up but a backend isn't. |
| Test a mode | `.\cluster.ps1 SmokeTest MODE`. The mode stays active afterwards. |
| Measure a mode | `.\cluster.ps1 calibrate MODE`. Each node prints its report path (`~/inference/benchmarks/<mode>-<suite>-<id>/report.json`). |
| A switch failed partway | The PowerShell and Bash launchers contact enabled workers in parallel. Check **Node results**, then retry a failed worker with `.\cluster-mode.ps1 <mode> -Node <name>`. The command returns a failure code after all workers finish if any failed. |
| OS updates (Linux) | `sudo ./setup-os-maintenance.sh --install-timer` (daily at 03:00). |

Setup is incremental. Each node records what it installed in `~/inference/config/setup-state.json` and only redoes the parts that changed. Use `-OnlyNode NAME` with `cluster.ps1` to target one node. Mac equivalents for the test suites: `./cluster.sh SmokeTest MODE` and `./cluster.sh calibrate MODE`.

**Where settings live**

| What | File |
|---|---|
| Models per mode and node, checkpoints, video bundles | `config/cluster-models.yaml` |
| Nodes in service | `nodes:` in `config/macmini.yaml` |
| Hardware, backend, ports, media storage | `config/<node>.yaml` |
| Runtime versions | `config/versions.yaml`, `config/profiles/media.yaml` |
| SSH targets (private, Git-ignored) | `config/cluster.local.json` |

## How to

### Use OpenCode
1. Copy `config/opencode.example.json` to `%USERPROFILE%\.config\opencode\opencode.json` to use it in every project, or to `opencode.json` in a single project.
2. Set `settings.baseURL` to the gateway. Either use `http://<mac-tailnet-name>:4001/v1` directly over Tailscale, or use `http://127.0.0.1:4401/v1` with a tunnel: `ssh -N -L 127.0.0.1:4401:127.0.0.1:4001 <mac>`.
3. Add `"apiKey"` under `settings`, set to the gateway key from `~/inference/config/gateway.key` on the Mac. You can paste the key itself or use `{file:~/path/to/keyfile}`. Keep the key out of Git.
4. List the models the gateway offers. Only add those names to the model list. Models from a mode that isn't active will fail.
   ```powershell
   (Invoke-RestMethod http://<mac-tailnet-name>:4001/v1/models -Headers @{Authorization="Bearer <key>"}).data.id
   ```

### Open ComfyUI
Switch to a video mode, then open a tunnel to the video worker and browse to `http://127.0.0.1:8188`:
```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8188:127.0.0.1:8188 <video-worker>
```

### Add a model
1. Edit `config/cluster-models.yaml`.
   - Under `modes`, list the model's short name for each node that should run it. The first name in a list is the default.
   - Define a language model under `models`, or under `abliterated.models`. Pin its repo, its full revision, its exact files, and a `projector` if it needs one for vision.
   - Define a video asset under `media_models`. Give it its bundles, destination, revision, size, `sha256` and `wan_stage`.
2. With workers idle, run `.\cluster.ps1 setup -SyncCatalog`.
3. Switch to the mode, then run `.\cluster.ps1 SmokeTest MODE`.

### Add or remove a node
1. **Add:** add the node's SSH target to `cluster.local.json` and run its setup script.
   **Remove:** stop sending it requests and let running jobs finish.
2. On the Mac, edit `nodes:` in `config/macmini.yaml`, then run `./setup-macmini.sh --apply-routes`. This briefly restarts LiteLLM.

### Check an abliterated model's output
On the worker (Gmini shown), with clients stopped:
```bash
bash common/setup.sh --modes off --node gmini --quiesced
bash common/setup.sh --modes validate-catalog --node gmini --profile general-abliterated --quiesced
```
Review the samples in `~/inference/config/catalogs/abliterated.compatibility.json`, then switch back to a mode.

### First video workflow review

Set `media_review_required: true` in a worker YAML when its accelerator needs a workflow check. Setup starts the private ComfyUI service for each unreviewed bundle. Open the printed preview paths through that worker’s SSH tunnel. Type `yes` if the clips look right. Setup saves the result and restores the previous service. Future setup runs reuse the review while the manifest and bundle match.

### Find other commands
- `./setup-<node>.sh --help` lists maintenance actions (`--seed`, `--models`, `--cleanup`, `--reset`, `--purge` and others). Some of them delete weights.
- `bash common/setup.sh --modes --help` lists provisioning and diagnostic actions.

Open hardware and model checks are in [TODO.md](TODO.md).
