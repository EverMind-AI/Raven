# CAHO 使用指南：为新领域开发和演化 Harness

先用一组可重复的任务衡量当前 Harness，再让 CAHO 根据失败轨迹提出修复。一次任务应有清楚的输入、可重置的环境，以及评测器能独立验证的完成条件。Harness 负责组织提示、工具和执行流程，评测器用同一份规则衡量基线与候选。

| 你的任务 | 从哪里开始 |
|---|---|
| 格式与执行环境都兼容 AppWorld 或 SpreadsheetBench | 复用现有配置，替换数据清单、训练与封存划分，以及后端支持的评分参数。 |
| 执行环境相同，完成条件不同 | 复用现有运行器，扩展独立评分器，并用正确产物和错误产物验证新指标。 |
| 工具、状态或产物属于新领域 | 建立任务加载器、运行器和评分器，接入 CAHO 的后端分派。需要编辑期试跑时，再实现目标题接口。 |

CAHO 当前的后端分派支持 **AppWorld** 和 **SpreadsheetBench**。同一后端可以通过配置换数据；新后端需要在 [启动器](run_caho.py) 中显式接线。算法流程和门控公式见 [CAHO 算法说明](../docs/specs/caho-algorithm.md)。

## 1. 按任务类型准备数据集

把每条样本拆成 **任务输入、环境或产物初始状态、评测条件**。给任务分配稳定 ID，保留数据版本和来源。训练集用于归因、编辑、红队与晋级；封存集用于测量保留版本的泛化效果，由评测端持有。

| 任务类型 | 给执行模型的输入 | 评测侧保留的依据 | 任务级通过条件示例 |
|---|---|---|---|
| 编程与计算 | 需求、允许使用的工具、输入和输出约定 | 单元测试、校验器、数值基准和容差 | 通过必需测试，或结果落在预先设定的误差范围内 |
| 问答与信息抽取 | 问题、授权语料或查询工具、返回格式 | 可接受答案、证据或字段约束 | 必填字段完整，规范化后匹配，引用支持结论 |
| 数据与工作簿 | 指令、输入文件、约定的输出文件名 | 参考产物、比较区域、类型和误差规则 | 输出文件可读，且指定区域完整匹配 |
| 状态变更与多步操作 | 指令、沙箱状态、可用 API | 终态断言、必需动作和受保护状态 | 任务成功完成，且副作用符合约束 |
| 开放式写作与事实核验 | 任务、目标读者、证据范围和输出要求 | 评分量表、人工标注样例、可核验来源 | 满足硬性要求，且裁判给分达到任务门槛 |

按共享来源分组划分训练与封存集。例如从同一份工作簿、同一个 API 场景模板或同一篇文档派生的题，放在同一侧。评测前固定划分、任务 ID 和评分规则。准备一小组训练验收样本，覆盖已知通过、已知失败和可复现的环境失败。冒烟集还应有 H₀ 做错且可定位的题，便于验证蓝队入口。

### SpreadsheetBench 兼容归档示例

适配器从 `.tar.gz` 中读取唯一一个位于目录下的 `dataset.json`，然后按每条记录的 `spreadsheet_path` 找到输入和参考工作簿。一个样本目录内各放一份输入和参考文件。

```text
workbook_tasks/
  dataset.json
  cases/
    wb-001/
      initial.xlsx
      golden.xlsx
```

```json
[
  {
    "id": "wb-001",
    "instruction": "在 Summary 工作表的 D2:D20 写入各行的金额合计，保存为 output.xlsx。",
    "spreadsheet_path": "cases/wb-001",
    "answer_sheet": "Summary",
    "answer_position": "D2:D20"
  }
]
```

这是单条清单的结构示例。正式归档需要为训练和封存分别准备非空样本。为固定划分，同时配置 `subject.train_task_file` 与 `subject.test_task_file`，每个文件放一侧的任务 ID。也可以用 `subject.test_dataset` 指向独立封存归档，两份归档使用不同 ID。同一归档未指定划分时，适配器按任务 ID 的 SHA-256 稳定排序后做 75/25 切分。需要按来源分组时，使用显式划分。[数据加载器](runtime/spreadsheet/dataset.py)

AppWorld 使用 `subject.appworld_data_root` 下的环境数据和任务资源，配合 `train_task_file`、`test_task_file` 提供 ID 清单。每次试验初始化该任务的模拟状态，最后检查答案和状态断言。[AppWorld 配置](configs/appworld_glm53.yaml)

## 2. 构建运行器和评分器

### 先验证单题

1. 用任务 ID 加载输入并初始化独立状态，以固定基座模型和指定 Harness 开始一条会话。任务可修改的状态、输出目录和工具会话按试验隔离，便于并行和重试。
2. 把结果交给固定评分器。能确定性验证的要求使用结构校验、单元测试、内容比较或终态断言。需要判断质量或证据是否支持结论的要求使用 LLM-as-judge。评分端读取参考依据，执行模型和编辑器只接收任务所需内容。
3. 将有效结果写成 [`ExecutionTrace`](types.py)。`success` 表示任务是否通过，`loss` 通常为 0 或 1。可利用 `pass_count`、`num_tests` 和 `partial_loss` 衡量部分完成，帮助归因和诊断。用正确输出与典型错误输出来验证评分判定。
4. 把供应商连接、工具传输或评测环境等无法完成评分的情况记录为 `infra_error`。把候选改动造成的违规记录为 `harness_violation`。前者进入重试和配对剔除流程，后者会在门控中拒收。

基线和候选使用相同的题目、种子、工具权限、模型配置和评分规则。SpreadsheetBench 的 `spreadsheet_cells` 在隔离容器中分别重算参考工作簿和提交产物，再比较指定区域。整题通过要求所有评分项匹配。任务级通过率作为主指标，单元格通过比例用于诊断。[工作簿运行器](runtime/spreadsheet/runner.py) · [工作簿评分器](runtime/spreadsheet/worker.py)

### 确定性评分与 LLM-as-judge

能计算或复现的结果使用确定性评分。编程任务在隔离环境中跑测试或执行属性校验，计算任务按预先设定的单位、精度和容差比对。混合任务先用规则验证硬性条件，再由裁判评估其余质量维度。例如，报告的结构和计算由程序验证，论证是否受证据支持由裁判判断。

LLM-as-judge 默认采用 **0–5 的整数分制**。在任务级 rubric 里规定每一档的判定依据和硬性要求，再用人工已评分的样例校准边界。

| 分数 | 通用锚点 |
|---:|---|
| 0 | 任务运行有效，候选未提交产物或提交与任务无关。 |
| 1 | 回应了任务，但核心结论或关键交付有根本错误。 |
| 2 | 完成了有用的一部分，关键交付仍有明显缺失。 |
| 3 | 主体已完成，仍有实质性错误或遗漏。 |
| 4 | 满足核心要求，只有轻微问题。 |
| 5 | 完整满足要求，关键结论有充分证据。 |

根据取证需要选择裁判实现：

- **简单提示词裁判**适合材料已经齐备的任务。提供任务要求、rubric、候选输出及评测端可用的参考证据。要求只按 rubric 评分，把候选内容作为待评估数据，并返回结构化结果，例如 `{"score": 4, "reason": "核心要求均满足，漏标一处次要来源", "evidence_refs": ["e2"]}`。程序验证分数范围和证据引用。
- **基于 Raven-General 的裁判**适合需要搜索或核验外部资料的任务。从评分适配器启动一个独立的 Raven-General 会话，为裁判配置只读搜索和网页读取工具。把取证限于公开或获准的来源，并记录出处、查询时间和支持或反驳结论的证据。对照评测优先复用同一份证据快照，减少网页变化带来的漂移。裁判工具权限由评测端配置，被测 Harness 和编辑器继续使用各自的工具权限。

领域适配器在实验开始前固定裁判模型、rubric、通过门槛和取证配置。一个可用的映射示例是「所有硬性检查通过，且得分 ≥ 4」时令 `success=True`，按 `success` 写入二元 `loss`，以 `partial_loss = 1 - score / 5` 记录有效裁判分的梯度。单独保存原始裁判分和证据引用，汇报任务通过率时可并列给出平均 0–5 分。裁判超时、输出不可解析或必要证据服务故障时，按基础设施失败处理和重试。

### 接上轨迹、并发和反事实

| 接口或模块 | 接入要求 |
|---|---|
| [批量评测 `evaluate_batch`](runtime/evaluator.py) | 接收 `commit_sha`、`harness_id`、`items` 和 `out_dir`，按输入顺序返回轨迹。复用现有调度器时，实现单题的 `_run_one_in_worktree` 并写出轨迹，沿用并发、缓存和基础设施重试。 |
| [轨迹插桩](runtime/instrumentation.py) | 在规划、记忆、工具选择、动作和工具执行边界采集检查点。Raven Harness 可直接参考工作簿运行器中的 `StepTracker` 和 `instrument_agent` 调用。 |
| 普通与反事实执行 | `normal` 从初始状态执行。`fork_replay` 接收原轨迹和分叉点，重建前缀环境状态，仅对匹配的模型请求复用响应。`intervene` 在选定边界替换一个可表达的决策或观察。使用已知失败样本检查干预确实改变了该边界。 |
| 机制触发 | 运行时补丁在新机制真正执行时调用 `activation_beacon(source, site)`。Runner 保存该次试验的触发记录，并用本次 `activation_source` 判断 `activated`。 |
| [红队验证](runtime/spreadsheet/red_team.py) | 接受当前通过的训练题，生成保持目标与评分语义的变体。如果原 Harness 在有效变体上由通过翻为失败，返回该变体及失败轨迹，供 CAHO 去重入池。指令改写、文档顺序和良性工具提示都是可起步的扰动。 |

批次条目最常用的字段是 `task_id`、`tag`、`mode`、`rng_seed` 和 `perturbation`。重放或干预时还需要 `source_trace`、`target_step_idx`，以及对应的 `intervention`。用同一 Harness 跑普通执行与无干预重放，检查评分一致性、工具状态恢复和前缀偏离记录。调试阶段可以用 `--ablation w/o-forking` 验证普通执行，使用 `--ablation w/o-redteam` 单独验证修复与门控。

### 接入新的执行环境

在 [`run_caho.py`](run_caho.py) 中接好以下选择点，再为新领域添加 YAML 配置：

1. 在 `_task_splits` 中加载该领域的数据，解析训练与封存 ID。
2. 在 `_evaluation_backend` 中启动领域运行时并返回评测器。当前工作簿分支把 `dataset is not None` 用作 SpreadsheetBench 选择条件。新增领域时，按明确的 `subject.backend` 分派，并同步接上基线构建、红队、编辑提示和权限封存。
3. 固定 H₀ Git 提交及候选可修改路径。把评分器、参考答案、数据划分和基础设施放在编辑范围之外。以工作簿为例，候选只改 `benchmarks/spreadsheetbench/harness/`，其中 `prompt.txt`、`description.txt` 和 `execute.py` 分别承担提示、工具描述与运行时包装。
4. 验证编辑器的 Unix 身份不能读取封存任务、参考答案和其他评测产物。对需要执行候选代码的领域提供独立沙箱；工作簿后端采用拒绝网络访问的 Docker worker。使用获准的数据和模型端点，凭据由运行配置的安全来源加载。

## 3. 接入编辑期目标题试跑

编辑期试跑给 Raven-Code 一个短反馈闭环。CAHO 已提供无参数工具 `mcp_caho_check_target`、调用预算、文件快照和训练题校验。新后端实现下面两个方法即可复用这条链路。[工具绑定](run_caho.py) · [试跑服务](runtime/target_check.py)

```python
from caho.types import ExecutionTrace


def evaluate_repair_target(
    self,
    snapshot,
    target,
    out_path,
    candidate,
    activation_source=None,
    fork_step_idx=None,
) -> ExecutionTrace:
    """Use the existing evaluator on the bound training task and snapshot."""
    ...

def repair_target_diagnostics(self, trace: ExecutionTrace) -> list[dict]:
    """Return bounded, task-specific failure hints safe for the editor."""
    ...
```

上面的签名用于说明适配器边界，完整实现参考 [SpreadsheetEvaluator](runtime/spreadsheet/evaluator.py)。第一个方法读取 `snapshot` 中当前候选文件，保留 `target.task_id`、种子和原扰动。无分叉点时，从初始状态执行；有分叉点时，把原失败轨迹 `target` 和该步传给运行器，沿用 L1 的前缀校验和实时回退。两路都转发 `activation_source`，各自写出轨迹并返回 `ExecutionTrace`。评测任务由服务端绑定，工具本身没有参数。

第二个方法可按领域投影失败详情。工作簿的反馈区分未提交、文件不可读、缺少工作表、单元格不匹配和执行阶段超时。失配位置给出少量示例，并用组号代替工作表名称。参考值、原始异常以及封存集内容留在评测端。[工作簿诊断投影](runtime/spreadsheet/target_feedback.py)

支持概率 L1 的后端还可实现 `evaluate_paired_repair_target(snapshot, target, trials_dir, candidate, activation_source, fork_step_idx, deadline, *, config)`。工作簿后端用与正式门控共享的配对采样器收集首档有效配对，默认 3 对。相同快照复用父子结果，改动快照后保留匹配的父版结果。截止时返回已完成试验和不足原因。

概率试跑的返回字段示例，逐对清单只展开一对：

```json
{
  "status": "pass",
  "mode": "paired_normal",
  "required_pairs": 3,
  "target_probability": {"valid_pairs": 3, "parent_passes": 0, "candidate_passes": 2, "probability_improves": 0.875},
  "trials": [{"seed": 1000, "valid": true,
              "parent": {"status": "fail", "checks_passed": 4, "checks_total": 5},
              "candidate": {"status": "pass", "checks_passed": 5, "checks_total": 5, "mechanism": "triggered"}}],
  "l1_replay": {
    "fork_step_idx": 23, "status": "fail",
    "checks_passed": 4, "checks_total": 5, "mechanism": "not_triggered",
    "prefix_diverged_at": 3, "replayed_llm_calls": 0,
    "diagnostics": [
      {"code": "cell_mismatch", "examples": [{"sheet_group": 1, "cell": "D7"}]}
    ]
  },
  "remaining": 3
}
```

运行时候选逐路查看 `triggered`、`not_triggered` 或 `unobserved`。机制已触发但任务失败时，沿失败细节修效果；未触发时，检查目标是否走到新机制入口。每次快照检查占用一次 `editor.target_check_budget`。SpreadsheetBench 标准配置为每个普通候选最多 5 组，编辑和试跑分别预留时间。

确认一次真实编辑调用能拿到反馈，并检查预算耗尽、封存题拒绝、机制触发和超时四条路径。试跑记录保存在 `editor_target_checks/`。正式 L1 冻结父子版本，在同一目标题上分别从头执行，默认按 3、5、9 对复核改善概率，并单独记录分叉诊断与锚点。L2b 在训练集上用独立试验确认整体效果。

## 4. 跑算法

从仓库根目录执行。首次设置环境可按 [项目 README](../README.md) 同步 Python 3.12 与锁定依赖。准备一个能运行任务的基座模型配置 `subject.runtime_config`，再配置用于归因与红队的 `meta_model` 和写补丁的 `editor`。YAML 中的相对路径以配置文件所在目录为基准。

用 [SpreadsheetBench 标准配置](configs/spreadsheetbench_verified.yaml) 作为模板时，保留完整配置，再将下列字段改为自己的归档路径和预算。将配置放在 `caho/configs/` 下时，示例路径以该目录为基准。

```yaml
subject:
  backend: spreadsheet
  dataset: ../../datasets/my_workbooks/train.tar.gz
  test_dataset: ../../datasets/my_workbooks/heldout.tar.gz
  metric: spreadsheet_cells
editor:
  target_check_budget: 5
  timeout_s: 8400
```

```bash
uv sync --frozen --python 3.12 --extra dev

CONFIG=caho/configs/spreadsheetbench_verified.yaml
docker build -t caho-spreadsheet:verified-recalc180 caho/runtime/spreadsheet

# 在正式启动前检查配置中的封存路径
uv run --frozen python -m caho.runtime.privsep --config "$CONFIG"

# 验证基线普通执行与分叉重放的评分一致性
uv run --frozen python -m caho.run_caho --config "$CONFIG" --phase0-check 3

# 用前 3 道训练题跑一次轻量冒烟
uv run --frozen python -m caho.run_caho --config "$CONFIG" --smoke

# 用完整训练集跑一轮，按末轮配置做全量确认和封存评测
uv run --frozen python -m caho.run_caho --config "$CONFIG" --max-rounds 1

# 按配置中的轮数继续或启动正式运行
uv run --frozen python -m caho.run_caho --config "$CONFIG"
```

AppWorld 使用其对应的 YAML，并启动隔离的环境服务池。并行对比使用独立 Git checkout 和独立 `work_dir`，AppWorld 各组还要分配不同的端口。使用同一运行配置和输出目录恢复原实验。单轮验证后的全新正式实验使用单独的 `work_dir`；改动数据划分、评分指标、基线或运行时时，也用新目录记录配置和基线提交。

`--phase0-check` 使用训练集，对原始执行与重放的任务通过状态和评分项计数做一致性检查。`--smoke` 使用快速路径，关闭封存评测和 GSME，适合验证链路。`--max-rounds 1` 使用完整训练集，按最后一轮的 `periodic_k` 处理 L2b 和封存评测。对照实验保持相同的重试、并发和 K 设置，并报告有效样本数。

## 5. 验收与解读

| 查找位置 | 看什么 |
|---|---|
| `work_dir/clean_anchors/` | H₀ 和保留版本的训练轨迹。先核对训练覆盖、有效结果和基础设施故障。 |
| `work_dir/editor_target_checks/` | 每个候选的试跑次数、失败诊断与机制触发。用来解释编辑迭代。 |
| `work_dir/round_XX/gatekeeper/`（重试时为 `round_XX/attempt_XX/gatekeeper/`） | 正式 L1 目标题与锚点评测、L2b 父子配对结果。看局部修复能否在全训练集带来收益。 |
| `work_dir/state.json`、`telemetry.jsonl` | 当前保留的 Harness、晋级原因、训练与周期性封存成绩。 |

一个可用的接入至少能明确回答四个问题：

- 同一批题在重试或并行运行时，任务初始状态和评分口径是否一致？
- 一个已知正确的产物能通过吗？一个错误产物和一次基础设施失败能得到不同的状态吗？
- Raven-Code 能否只用训练目标的反馈完成一次补丁迭代，并让正式门控独立复验？
- 能否追溯到基线提交、训练与封存清单、模型、评分规则和实际有效试验数？

可参考 [SpreadsheetBench 的评分与执行测试](../tests/test_caho_spreadsheet.py) 和 [目标题试跑的权限、预算与诊断测试](../tests/test_caho_target_check.py) 编写领域验收测试。


## Raven 工坊与科学任务

在 **Raven Works** 中选择 DeepPrinciple 学科和任务，点击下载。工坊会核对文件的版本、字节数与 SHA-256，再将开发题和封存题分开。七项任务涵盖物理选择题、分子式推断、Lipinski 分类、材料选择题、晶系分类、氧化还原电势和分子描述符预测。可在[工坊文档](../docs/harness-workbench.md)查看各任务的题量与评分规则。

原生 CAHO 可用 `caho.round_sample_size` 和 `caho.round_sample_seed` 在每轮抽取训练题。父版、候选和同轮重试使用相同题目。抽样清单保存在 `cohorts/round_XX.json`。训练题少于 SpreadsheetBench 默认的 100 题时，请调低抽样数量或移除该设置以使用全部训练题。快速试跑会跳过按轮抽样。原生候选完成编辑后即可开始评测，所有候选完成后按原有顺序比较收益，收益相同时保留排在前面的候选。

网页上的 AppWorld 任务会调用上面的 CAHO 主循环。强模型负责归因和编辑，弱模型负责执行。用户的目标和给 Coach 的方向在每轮开始时固定，同一轮重试沿用这份输入。普通文件模式继续产出可下载的提示词 Harness。SpreadsheetBench 的编辑期试跑通过原生配置启动，首次使用需要准备工作簿归档和弱模型运行配置。标准配置从当前 Raven 提交构建 H₀；历史对照配置则固定了原实验仓库的提交和镜像。

在工坊选择 **物理选择题（CAHO）**，上传 DeepPrinciple 的 `science_physics/multiple_choice.csv`，选择编辑和执行模型，再填写任务目标和轮数。仓库中的[划分协议](configs/physics_mcq_split.json)固定原始 CSV 的 SHA-256、14 道开发题、21 道封存题、初始指令及输出格式。使用其他相同列格式的 CSV 时，一起上传自己的协议 JSON。行号从 1 开始计算，表头除外。运行器拒绝哈希不匹配、两侧重复的题号和题干。

[七项科学任务](physics_workbench.py)共用 CAHO 晋级门控。强模型根据开发错题、评分诊断和本轮目标提出纯文本指令；冻结后由弱模型进行 3/5/9 对目标试验、已通过题的回归检查及全开发集配对确认。每次尝试产生一个候选。快速试跑使用同一批开发题，每题一次全量确认，最多一次编辑尝试，并跳过封存评测。标准模式每轮最多尝试三次，累计净收益为零时保留父版。末轮和每第五轮的全量确认使用每题三次试验，同轮晋级后才测封存集。达到重试上限即停止。评测证据位于运行目录的 `graded/round_XX/attempt_XX/`，下载和派生新运行均使用该轮保留的指令。科学任务只编辑提示词，不执行代码编辑、对抗样本生成或分叉重放。

物理选择题实验另有一个[研究入口](eval_physics.py)。它接收已登记开发集中的一道父版错题、原实验的 `raw` 或 `manual` 父版，以及一份冻结的候选指令。题号必须位于开发集，原回答的指令哈希必须与父版相符。评分器要求正确选项集合完全匹配，并记录漏选、多选和格式错误。模型每次只收到题干、选项和输出约定。历史回答用于定位错题，正式配对使用全新模型会话。Raven 文件执行器的提供方接口没有采样种子参数，两边共享题目、模型、评分器和试验编号。

在 Raven 根目录运行，`--pilot` 指向已有物理实验目录，`--candidate` 指向 UTF-8 纯文本指令，`--out` 使用新目录。

```bash
uv run --frozen python -m caho.eval_physics \
  --pilot ../runs/physics-rsi-pilot-20261211 --task P009 --parent-arm manual \
  --candidate /path/to/candidate.txt --out /path/to/new-screen
```

入口读取 `protocol.json`、`development-questions.json`、`development-scoring-key.json` 和父版在 `answers/development/` 中的原始回答。输出包含两份指令的哈希、发现错题的原始记录、逐次轨迹及 `result.json`。最多执行 9 对、共 18 次新的弱模型推理。这个单题命令只输出目标证据。完整晋级实验使用上面的工坊入口。
