# Run the Harness workbench on your own machine

From a normal Git clone of the workbench branch, start the local Raven Web UI with Docker and the Compose plugin.

```sh
docker compose -f docker/harness.compose.yml up --build
```

The first launch installs Raven and AppWorld in separate Python environments, downloads the official AppWorld tasks and grading databases, and builds the web page. It needs internet access for these downloads and the model API. The worker reads the current commit from the clone's Git directory and runs CAHO in its own writable checkout. Host startup requires Git and Docker with Linux containers. The container has its own editor UID.

1. Open the one-time sign-in link printed in the terminal for `localhost:18794`.
2. In the first-run model wizard, select **DeepSeek**, enter your API key, connect, and select a chat model. Finish the wizard. You can update the key under **Settings → Model providers** or use **Model provider settings** in the workbench.
3. Open **More → Harness workbench**. Leave the training list empty to use the downloaded AppWorld training split. To choose particular tasks, upload a text file with one training ID per line, for example `82e2fac_2`.
4. Choose **DeepSeek** and **Quick trial**, then select **Start generation**. The workbench shows the current stage. You can leave the page and come back to it.
5. Select **Try one task** to run the packaged agent through Raven and see its grade. **Download harness** saves the agent for another compatible Raven installation.

Raven saves credentials, tasks, run history and archives in the Compose data volume. Stop the workbench with Ctrl+C and run the same command to reopen it. To sign in again while the container is running, use the following command.

```sh
docker compose -f docker/harness.compose.yml exec workbench sh /opt/raven/docker/entrypoint.sh signin
```

## Dataset and evaluation

| Preset | Training tasks | Maximum rounds | Held-out tasks |
| --- | ---: | ---: | ---: |
| Quick trial | First 3 | 1 | 0 |
| Standard evaluation | First 12 | 2 | First 6 dev IDs |

The workbench currently supports AppWorld. The text upload selects tasks from its training split. The simulator supplies their instructions, starting state and grading rules. All evaluation runs on the user's worker. Both presets send model requests using the user's account. The optional mixed preset also needs a TokRouter GPT endpoint configured in Raven.

CAHO can finish early when it finds no verified failing target. If CAHO retains the baseline, the workbench packages that exact version. A dash in the held-out field means CAHO did not measure that score.

## Dedicated Linux worker without Docker

Use a root session in a dedicated Linux environment with Git, uv, Node.js 22+, npm and util-linux. Put the source checkout on a path the editor UID can traverse, such as `/opt/raven`. From that checkout, run the following commands.

```sh
sh scripts/prepare-harness.sh
.venv/bin/raven web
```

The script reuses a complete AppWorld installation and fetches the data on first use. It defaults to `$RAVEN_HOME/harness/appworld`, with `RAVEN_HOME` defaulting to `~/.raven`. For compatibility, a checkout-local `appworld_env/` takes precedence if present. An optional `RAVEN_HARNESS_APPWORLD` overrides the dataset location. The worker reads the official `data/datasets/{train,dev}.txt` splits and also accepts existing top-level split files.

The subject uses the DeepSeek connection configured in Raven, with the experiment's pinned model and settings. An existing `RAVEN_HARNESS_SUBJECT` override or checkout-local `state/appworld_subject_deepseek_flash.json` continues to work. Keep custom paths absolute. CAHO seals private data, configuration and run files against its isolated editor UID. `RAVEN_HARNESS_RUNS` overrides the default checkout-local `.harness-runs/` history directory.

## Use a downloaded harness in another Raven

Prepare AppWorld and configure DeepSeek on the destination worker as above. Unpack the archive into a new directory under its `$RAVEN_HOME/agents/`, restart Raven, and dispatch one AppWorld task ID to the agent named in `harness-version.json`. The archive includes the selected source, launcher, CLI agent manifest and version record. The destination uses its own dataset and model credentials. Preparation and replay on the same worker reuse the downloaded dataset.

The job card reports training scores, the selected version and a SHA-256 digest for the download. On disk, `job.json` records the selection, `native.json` records CAHO's resolved configuration and `worker.log` contains private diagnostics.
