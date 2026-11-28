# Local AI cluster

## Quickstart

Run commands from `ClusterConfig`. On a new machine, complete the [first-install prerequisites](#first-install-prerequisites) first.

1. **Set up each node once.** Run its own script, for example `./setup-gmini.sh` on Gmini. Set up the workers and edges first, then run `./setup-macmini.sh` on the gateway Mac. Setup prepares all modes listed in each node’s YAML.
2. **Switch from your controller.** Pause submissions and close media tunnels. Pick one mode and run the command for your platform:

   | From | Example |
   |---|---|
   | Mac | `./cluster-mode.sh video-abliterated` |
   | Windows PowerShell | `.\cluster-mode.ps1 video-abliterated` |

   The four choices are `general`, `general-abliterated`, `video`, and `video-abliterated`. Switching uses the installed files. To see what is running, use `status` in place of the mode.

## First-install prerequisites

- Put the reviewed checkout on every participating machine. Set `nodes` in the [Mac inventory](config/macmini.yaml). On each controller, copy [cluster.example.json](config/cluster.example.json) to `config/cluster.local.json` and set its SSH targets and remote checkout path.
- Make the Mac reachable over SSH before worker setup so new workers can obtain the shared key. A worker fetching its key directly needs the same private SSH settings with a gateway target it can reach. Windows whole-cluster setup distributes the key.
- Install working GPU drivers where applicable, Tailscale, curl, and Python with PyYAML or uv. The Mac also needs uv and Ollama. On the video worker, set `media_storage` to encrypted, non-synced storage outside Git.
- For a fresh installation, `./setup-gmini.sh --dry-run` previews Gmini’s baseline cleanup and mode assets. Review the legacy paths before setup. For a worker with a completed baseline, run its updated setup script once while idle to prepare the remaining catalogs.

## Common operations

| Task | Command |
|---|---|
| Set up the whole cluster from Windows | `.\cluster.ps1 setup` |
| Add a new node | Run its setup script locally, then [add it to service](#add-or-remove-a-node-from-service). |
| Check cluster health | `.\cluster.ps1 health` |
| Test liveness | `.\cluster.ps1 validate` |
| Switch only Z820 | `.\cluster-mode.ps1 video -Node z820` or `./cluster-mode.sh video --node z820` |
| Preview a switch locally | `.\cluster-mode.ps1 video -DryRun` or `./cluster-mode.sh video --dry-run` |

Liveness exercises one active serving path per node. The Mac tests its local route, and a worker serving ComfyUI answers through its media API. A failed switch stops at that member. Use `status` to see which members changed.

## Add or remove a node from service

1. To add a machine, finish its setup and check its local health first. To remove one, pause new requests and let active jobs finish.
2. On the Mac, add or remove the name in `nodes` in [macmini.yaml](config/macmini.yaml). After current gateway requests finish, run `./setup-macmini.sh --apply-routes`. You can now shut down a removed node.

Live health and mode commands use the edited list on their next run. Applying changed routes briefly restarts LiteLLM. A removed node’s services keep running locally until stopped.

## Incremental updates

| What changed? | Shortest update |
|---|---|
| Launcher or worker code | Put the reviewed change in the checkout that executes it. For a published update on a tracking branch, run `git pull --ff-only` in each affected checkout. For a local-only change, copy the reviewed files. For a whole-cluster code update, include the controller, gateway, and every participating node. The launchers execute the code already on those machines. |
| One worker’s standard language model selection | Edit its YAML. If the requested weights and aliases are already staged, switch that node. For new weights or changed model settings, rerun its setup script locally (for example, `./setup-p520.sh`), then switch it with `.\cluster-mode.ps1 general -Node p520`. |
| Aliases offered by the gateway | Bring the new aliases online on their workers first. Update the relevant YAML in the Mac checkout, wait for gateway requests to finish, then run `bash setup-macmini.sh --apply-routes` on the Mac. |

## Configuration reference

| To change | Edit |
|---|---|
| Active nodes and gateway routes | [macmini.yaml](config/macmini.yaml) |
| Models and runtime for each mode | The worker's `modes` and `models` sections in [gmini.yaml](config/gmini.yaml), [p520.yaml](config/p520.yaml), or [z820.yaml](config/z820.yaml) |
| Native edge models shared by all four modes | `edge_models` in [nano.yaml](config/nano.yaml) or [ventunoq.yaml](config/ventunoq.yaml) |
| Alternate language checkpoints or video bundles | [abliterated.yaml](config/profiles/abliterated.yaml) or [media.yaml](config/profiles/media.yaml) |
| Inference runtime versions | [versions.yaml](config/versions.yaml) |
| SSH targets and remote checkout path | The controller's private `config/cluster.local.json`. Start from [cluster.example.json](config/cluster.example.json). |

| Mode | Gmini | P520 | Z820 |
|---|---|---|---|
| general | GPT-OSS 120B, Qwen3.6 35B with vision, Coder-Next | Qwen3.8 27B Q5 with vision | Qwen3.8 27B IQ4_XS or GPT-OSS 20B |
| general-abliterated | Heretic GPT-OSS and Qwen3.6, abliterated Coder-Next | Heretic Qwen3.8 Q5 | Heretic Qwen3.8 IQ4_XS |
| video | General catalog for prompts and captions | General Q5 | Wan 2.2 A14B text/image-to-video with four-step adapters |
| video-abliterated | Heretic GPT-OSS and Qwen3.6 with vision | Heretic Q5 | Community R1 image-to-video plus upstream A14B text-to-video |

The Mac routes language requests in all four modes. Enabled edges serve their native models across modes.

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
| `cluster.ps1` | `setup`, `health`, `validate`, `benchmark`, `calibrate`. Use `-OnlyNode NAME` for individual checks or measurements. Single-node setup uses the node’s own script. `-Yes` approves setup or measurement prompts. |
| `setup-<node>.sh` | Default or `--install` prepares the node. `--dry-run` previews. `--health` checks discovery, `--liveness` tests one serving path, `--validate` runs detailed checks. Use `--apply-routes` on the Mac and `--init-keys` for gateway key initialization. |
| Measurement | `--benchmark`, `--calibrate`, `--model ALIAS`, `--backend BACKEND`. Calibration accepts `--cache-type` and `--apply` to write a measured recommendation. |
| Baseline maintenance | `--seed`, `--migrate`, `--models`, `--cleanup`, `--reset`, `--uninstall`, `--purge`, `--start`, `--stop`. Some actions reconcile or prune weights. Multi-profile protection blocks incompatible operations. See `./setup-gmini.sh --help` for destructive effects, `--reclaim-first`, `--prune`, and `--yes`. |
| Individual provisioning and diagnostics | `bash common/setup.sh --modes --help` lists the catalog, media, router, and inventory actions and their options. |

### Detailed checkpoint testing

For checkpoint compatibility and sample quality, pause clients on the chosen worker and run `bash common/setup.sh --modes off --node gmini --quiesced`, then `bash common/setup.sh --modes validate-catalog --node gmini --catalog abliterated --quiesced` (Gmini shown). Review the samples in `~/inference/config/catalogs/abliterated.compatibility.json` and switch back to the desired mode. Routine setup and cluster validation use liveness checks.
