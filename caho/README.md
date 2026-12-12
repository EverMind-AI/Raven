# CAHO — Causal Adversarial Harness Optimization

CAHO 是构建在本仓库原生 Raven AppWorld Harness 之上的因果对抗演进引擎。它与经典 [Evolver](../evolver/README.md) 共用 Harness 可编辑白名单、`raven-code` 编辑适配器和演进 Skill，可在同一模型组合和训练集上运行对照。

在这个 Raven 分支中，从网页侧栏的「更多 → 鸦作坊」进入。工坊会固定当前 Raven 基线、选择 AppWorld 训练题并生成实验配置。下文保留原始 CAHO 实验配置的说明；其中的提交号和数据路径属于原实验仓库。新版网页的环境要求、产物格式和安装步骤见 [鸦作坊指南](../docs/harness-workbench.md)。

接入自己的任务时，从 [CAHO 使用指南](USAGE_GUIDE.md) 开始。指南覆盖数据划分、评测后端、编辑期试跑接口与运行验收。

---

## 一、核心流程与关键机制

1. **4 角色 + 工具执行全链路插桩（5 处边界，`schema_version=2`）**
   - `caho/runtime/instrumentation.py` 捕获 **planning、memory、capability、action、tool_execute** 五处边界，记录 `Checkpoint`，前缀模型响应根据 `request_digest` 复用。
   - 正常前向重放时运行至分叉点前对前缀实际执行；一旦候选修改早期模块导致请求或步骤序列在 `k*` 前偏离（`prefix_diverged_at`），自动切换为真实 live 执行，不再喂入陈旧缓存输出。
2. **红队流形内对抗扰动（`caho/red_team/`）**
   - 在**严格理想 Provider 假设**下，每轮默认提议 8 个变体。选题优先覆盖较少评测的训练题族，并参考通过轨迹里的 API 名称来匹配扰动。四种基础扰动为等价指令改写、字典键重排、API 文档重排和良性 stdout 提示。每轮预留两道组合扰动，分别组合指令与 stdout、API 文档与返回值顺序。环境 stdout 在 HTTP `/execute` 响应层注入，早于候选 `tool.py` 解析。
   - `AppWorldValidityGate` 对含指令改写的变体执行双向语义等价判定，并用官方 `compiled_solution.py` 校验环境扰动。有效翻转按题目和具体扰动去重后入池。容量默认为本次训练题数的一半，向下取整且至少为 1。AppWorld 的 90 道训练题对应 45 个样本，也可通过 `caho.n_adv_max` 指定固定容量。轮次记录包含题族覆盖、组合数、重复数和实际入池数。
3. **蓝队反事实因果定位与并行修复（`caho/blue_team/`）**
   - `CounterfactualLocalizer` 在多个目标的失败轨迹上各自探测边界，按 `CTE` 选取修复模块 `m*` 与分叉步 `k*`。
   - 最新实验把普通编辑预算分配到 3 或 5 个自适应机制槽，另给 GSME 留独立预算。旧视角调度仍可使用 `editor.strategies` 指定工程视角。
   - `RavenCodeCausalRepairer` 复用编辑适配器生成隔离配置，在独立 worktree 中并行编辑同一父版本。它加载 `harness-evolving` Skill，默认单次编辑超时 1800 秒，温度 0.2。
4. **L0 / L1 / L2a / L2b 四阶段门控与周期性盲测（`gatekeeper.py` & `run_caho.py`）**
   - **L0 (`static_gate.py`)**：先规范化相对路径防 `..` 绕过，校验严格落在 `benchmarks/appworld/` 与 `raven/agent/` 之内（排除 `evolve/` 等不可变核），并做语法/导入检查。
   - **L1**：默认对冻结父版和候选的同一目标题做整题配对试验，在 `l1_target_looks: [3, 5, 9]` 的复核点估计通过率差和改善概率。默认改善概率达到 0.8 时放行，低至 0.2 时淘汰。用尽预算且证据不足时，候选仍可经干净锚点进入后续门控。分叉诊断单独记录，完整性违规仍会淘汰。可用 `caho.l1_target_mode: single_replay` 复现实验旧口径。
   - **L2a / L2b**：`caho.l2a_mode: all`（默认）将通过 L1 的候选全部送入 L2b。`paired_clean` 先在同一批 `l2a_clean_subset` 道训练题上与父版本配对，只用净少通过数过滤，至多允许 `l2a_max_pass_drop`（默认 1）次。无有效配对时交给 L2b 判断。训练集小于或等于初筛规模时直接全量确认。所有入围候选都补齐 L2b，复用同轮初筛的有效试验。晋级要求干净集零净退化且任务损失 `J = L_clean + beta_adv × L_adv` 严格下降，合格候选中取相对父版本 `J` 降幅最大者。Token 用量仅用于遥测，所有结果记录在 `gate.l2b_results`。
   - **轮内重试**：没有候选晋级时，复用同一父版本的有效训练轨迹，带着对抗池和门控反馈从红队重新搜索本轮。 `caho.max_round_attempts` 默认允许 3 次尝试，用尽后保留当前父版本和未完成轮次。
   - **按轮抽样**：设置 `caho.round_sample_size` 和 `round_sample_seed` 后，每轮从训练集无放回抽取固定数量的题。同轮父子确认、目标选择和重试共用落盘的子集。对抗比较仅使用该子集内的样本，GSME 按同子集相对 H₀ 的增益排序。SpreadsheetBench 标准配置每轮取 100 题。
   - **周期确认和盲测**：每 `periodic_k3_every`（默认 5）轮及最终轮，候选与父版本均用 `K=3` 做 L2b 对照，晋级后在封存集上盲测。`--smoke` 使用 `K=1`，每轮试一次并跳过盲测。
   - **Option A 持久 infra 配对剔除**：`fork_runner` 未写出结果时亦落盘带 `infra_error` 的审计轨迹，但持久 infra 失败不计入 `clean_loss`/`adv_loss` 错题分母，而在基线与候选间配对剔除，并在 `GateDecision.infra_report` 记录 `baseline_infra_tasks` / `candidate_infra_tasks` / `adv_infra` / `excluded_paired_clean_tasks`、在 `telemetry.jsonl` 记录 `clean_infra_tasks` / `blind_infra_tasks`；此外，批次执行后通过 `git status` 与树状 `(mtime_ns, ctime_ns, size) stat` 快照校验 `worktree` 写篡改，任何跑批改文件的候选在 L1 / L2a / L2b 均被硬拒收。

---

## 二、目录结构

```text
caho/
├── configs/
│   └── appworld_glm53.yaml         # AppWorld 主配置（模型、超参、K=3 周期与 privsep 封存列表）
├── red_team/
│   ├── operators/
│   │   ├── base.py                 # 扰动算子抽象基类
│   │   └── appworld_operators.py   # AppWorld 算子集合（严格理想 Provider 流形内扰动）
│   ├── auditor.py                  # 白盒红队审计与轨迹翻转搜索
│   ├── validity_gate.py            # 对抗样本语义等价性校验
│   └── adv_pool.py                 # 滑动对抗样本池与反坍缩权重
├── blue_team/
│   ├── counterfactual.py           # 分叉点反事实干预与因果模块定位 (m*, k*)
│   ├── targets.py                 # 多目标选择、逐目标定位与门控反馈
│   ├── repairer.py                 # 并行 Raven-Code 修复器封装（.caho_context 快照与 privsep 联动）
│   ├── slots.py                   # 编辑槽位约束、激活记录与训练初筛题族轮转
│   ├── gsme.py                    # 归档、供体源码准备与重组目标题复验
│   └── gatekeeper.py               # L0 / L1 / L2a / L2b 门控、Option A 配对剔除与多目标选择
├── runtime/
│   ├── appworld_pool.py            # AppWorld environment HTTP 服务池管理
│   ├── evaluator.py                # 统一稳定 worktree 评测、retry 与 worktree 篡改检测
│   ├── fork_runner.py              # 候选 Harness 原生执行与分叉重放 runner
│   ├── instrumentation.py          # 4 角色 + 工具执行（5 处边界）Hook 插桩与 StepTracker
│   ├── privsep.py                  # 基于 Unix 权限与 setpriv (uid 65534) 的盲测封存隔离
│   └── static_gate.py              # 规范化路径白名单与 L0 静态检查
├── telemetry/
│   ├── analyzer.py                 # 候选 LOC / 圈复杂度 / Prompt 长度分析
│   └── logger.py                   # JSONL 遥测与累计 Token 用量记录（telemetry.jsonl）
├── run_caho.py                     # CAHO 主循环入口及 CAHOState（state.json）断点持久化
├── eval_commits.py                 # 给定 commit SHA 在指定 split 上的独立复测工具
└── types.py                        # 核心数据结构定义
```

---

## 三、快速开始与常用命令

在仓库根目录 [harness_autobuild](..) 执行（均使用 `.venv` / `uv run --frozen`）：

```bash
# 1. 3 题 1 轮快速冒烟（默认端口 8670，自动关闭周期 K=3 与盲测）
uv run --frozen python -m caho.run_caho \
  --config caho/configs/appworld_glm53.yaml --smoke

# 2. GLM-5.3-Flash 配置，计划 15 轮，端口 8640–8647
uv run --frozen python -m caho.run_caho \
  --config caho/configs/appworld_glm53.yaml

# 可选消融 / 调试参数：
#   --ablation {none,w/o-redteam,w/o-forking,off-manifold}
#   --max-rounds N
#   --port P
#   --phase0-check N   # 在 N 个任务上验证 Phase 0 fork-replay Go/No-Go 一致性

# 3. 对历史或候选 commit 在 dev/train split 上做独立批量评测
uv run --frozen python -m caho.eval_commits \
  --config caho/configs/appworld_glm53.yaml \
  --commits H0=<sha0> H4=<sha4> \
  --out-dir work/eval_commits_out \
  [--split appworld_env/dev.txt] [--port 8650] [--conc 4] [--max-infra-retries 2] [--no-reuse]

# 4. 检查（或应用）privsep 封存权限，确认 uid 65534 无法读取任何封存路径
uv run --frozen python -m caho.runtime.privsep --config caho/configs/appworld_glm53.yaml
uv run --frozen python -m caho.runtime.privsep --config caho/configs/appworld_glm53.yaml --apply
```

---

### SpreadsheetBench V1 Verified

使用 [SpreadsheetBench Verified 配置](configs/spreadsheetbench_verified.yaml)，模型与 AppWorld 分组相同。默认按任务 ID 的 SHA-256 顺序划分 298 道训练题和 100 道留出题，排除发布方在清单中标记的 2 道题。使用 `subject.dataset` 和可选的 `subject.test_dataset` 指向同格式工作簿归档。也可通过 `train_task_file` 和 `test_task_file` 指定题号。新划分或新指标使用独立的 `work_dir`。

主指标为任务级通过率。`spreadsheet_cells` 使用 LibreOffice 重算工作簿，再比较指定区域中的单元格值，整个区域完全匹配才通过。每份工作簿的重算上限为 180 秒，外层等待为 195 秒。`spreadsheet_cached_cells` 直接比较已有缓存值，适用于不依赖公式重算的调试。封存集默认每题重复 3 次，报告有效试验的平均单次通过率。

工作簿输入、执行和评分使用离线 Docker 容器。Raven 只能调用工作簿执行工具，模型生成的 Python 与可演化的执行包装器在容器中运行。候选文件与参考文件各自在独立容器重算，评分器随后比较缓存值。编辑器的可改范围为 `benchmarks/spreadsheetbench/harness/`，并沿用 CAHO 的训练目标、分叉、晋级和 GSME 流程。

`editor.target_check_budget` 控制每个普通候选的编辑期检查次数，SpreadsheetBench 标准配置为 5。概率 L1 模式下，每次 `mcp_caho_check_target` 冻结当前文件，以正式 L1 首档收集父版和候选的有效整题配对，默认 3 对。结果包含逐对评分计数、错误诊断、激活和改善概率。有可用分叉点时，单独补充候选重放诊断。同一快照复用配对记录，正式门控独立执行。工具按单题时限和并发计算独立截止时间，编辑器保留 30 分钟编辑时间和各次工具预算。截止时返回已完成配对及不足原因。试跑记录写入 `editor_target_checks/`。

```bash
docker build -t caho-spreadsheet:verified-recalc180 caho/runtime/spreadsheet
uv run --frozen python -m caho.run_caho --config caho/configs/spreadsheetbench_verified.yaml --phase0-check 1
uv run --frozen python -m caho.run_caho --config caho/configs/spreadsheetbench_verified.yaml --smoke
uv run --frozen python -m caho.run_caho --config caho/configs/spreadsheetbench_verified.yaml
```

数据归档包含 `dataset.json` 与成对的输入和参考工作簿。每条清单记录提供 `id`、`instruction`、`spreadsheet_path` 和 `answer_position`。同一接口内替换数据和评分参数即可复用演化流程。其他执行环境需要先实现自己的适配器。

## 四、权限隔离与盲测封存（`privsep`）

`raven-code` 修复器执行任意代码/Shell 时若以 `root` 身份运行，即便加了提示词或工作区护栏仍可能读取 `dev.txt`、`ground_truth` 或历史盲测结果。`caho/runtime/privsep.py` 通过标准 Unix 权限消除越权读取风险：

1. 启动时对 `isolation.sealed_paths` 中的目录（`appworld_env`、`work` 及可选归档目录 `../harness_autobuild_caho/work`）执行 `chmod go-rwx`，并用 `setpriv` 以 `uid/gid 65534` 实测所有路径均不可读，**任一暴露即 fail-closed 终止**；
2. 主进程（`subject` 评测、AppWorld Server、旧 Evolver）以 `root` 运行（保留 `CAP_DAC_OVERRIDE`），完全不受 `chmod go-rwx` 影响；
3. 每个修复候选的工作区与临时 `RAVEN_HOME` / 挂载的 `skills/` 均建在被 gitignore 的 `.caho_sandbox/repair/` 下，经 `privsep.grant()` 临时赋权给 `65534`，启动 `agents/raven-code/run.py --sealed`，运行结束后立即 `reclaim()` 回 `root`；
4. `.caho_sandbox/runtime` 维护一套 `uid 65534` 可执行且通过 `_caho_host_site.pth` 链接主机 venv 依赖的轻量化 Python 副本，并在 `sandbox_env()` 中将其 `bin/` 前置到 `PATH`。

---

## 五、关键配置说明（`caho/configs/appworld_glm53.yaml`）

`caho.repair_targets_per_round` 默认每轮最多选 3 个不同的训练任务。优先兼顾当前父版本
的红队翻转与干净错题，再选其他题族。同一原题的多个变体至多占一个位置。红队当轮没有
新翻转或目标不足时，可在当前父版本复验池里仍标记为失败的变体。设为 1 时，每轮集中修一题。

每个目标独立做反事实定位，普通编辑槽在这些目标间轮转分配，目标总数受本轮编辑预算约束。
自适应模式下，有任一目标满足扩容条件即可开到 5 槽。每个普通候选在自己负责的目标题过 L1，
GSME 重组仍在供体目标过 L1，所有幸存者共用同一父版本做 L2b。每轮最多一个版本晋级。
逐目标的归因和候选 ID 记录在 `repair_targets`，`counterfactual` 保留首个目标供旧工具读取。

`editor.mechanism_slots` 在正式运行默认启用。前三个编辑候选分别承担文案、运行时机制
和替代假设；候选预算和 GSME 的独立预算沿用现有配置。单候选模式使用运行时槽。
运行时槽要求有真实执行路径和匹配的 activation beacon；目标题通过但机制未触发时，
不会晋级到 L2a。训练初筛按题族轮换变体，全量 L2b 和盲测口径保持一致。
设为 `false` 可恢复旧视角分配和固定初筛题序。`--smoke` 使用快速路径。

[GLM 自适应槽位对照配置](configs/appworld_glm53_adaptive_slots.yaml) 启用
`editor.adaptive_slots: true`，将 `editor.k_candidates: 5` 作为每轮普通编辑的上限。
普通轮次用三个基础槽。反事实干预让目标题完整翻盘且没有使用耦合回退时，
才增加第二个运行时槽和一个减法槽。第二个运行时槽优先使用另一个已翻盘的模块边界，
否则在原归因的上游或下游选择不同调用点。两个运行时槽都需要独立的激活记录；
减法槽必须净减少非空白内容。GSME 使用单独的预算。

`caho.recombinations_per_round` 默认是 `1`，设为 `0` 可关闭 GSME。它单独控制
每轮的 Raven-Code 重组调用数。`editor.k_candidates` 控制普通修复调用数。每个「补丁作用面 × 因果模块」
保留一个通过 L1 且在 L2b 超过固定 `H_0` 的候选。入档按冻结的训练集 seed-0
样本比较，完整覆盖该有效队列的候选才参与排序。即使候选未超过当前父版本，
只要超过 `H_0` 也能入档。

重组时，Raven-Code 可以阅读所有合格供体的改前和改后源码、改动摘要和训练目标。
Agent 自选一个供体或跳过，通过编辑当前工作树、复用独立模块和接入调用点完成组合。
系统校验返回的供体 ID 并保留来源。L1 用供体自己的失败样本验证重组，然后继续经过普通候选使用的
L2a/L2b。归档、谱系和尝试记录随 `state.json` 保存。此前的 CAHO state 可以恢复，
归档从续跑后的轮次开始积累。`--smoke` 默认关闭重组。

| 配置段 | 关键字段 | 含义 |
|---|---|---|
| `subject` | `runtime_config`, `appworld_data_root`, `train_task_file`, `test_task_file`, `base_port`, `conc`, `task_timeout_s` | 基座运行配置、90 道训练题、57 道封存评测题及评测并发。单题超时默认 400 秒 |
| `meta_model` | `model`, `reasoning_effort`, `max_tokens` | 红队、有效性判定和因果定位用的元模型。GLM 示例用官方 DeepSeek-Flash（`max`），最新多目标实验用 TokRouter GPT-6.2-sol（`xhigh`） |
| `editor` | `model`, `timeout_s: 1800`, `temperature: 0.2`, `k_candidates`, `parallel_candidates`, `adaptive_slots` | Raven-Code 的模型、候选预算及并行设置。GLM 示例预算为 8，最新多目标实验采用 3 或 5 个自适应普通槽位 |
| `caho` | `max_rounds: 15`, `beta_adv: 0.5`, `epsilon_clean: 0.0`, `periodic_k3_every: 5`, `periodic_k: 3` | CAHO 损失权重、洁净零退化阈值与周期性 `K=3` + 盲测调度 |
| `isolation` | `enabled: true`, `sandbox_uid: 65534`, `sealed_paths` | `privsep` 降权与封存目录清单 |

---

## 六、单元测试

```bash
uv run --frozen pytest \
  tests/test_caho_all.py \
  tests/test_caho_review_fixes.py \
  tests/test_caho_multi_target.py \
  tests/test_caho_mechanism_slots.py \
  tests/test_caho_gsme.py \
  tests/test_caho_red_team.py \
  tests/test_evolver_raven_code_editor.py
```

> 若需同时并发运行多个演化实验（如 CAHO 与 `evolver` 并发），请为另一组实验使用 `git clone --shared` 独立目录，切勿共享同一 checkout 的 `.git` 状态。
