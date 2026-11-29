# Local AI cluster

## Quickstart

The Mac mini stays online as the required router and gateway. Enable whichever nodes you want in its inventory. Windows can control the cluster through that gateway.

Run commands from `ClusterConfig`. On a new machine, complete the [first-install prerequisites](#first-install-prerequisites) first.

1. **Set up each node once.** Run its own script, for example `./setup-gmini.sh` on Gmini. Set up the nodes first, then run `./setup-macmini.sh` on the gateway Mac. Setup prepares the models assigned to that machine in the [cluster catalog](config/cluster-models.yaml).
2. **Switch from your controller.** Pause submissions and close media tunnels. Pick one mode and run the command for your platform:

   | From | Example |
   |---|---|
   | Mac | `./cluster-mode.sh video-abliterated` |
   | Windows PowerShell | `.\cluster-mode.ps1 video-abliterated` |

   The four choices are `general`, `general-abliterated`, `video`, and `video-abliterated`. Switching uses the installed files. To see what is running, use `status` in place of the mode.

On repeat setup, each node records the Git commit and checks its effective configuration and installed files against `~/inference/config/setup-state.json`. A current worker checks the active service and returns. A deliberately switched-off worker verifies its staged files and stays off. The first setup after upgrading to v1.0 builds the verification cache. The banner starts at the version in `VERSION` and increments its last number once per subsequent first-parent commit. Use `python common/release.py` to see this checkout’s version. On later runs, changed file metadata triggers re-verification of the affected assets.

## First-install prerequisites

- Put the reviewed checkout on every participating machine. Set `nodes` in the [Mac inventory](config/macmini.yaml). On each controller, copy [cluster.example.json](config/cluster.example.json) to `config/cluster.local.json` and set its SSH targets and remote checkout path.
- Make the Mac reachable over SSH before worker setup so new workers can obtain the shared key. A worker fetching its key directly needs the same private SSH settings with a gateway target it can reach. Windows whole-cluster setup distributes the key.
- Install working GPU drivers where applicable, Tailscale, curl, and Python with PyYAML or uv. The Mac also needs uv and Ollama. Video setup installs a verified copy of uv when needed. On the video worker, set `media_storage` to encrypted, non-synced storage outside Git.
- For a fresh installation, `./setup-gmini.sh --dry-run` previews Gmini’s baseline cleanup and mode assets. Review the legacy paths before setup. For a worker with a completed baseline, run its updated setup script once while idle to prepare the remaining catalogs.

## Common operations

| Task | Command |
|---|---|
| Set up the whole cluster from Windows | `.\cluster.ps1 setup` |
| Redeploy a catalog edit from Windows | `.\cluster.ps1 setup -SyncCatalog` |
| Add a new node | Run its setup script locally, then [add it to service](#add-or-remove-a-node-from-service). |
| Check cluster health | `.\cluster.ps1 health` |
| Smoke-test one mode | `.\cluster.ps1 SmokeTest general` or `./cluster.sh SmokeTest general` |
| Measure one mode | `.\cluster.ps1 calibrate video` or `./cluster.sh calibrate video` |
| Switch only Z820 | `.\cluster-mode.ps1 video -Node z820` or `./cluster-mode.sh video --node z820` |
| Preview a switch locally | `.\cluster-mode.ps1 video -DryRun` or `./cluster-mode.sh video --dry-run` |

## Test a mode

Setup stages all four modes once. For either suite, pause client submissions and pass the mode you want to exercise. The suite activates that mode on the enabled workers and leaves it selected. Add `-OnlyNode NAME` on Windows or `--node NAME` in Bash for one worker. Use `-DryRun` or `--dry-run` to preview.

| Suite | What runs |
|---|---|
| SmokeTest | One short chat completion per selected language model, or one small Wan render per selected pipeline. Video passes after ComfyUI returns decoded frames. |
| calibrate | Each selected language model gets up to three context settings: a short baseline, its configured context and its target. Each runs one retrieval trial per configured slot. A failure skips larger contexts for that model. Each selected Wan pipeline renders three combinations of resolution and frame count. |

Both suites use staged assets. Video runs keep previews in private ComfyUI storage and respect the XPU workflow approval. The Mac checks its route inventory and, in language modes, its local serving path. Native edge nodes participate in language modes with their configured chat model and three calibration output budgets. Video suites skip chat-only nodes. The reported edge context can be fixed by the vendor runtime.

Each node prints the path to `~/inference/benchmarks/<mode>-<suite>-<run>/report.json`. Language calibration records throughput, first-token latency, retrieval accuracy and memory. Video reports record bundle, pipeline, dimensions, seed, frame count and elapsed time, including any weight loading. Review measurements before changing the catalog. A failed member makes the suite exit nonzero after the other enabled members have been checked.

## Add or remove a node from service

1. To add a machine, finish its setup and check its local health first. To remove one, pause new requests and let active jobs finish.
2. On the Mac, add or remove the name in `nodes` in [macmini.yaml](config/macmini.yaml). After current gateway requests finish, run `./setup-macmini.sh --apply-routes`. You can now shut down a removed node.

Live health and mode commands use the edited list on their next run. Applying changed routes briefly restarts LiteLLM. A removed node’s services keep running locally until stopped.

## Incremental updates

| What changed? | Shortest update |
|---|---|
| Launcher or worker code | Put the reviewed change in the checkout that executes it. For a published update on a tracking branch, run `git pull --ff-only` in each affected checkout. For a local-only change, copy the reviewed files. For a whole-cluster code update, include the controller, gateway, and every participating node. The launchers execute the code already on those machines. |
| New language checkpoint or mode selection | Follow [Deploy a new language model](#deploy-a-new-language-model). |
| Aliases offered by the gateway | Bring the new aliases online on their workers first. Update the relevant YAML in the Mac checkout, wait for gateway requests to finish, then run `bash setup-macmini.sh --apply-routes` on the Mac. |

## Deploy a new language model

1. Edit [config/cluster-models.yaml](config/cluster-models.yaml). The first section maps **mode → node → selection**. For an existing language checkpoint, enter its short name or an ordered list of names. Put the recommended model first. For video, enter a bundle name.
2. For a new checkpoint, add its definition further down in the same file. Use a short name under `models` or `abliterated.models`. Assign the same name to multiple machines to reuse the definition. The router adds the node prefix to each serving alias. Pin the upstream repository, full revision, exact weights and matching vision projector where applicable. For video, list each asset under `media_models` with its bundle, destination, revision, size and SHA-256.
3. Once every checkout has the catalog-aware scripts, run `.\cluster.ps1 setup -SyncCatalog` from Windows with the workers idle. This copies the local catalog over the participating checkouts’ catalog files and provisions workers before the gateway. Then switch to the mode you edited. For a single worker, copy the catalog to the worker and gateway, run the worker’s setup, and apply gateway routes when its aliases change.

## Configuration

| Setting | Source |
|---|---|
| Workload assignments, checkpoints, gateway embedding and native model IDs | [Cluster catalog](config/cluster-models.yaml) |
| Active members | [Mac inventory](config/macmini.yaml) |
| Accelerator, service ports and private storage | Each machine’s `config/<node>.yaml` |
| Software versions and media packages | [Inference runtimes](config/versions.yaml) and [media runtime](config/profiles/media.yaml) |
| SSH targets and remote checkout | The controller’s private `config/cluster.local.json` |

Use `.\cluster-mode.ps1 video -DryRun` or `./cluster-mode.sh video --dry-run` to see how the catalog resolves. Nano and Ventuno Q keep their native chat service. The Mac stays online as the gateway.

ROCm and XPU rendering are experimental. The Ryzen runtime uses AMD’s Linux Python 3.12 wheels. The 5B Wan model handles both text and image inputs. Its published hardware example uses an RTX 4090. Output quality and memory fit on the local workers still require a render. The community bundle changes the image-to-video pair only. [AMD runtime instructions](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/docs/install/installryz/native_linux/install-pytorch.html) · [Wan model card](https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B)

XPU setup stages the files and probes the service. Activation requires a reviewed clip on that accelerator. In `~/inference/config/media-xpu-reviewed.json` record the node, the manifest from `media-verified.json`, and a `bundles` map containing the verified bundle name and its digest from `<media_storage>/bundles/<bundle>/.verified.json`. Record `checkpoint_pass`, `workflow_pass` and `quality_pass` as true after review, with the evidence location in `evidence`. Outstanding hardware checks are in [TODO.md](TODO.md).

## Private video access

Once the bundle is installed, switch the worker to the matching video mode. After ComfyUI starts, open a tunnel from your client using the video worker's SSH target:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8188:127.0.0.1:8188 YOUR_VIDEO_SSH_TARGET
```

Open `http://127.0.0.1:8188` and select the provisioned weights in your workflow.

## Use the cluster from OpenCode on Windows

1. Copy [opencode.example.json](config/opencode.example.json) to `opencode.jsonc` in the project you want OpenCode to work on. If the project already has OpenCode settings, merge the `providers.cluster` entry and choose the default `model`. The example lists standard worker models and their configured context sizes.
2. From PowerShell in `ClusterConfig`, open a tunnel to the Mac gateway. Leave this window open:
   ```powershell
   $mac = (Get-Content config/cluster.local.json -Raw | ConvertFrom-Json).targets.macmini
   ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:4401:127.0.0.1:4001 $mac
   ```
3. In a second PowerShell window in `ClusterConfig`, load the gateway credential into this session and check which routes LiteLLM advertises:
   ```powershell
   $mac = (Get-Content config/cluster.local.json -Raw | ConvertFrom-Json).targets.macmini
   $key = ssh -T $mac 'cat ~/inference/config/gateway.key'
   if ($LASTEXITCODE -ne 0 -or $key -notmatch '^sk-[A-Za-z0-9_-]{32,}$') { throw 'Could not read the gateway key.' }
   $env:CLUSTER_GATEWAY_KEY = $key.Trim()
   Remove-Variable key
   (Invoke-RestMethod http://127.0.0.1:4401/v1/models -Headers @{Authorization="Bearer $env:CLUSTER_GATEWAY_KEY"}).data.id
   ```
4. In that same window, change directory to your project and run `opencode`. The default is Gmini's Qwen3-Coder-Next. Use `/models` to choose another available worker. A route can be advertised while its worker is downloading or serving video; select a worker currently serving its language catalog.

For an alternate checkpoint, add its exact gateway alias to the example's model map after provisioning and enabling the alternate catalog. [OpenCode provider reference](https://opencode.ai/docs/providers/)

## Command reference

| Entry point | Actions and options |
|---|---|
| `cluster-mode.sh` / `cluster-mode.ps1` | Four mode names or `status`. Bash accepts `--node NAME`, `--dry-run`. PowerShell accepts `-Node NAME`, `-DryRun`. |
| `cluster.ps1` | `setup`, `health`, `SmokeTest MODE`, `calibrate MODE`. `validate MODE` and `benchmark MODE` are aliases for the two suites. Use `-OnlyNode NAME` for individual checks or measurements. Single-node setup uses the node’s own script. `-Yes` approves setup or measurement prompts. |
| `setup-<node>.sh` | Default or `--install` prepares the node. `--dry-run` previews. `--health` checks discovery, `--liveness --mode MODE` and `--validate --mode MODE` run the mode smoke test. Use `--apply-routes` on the Mac and `--init-keys` for gateway key initialization. |
| Node-local suite | `./setup-<node>.sh --calibrate --mode MODE` or `--validate --mode MODE` on that machine. |
| Baseline maintenance | `--seed`, `--migrate`, `--models`, `--cleanup`, `--reset`, `--uninstall`, `--purge`, `--start`, `--stop`. Some actions reconcile or prune weights. Multi-profile protection blocks incompatible operations. See `./setup-gmini.sh --help` for destructive effects, `--reclaim-first`, `--prune`, and `--yes`. |
| Individual provisioning and diagnostics | `bash common/setup.sh --modes --help` lists the catalog, media, router, and inventory actions and their options. |

### Detailed checkpoint testing

For checkpoint compatibility and sample quality, pause clients on the chosen worker and run `bash common/setup.sh --modes off --node gmini --quiesced`, then `bash common/setup.sh --modes validate-catalog --node gmini --profile general-abliterated --quiesced` (Gmini shown). Review the samples in `~/inference/config/catalogs/abliterated.compatibility.json` and switch back to the desired mode. Setup uses a short liveness check. Run the suites separately when you need mode-specific evidence.
