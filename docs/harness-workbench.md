# Run the Harness workbench on your own machine

From a normal Git clone of the workbench branch, start the local Raven Web UI with Docker and the Compose plugin.

```sh
docker compose -f docker/harness.compose.yml up --build
```

The first launch installs Raven and AppWorld in separate Python environments, downloads the official AppWorld tasks and grading databases, and builds the web page. It needs internet access for these downloads and the model API. The worker reads the current commit from the clone's Git directory and runs CAHO in its own writable checkout. Host startup requires Git and Docker with Linux containers. The container has its own editor UID.

1. Open the one-time sign-in link printed in the terminal for `localhost:18794`.
2. Connect a text model in the first-run wizard or under **Settings → Model providers**. Select a tool-capable model for each role. The workbench uses Raven's provider settings, and both roles can share one model.
3. Open **More → Harness workbench**. Under **My dataset**, choose one or more files and describe the task. Keep the original filenames and formats. Raven uploads the files and snapshots their bytes for this run. The strong model inspects the inputs and writes reusable worker instructions. The weak model applies those instructions to the data. With multiple rounds, the strong model receives the previous instructions and worker output for revision.
4. Inspect **Worker output** in the run card. **Try** repeats the task using the packaged instructions. **Download harness** exports the instructions, model choices, and CLI launcher. Uploaded files remain on the worker. To use a package in another compatible Raven, extract it under `$RAVEN_HOME/agents/`, configure the execution model, and dispatch a task. The launcher accepts plain text or a JSON request such as `{"task":"Summarize the records","files":["uploads/sample.records"]}` referencing uploads on the destination.
5. Select **AppWorld** for a benchmark run with simulator grading. Paste training IDs, upload an ID list, or leave the field empty to use the installed split. The standard preset lets you set training and held-out counts and maximum rounds. Quick trial uses up to three training tasks for one round.

File input follows Raven's existing upload size limit. The reader provides paginated text, Raven document parsers, images for vision-capable models, and raw byte ranges. A model's ability to interpret an unfamiliar binary format depends on its encoding and the task instructions. File runs show the worker's answer. AppWorld supplies an independent grade for benchmark runs.

To start Docker for file-based runs without installing the AppWorld dataset, set `RAVEN_HARNESS_PREPARE_APPWORLD=0` when invoking Compose.

Raven saves credentials, tasks, run history and archives in the Compose data volume. Stop the workbench with Ctrl+C and run the same command to reopen it. To sign in again while the container is running, use the following command.

```sh
docker compose -f docker/harness.compose.yml exec workbench sh /opt/raven/docker/entrypoint.sh signin
```

## Dataset and evaluation

| Preset | Training tasks | Maximum rounds | Held-out tasks |
| --- | ---: | ---: | ---: |
| Quick trial | First 3 | 1 | 0 |
| Standard evaluation | First 12 | 2 | First 6 dev IDs |

These are the default AppWorld presets. The simulator supplies task instructions, starting state and scoring rules. The held-out tasks come from its dev split.

CAHO can finish early when it finds no verified failing target. If CAHO retains the baseline, the workbench packages that exact version. A dash in the held-out field means CAHO did not measure that score.

## Dedicated Linux worker without Docker

Use a root session in a dedicated Linux environment with Git, uv, Node.js 22+, npm and util-linux. Put the source checkout on a path the editor UID can traverse, such as `/opt/raven`. From that checkout, run the following commands.

```sh
sh scripts/prepare-harness.sh
.venv/bin/raven web
```

The script reuses a complete AppWorld installation and fetches the data on first use. It defaults to `$RAVEN_HOME/harness/appworld`, with `RAVEN_HOME` defaulting to `~/.raven`. For compatibility, a checkout-local `appworld_env/` takes precedence if present. An optional `RAVEN_HARNESS_APPWORLD` overrides the dataset location. The worker reads the official `data/datasets/{train,dev}.txt` splits and also accepts existing top-level split files.

The subject uses the selected weak model and its provider connection. An explicit `RAVEN_HARNESS_SUBJECT` must match that model. The legacy checkout-local `state/appworld_subject_deepseek_flash.json` applies when DeepSeek Flash is selected. Keep custom paths absolute. CAHO seals private data, configuration and run files against its isolated editor UID. `RAVEN_HARNESS_RUNS` overrides the default checkout-local `.harness-runs/` history directory.

## Use a downloaded AppWorld harness in another Raven

Prepare AppWorld and configure the weak model's provider on the destination worker. The package records both role selections in `harness-version.json`; replay uses the weak model with the destination's credentials. Unpack the archive into a new directory under its `$RAVEN_HOME/agents/`, restart Raven, and dispatch one AppWorld task ID to the agent named in the manifest. The archive includes the selected source, launcher and CLI agent manifest. Preparation and replay on the same worker reuse the downloaded dataset.

The job card reports training scores, the selected version and a SHA-256 digest for the download. On disk, `job.json` records the selection, `native.json` records CAHO's resolved configuration and `worker.log` contains private diagnostics.

## Round results and generation controls

Start generation or open a past run to enter its Coach conversation. At each completed round, Coach reports whether a candidate was adopted, the version kept, and any measured training and held-out scores. The examples compare observations for the same task. A rejected finalist is labelled separately from the selected version. For uploaded files, compare the worker’s output excerpts across rounds. These runs have no independent accuracy score.

The progress card shows the latest evaluation batch and its return count. The time range estimates the remaining **whole run**. Its label identifies whether it uses completed rounds in this run, similar previous runs, or a rough starting estimate. Slow model requests, retries and final evaluation can extend it.

**Stop after this round** finishes the current round and packages the selected version. The request can be withdrawn before the next round boundary. **Pause** and **Stop now** each ask for confirmation. Both interrupt the job's worker processes. Pausing releases the worker and preserves completed rounds. **Resume** reopens the same run and retries unfinished work. AppWorld can reuse valid clean traces. A provider request already sent may still be billed by the provider.

**Continue from a round** starts a separate run from that round’s selected version when the worker is free. Select the round, the maximum number of new rounds, and optionally a revised optimization goal. The child inherits the data snapshot or AppWorld splits and the model settings. Older runs offer the versions their worker actually stored. New process controls are available for generations launched by the updated worker.


In the workbench, **Goal** accepts a short description of what matters to you. **Ask Coach to restate the goal** uses the selected strong model and the task description, goal and filenames. You can adopt or edit the suggested wording before starting. In the run conversation, **Edit goal** shows the round that will receive the change. Each round keeps the goal it started with, including when an interrupted round resumes. The label above the composer shows whether a message asks Coach a question or sends a requirement to the editor.

After generation, open **Try a new sample** in the run conversation. Choose a retained round, then supply new files, a new text task, or an installed AppWorld task ID outside this run’s training and held-out sets. The optional baseline comparison uses the same sample and execution model. Each trial has its own record. File trials show the outputs for review. AppWorld trials show the simulator’s verdict.

When the page asks you to sign in again, open the fresh link in the same browser profile and origin. The Coach conversation and its saved text draft reopen. During a disconnection the page identifies the last confirmed run status and time.
