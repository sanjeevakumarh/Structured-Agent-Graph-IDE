# Local AI cluster

The Mac mini is the gateway (Bifrost on port 4001 by default) and must stay on. Gmini, P520 and Z820 serve language models (llama.cpp) or video (ComfyUI). Nano and Ventuno Q run small chat models. You control everything from Windows (PowerShell) or the Mac (bash). Run all commands from `ClusterConfig`.

## Quickstart

**1. Prepare each machine (once).**
- Clone the repo on each machine once. For pull-and-setup, each checkout needs a tracking branch and read access to its Git remote.
- Install the GPU driver, Tailscale, curl, and Python 3.9+ with PyYAML (or uv). The Mac also needs uv and Ollama.
- On the controller, copy `config/cluster.example.json` to `config/cluster.local.json`, then set the SSH target for each node and the remote checkout path. The controller needs passwordless SSH to every node.
- For video workers, set `media_storage` in `config/<node>.yaml` to private storage that isn't synced to the cloud.

**2. Pull and set up the whole cluster from one terminal.**

| Windows PowerShell | Mac mini |
|---|---|
| `.\cluster.ps1 setup -Pull` | `./cluster.sh setup --pull` |

This fast-forwards the controller and the Mac inventory, updates each enabled worker to the controller commit, and runs its `setup-<node>.sh`. Workers run in parallel and the Mac installer runs last. Check **Node results** for any node that needs attention. Sudo and first-time review prompts appear in the controller terminal.

Omit the pull option to set up the current checkouts. To set up only the machine you are on, use `./setup-<node>.sh`. Its `--dry-run` previews the operation. First setup can delete the legacy paths in the node YAML under `legacy_cleanup`; review those paths first.

On full workers, a successful setup removes project-managed model directories and verified media weights no longer selected by any mode on that node. Use `./setup-<node>.sh --dry-run` to list retirement candidates. Setup stages replacements first, so allow disk space for both generations during the update. Mode switches keep all configured weights. Unmanaged files and private media inputs and outputs stay in place. On the Mac, setup retires unconfigured Ollama tags it recorded pulling, once unloaded. Pre-existing tags without an ownership receipt are preserved.

During first setup, workers configured for media review prompt you to inspect their sample clips through the workerÃƒÆ’Ã‚Â¢ÃƒÂ¢Ã¢â‚¬Å¡Ã‚Â¬ÃƒÂ¢Ã¢â‚¬Å¾Ã‚Â¢s ComfyUI tunnel.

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

### Switch or roll back the Mac gateway

On the Mac, from `ClusterConfig`, select **Bifrost** and run setup:

```sh
sed -i '' 's/^gateway_provider:.*/gateway_provider: bifrost/' config/macmini.yaml
./setup-macmini.sh
```

To switch back to **LiteLLM**:

```sh
sed -i '' 's/^gateway_provider:.*/gateway_provider: litellm/' config/macmini.yaml
./setup-macmini.sh
```

An older YAML without the field defaults to Bifrost. To choose LiteLLM in that file, add `gateway_provider: litellm` at the top level. Setup stages the candidate on a temporary loopback port before replacing the existing launchd job. It checks the bearer key, anonymous rejection, aliases and local embedding route before retiring the previous managed runtime. A failed activation restores the previous configuration and service. Keep the Mac checkout and the existing keys in place.

Clients keep their Tailscale address, port 4001 and gateway key. The public client surface supports model discovery, streaming chat, tools and embeddings. The launchd job runs a small authenticated HTTP listener and one private provider process. Bifrost management and system endpoints are excluded from the client surface. Worker model lifecycle and video switching stay in the cluster controller. [Bifrost setup](https://docs.getbifrost.ai/quickstart/gateway/setting-up) Ãƒâ€šÃ‚Â· [Authentication and system route exceptions](https://docs.getbifrost.ai/quickstart/gateway/setting-up-auth)

## Routine and maintenance

| When | Do |
|---|---|
| After a code change | Run `.\cluster.ps1 setup -Pull` or `./cluster.sh setup --pull`. Git keeps nonconflicting local edits and refuses a conflicting update, including an incoming file that would overwrite an ignored personal file. |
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
3. Set `CLUSTER_GATEWAY_KEY` in the environment that launches OpenCode using the existing Mac gateway key (`~/inference/config/gateway.key`). The example reads it through `settings.apiKey`. Alternatively, point that setting to a local key file with `{file:~/path/to/keyfile}`.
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
2. On the Mac, edit `nodes:` in `config/macmini.yaml`, then run `./setup-macmini.sh --apply-routes`. This briefly restarts the configured gateway when its routes change.

### Check an abliterated model's output
On the worker (Gmini shown), with clients stopped:
```bash
bash common/setup.sh --modes off --node gmini --quiesced
bash common/setup.sh --modes validate-catalog --node gmini --profile general-abliterated --quiesced
```
Review the samples in `~/inference/config/catalogs/abliterated.compatibility.json`, then switch back to a mode.

### First video workflow review

Set `media_review_required: true` in a worker YAML when its accelerator needs a workflow check. Setup starts the private ComfyUI service for each unreviewed bundle. Open the printed preview paths through that workerÃƒÆ’Ã‚Â¢ÃƒÂ¢Ã¢â‚¬Å¡Ã‚Â¬ÃƒÂ¢Ã¢â‚¬Å¾Ã‚Â¢s SSH tunnel. Type `yes` if the clips look right. Setup saves the result and restores the previous service. Future setup runs reuse the review while the manifest and bundle match.

### Find other commands
- `./setup-<node>.sh --help` lists maintenance actions (`--seed`, `--models`, `--cleanup`, `--reset`, `--purge` and others). Some of them delete weights.
- `bash common/setup.sh --modes --help` lists provisioning and diagnostic actions.

Open hardware and model checks are in [TODO.md](TODO.md).

## Script inventory

| Operator command | Purpose |
|---|---|
| `cluster.ps1`, `cluster.sh` | Whole-cluster setup, health, smoke tests and calibration. |
| `cluster-mode.ps1`, `cluster-mode.sh` | Switch modes or show status for enabled nodes or one selected node. |
| `setup-gmini.sh`, `setup-p520.sh`, `setup-z820.sh`, `setup-nano.sh`, `setup-ventunoq.sh`, `setup-macmini.sh` | Run setup or maintenance on the named machine. Each forwards its filename and arguments to the same implementation. |
| `setup-os-maintenance.sh` | Run local Linux package maintenance or install/remove its daily systemd timer. |
| `video/render.ps1` | Render a Windows project folder and retrieve the finished movie. |

| Supporting script | Purpose |
|---|---|
| `common/setup.sh` | Select Python or uv and dispatch node, controller and mode commands. |
| `common/cluster_admin.py` | Coordinate checkout updates, worker keys, cluster setup and health. |
| `common/inventory.py` | Resolve membership, runtimes and mode/model assignments from YAML. |
| `common/modes.py` | Stage catalogs and media, check readiness and switch worker services. |
| `common/parallel_modes.py` | Run concurrent SSH sessions, route prompts and print per-node results. |
| `common/manage.py` | Implement node installation, service lifecycle, models and diagnostics. |
| `common/seed.py` | Retire configured legacy assets and build the managed baseline. |
| `common/setup_state.py` | Fingerprint installed components for incremental setup. |
| `common/release.py` | Compute the release revision and fast-forward a checkout. |
| `common/edge.py` | Manage and inspect native Ollama and GenieX runtimes. |
| `common/calibrate.py` | Measure llama.cpp model and context settings. |
| `common/suites.py` | Run mode-scoped smoke tests and calibration. |
| `common/video_suite.py` | Build Wan workflows and measure short ComfyUI renders. |
| `video/project.py` | Select a worker, stage project inputs and fetch the movie. |
| `video/worker.py` | Generate photo shots and assemble the MP4 on the worker. |
| `common/profile_fixtures.py` | Resolve example nodes by capability for offline tests. |
| `common/test_modes.py`, `common/test_workload_suites.py` | Test switching, orchestration and workload suites. |
| `common/test_manage.py`, `common/test_gateway_lifecycle.py` | Test node management and gateway service transitions. |
| `common/test_edge.py`, `common/test_calibrate.py` | Test edge runtimes and calibration. |
