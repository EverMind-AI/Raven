# Raven Rune 桌面宿主打包与验证

Raven Rune 原生界面支持 macOS、Linux 和 Windows，并与浏览器构建共用同一份 Rune 视图。Rune 是浏览器和桌面的唯一图形前端。旧 React 页面和 macOS WebKit 宿主已移除。终端客户端仍使用 React/Ink。

## 会话与导航

桌面侧栏默认宽 264 个逻辑像素，可拖动调整。五个主入口分别是新会话、连接、技能与工具、记忆和任务看板。展开“更多”可打开知识库或导入会话，点击放大镜可搜索会话。侧栏底部的设置按钮会打开最大 1240 × 820 的模态窗口，包含三组共七个分区。在“通用”中可调整语言、主题、头像风格和减少动效选项。

消息和输入区共用最大宽度为 1112 个逻辑像素的内容列。悬浮顶栏可切换到轨迹页，也可打开右侧工作区查看变更、文件、浏览器与子智能体。工作区初始宽 420 个逻辑像素，受会话区 430 像素下限约束，可拖动分隔线调整至 320 至 1200 像素。聚焦分隔线后，按左右方向键可移动 10 像素，按住 Shift 时每次移动 40 像素。拖动和键盘调整后的宽度都保存在 `raven.gui.wsw`。窗口宽度不超过 1040 个逻辑像素时，工作区占用整个内容列。打开 Desk 窗格时会复用已保存的宽度，并随列数变化调整。切换会话时，Desk 会恢复该会话的窗格布局。

任务看板汇总各会话的任务组。可在页头筛选会话、显示已完成的任务组，或切换看板和列表。要查看当前会话的任务，打开 Desk 的“任务”页签，展开任务组后点击步骤旁的任务，也可以从会话里的交付卡直接打开。只有一个步骤的任务会直接显示详情。点击图中节点可查看“上下文”和“任务单”。展开窗格后，任务图和节点详情并排显示。在运行中的节点上点击停止会中断整张图的执行。Desk 的差异页签先列出会话自身的改动，接着列出“任务改动”。点击文件可查看对应节点的修改。

子智能体页直接显示实例。在 Desk 中打开实例可切换模式和模型。选中窗格后，Desk 面板自动收起。点击顶栏按钮可以再次展开面板，保留已开的窗格。有两个窗格时，横向拖动窗格标题可左右并排，纵向拖动可上下排列。拖动分隔线可调整窗格大小。每个会话分别记住排列方向和分栏比例。松手时，若面板与停靠位置的横纵距离都不超过 34 个逻辑像素，面板会自动吸回原位。

浏览器标签页先显示字母，等 Gateway 通过 `browser.favicon` 返回站点图标后再替换。图标不可用时继续显示字母。

窗口宽度不足 640 个逻辑像素时，侧栏改为抽屉，底栏可切换会话、连接、技能与工具、记忆和任务看板。滚动时底栏折叠，点击或反向滚动可展开。唤起软键盘时输入区随之上移。

新会话在首次发送时创建。欢迎页可选择团队成员查看职责，点击快捷任务会把提示词追加到草稿。在输入区点击 `+` 可添加附件或选择模板，点击 `@` 可选择目录和知识库。执行期间，状态行固定在输入区上方。草稿正文按会话保存在本地，同一次运行中切换会话时，暂存的附件也会随草稿恢复。派发消息按 Markdown 渲染。

在“连接”中切换智能体、渠道和机器，打开卡片配置或测试连接。在“技能与工具”中，“全部”用于管理已安装的技能，Skillhub 可搜索目录、查看文件，并将技能安装到全局或指定项目。工具、MCP 和插件各有独立标签页。

从“更多”打开知识库，可置顶或收藏知识库，在网格和列表间切换，预览文档并编辑分块。选择“导入”会直接打开会话包选择器。侧栏显示同步进度，并在可用时提供继续或重试操作。导出时可选择已结束的回合，生成会话包或问题报告。

## 界面文案

界面文案统一放在仓库根目录的 `i18n/messages.json`。`ui` 段属于 React 客户端，与终端客户端共用，Rune 不改写其中的措辞。Rune 独有的短语放在 `rune` 段。`i18n.rs` 先按英文原文查 `rune`，找不到时再按同一英文反查 `ui` 条目并取对应中文，因此 React 新增的文案会自动在 Rune 中显示中文。按 `gui.*` 键名取用的占位符和工具/状态文案仍用 `shared()` / `shared_fill()`。

文案表含 3,728 个共享 UI 键和 1,980 条 Rune 文案。组合标签使用完整模板，语序和标点由各语言的译文决定。更新文案后，在仓库根目录运行 `node ui-tui/scripts/gen-i18n.mjs` 同步终端客户端的生成文件。运行 `python3 desktop/rune/scripts/check_i18n_parity.py`，会对照 `origin/main` 检查文案表与 Rune 源码。出现改写 `ui` 键、同英文异译、文案缺失或未本地化的字面量时报错退出。`cargo test --locked --lib` 也会校验 `rune` 译文与共享 `ui` 表一致。

## 扁平风格头像

静态头像以及开启“减少动效”时使用 SVG。扁平风格的动态头像使用 5 个预先生成的 WebP 文件，采样率为每秒 20 帧。修改 SVG 关键帧后，安装系统 Cairo 库，在 `desktop/rune` 下运行以下命令重新生成。

```sh
uv run --no-project scripts/gen_flat_avatars.py
```

脚本通过内联依赖固定 CairoSVG 和 Pillow 的版本。只有生成头像时需要这两个包，桌面和浏览器的构建、测试及运行都使用仓库中的现成资源。

## 工作区 HTML 预览

在工作区打开 `.html` 或 `.htm` 文件即可在页内阅读。源码和渲染视图共用一次文件读取结果。HTML 连续滚动，PDF 和 Office 仍按页浏览。

- 浏览器版保留常见文本、表格和内联 CSS。在不激活内容的模板中解析页面，按允许列表重建静态标记，再由 Rune `NativeView` 挂载 `srcdoc` 帧。帧使用空权限的 `sandbox`、不透明来源和 `no-referrer`。内容安全策略阻止加载网络资源，预览同时移除跳转目标和嵌套文档。
- 原生版通过 Rune 导入只读富文本，支持标题、列表和强调等基本格式。当前未嵌入浏览器引擎，无法还原 CSS 布局和交互组件。

两端都通过 `fs.read` 读取文件。页内预览禁用脚本、链接跳转和图片加载。超过 2 MiB、文件不完整或没有静态内容时会显示提示。**在浏览器打开**会离开页内预览，页面可能运行脚本或发起网络请求，请仅对可信文件使用。

已安装 Playwright 和 Chromium 时，可在本目录运行 `uv run --extra browser python scripts/check_html_preview.py` 单独验证浏览器帧。命令末尾加 `chromium firefox` 可检查两个引擎。

## Linux 与 Windows

两个平台的原生窗口都通过 Rust 内的启动器调用 `raven web --print-url`（Windows 上查找 `raven.exe`），不依赖 `/bin/sh`：先查 `PATH`，再查 `~/.local/bin` 和系统常规目录（Windows 还会查 `%USERPROFILE%\.local\bin`）；从根目录、主目录或实例目录启动时会自动切到实例的 `tmp` 临时目录。

### Linux

- 安装 rustup 与已配置模型的 Raven CLI。进入目录后 rustup 会按 `desktop/rune/rust-toolchain.toml` 选择 Rust 版本。
- 安装 Rune 打开窗口时加载的运行库。Debian/Ubuntu：

  ```sh
  sudo apt-get install libxkbcommon0 libwayland-client0 libxkbcommon-x11-0 mesa-vulkan-drivers
  ```

- 在 `desktop/rune` 目录运行 `cargo run --locked`，或执行 `sh build-linux.sh` 构建发布版并暂存到 `build/raven-rune-linux-<arch>/`（含可执行文件、图标和 `.desktop` 入口）。Wayland 下已内置客户端装饰，适配 GNOME 等不绘制服务端边框的合成器。

### Windows

- 安装 Visual Studio C++ 构建工具和 rustup 的 MSVC 工具链，并用 Windows 安装脚本安装 Raven，使 `raven.exe` 位于 `PATH` 或 `%USERPROFILE%\.local\bin\raven.exe`。
- 在 `desktop/rune` 目录运行 `cargo run --locked`，或执行：

  ```powershell
  .\build-windows.ps1
  ```

  产物位于 `build\raven-rune-windows-x64\raven-rune.exe`（ARM64 主机自动使用 ARM64 目录）。发布版使用 Windows GUI 子系统，不会弹出控制台窗口；找不到或无法启动 `raven.exe` 时错误会显示在窗口内。

## macOS 打包与验证

## 1. 准备环境

- 安装 Xcode Command Line Tools。若 `xcode-select -p` 报错，运行 `xcode-select --install`，完成安装后再继续。 [Apple 安装说明](https://developer.apple.com/documentation/xcode/installing-the-command-line-tools/)
- 通过 rustup 安装 Rust。进入源码目录后，rustup 会按 `rust-toolchain.toml` 选择 Rust 版本。 [Cargo 安装说明](https://doc.rust-lang.org/cargo/getting-started/installation.html)
- 本机安装已能打开 Raven Web UI、且支持 `raven web --print-url` 的 Raven CLI，并配置一个可用模型。 [Raven 快速开始](../../docs-site/docs/quick-start.zh.md)

打开终端，确认环境。

```sh
sw_vers -productVersion
uname -m
xcode-select -p
rustup --version
raven --version
raven web --help | grep -- --print-url
```

Apple Silicon 原生终端中，`uname -m` 应返回 `arm64`。

## 2. 拉取、打包与验签

在你希望存放源码的目录执行。

```sh
git clone https://github.com/EverMind-AI/Raven.git raven-rune-macos
cd raven-rune-macos/desktop/rune
git rev-parse --short HEAD
rustup show active-toolchain
cargo test --locked --lib
```

`cargo test --locked --lib` 运行单元测试。用 `cargo test --locked -- --test-threads=1` 可同时串行运行单元测试、208 个交互冒烟测试和 6 个虚拟化回归测试。

把测试通过的版本打包并打开。首次构建会下载 Cargo 依赖并编译 Rune。

```sh
rune_app="$PWD/build/Raven Rune.app"
sh build.sh &&
  file "$rune_app/Contents/MacOS/raven-rune" &&
  codesign --verify --deep --strict --verbose=2 "$rune_app" &&
  open "$rune_app"
```

预期结果是生成 `desktop/rune/build/Raven Rune.app`，`file` 显示 Mach-O 可执行文件，Apple Silicon 原生构建显示 `arm64`，`codesign` 返回成功。构建脚本对原生应用包执行本机 ad hoc 签名和验证。启动后应看到 Rune 原生的会话侧栏、消息区和输入框。 [Apple 验签说明](https://developer.apple.com/library/archive/documentation/Security/Conceptual/CodeSigningGuide/Procedures/Procedures.html)

## 3. 实机验证

原生 Rune 界面已覆盖会话、输入框、Settings、Skills、Workspace、Browser、Desk、Tasks、Memory、Knowledge、Subagents 和 Import/Export 等主要页面。

设置分为通用和用量、服务商和模型及定时任务、归档和关于三组。需要管理渠道时，在侧栏“连接”中选择渠道页签。需要导入会话时，展开“更多”。

| 操作 | 宿主 | 预期结果 |
| --- | --- | --- |
| 打开侧栏已有会话 | 原生 | 用户消息和 Raven 回复按顺序载入。 |
| 点击 **New session**，发送一条要求列出三项内容的消息 | 原生 | 回复逐段出现，Markdown 列表正常渲染。 |
| 发送一条需要持续输出的消息，生成时点击 **Stop** | 原生 | 当前回合停止，界面显示 **Turn stopped**。 |
| 在会请求工具确认的测试会话里，发起一个无副作用的操作 | 原生 | 出现 **Approval required**，能看到操作详情，也能选择 **Allow once** 或 **Deny**。 |
| 切换中文输入法，用回车确认候选词，再发送 | 原生 | 确认候选词时只提交文字给输入框，结束组词后才发送消息。 |
| 退出应用后重新打开，再选中刚才的会话 | 原生 | 已保存的会话和消息可以重新载入。 |
| 打开 **Settings**、**Skills** 和 **Workspace** | 原生 | 设置页、技能列表和工作区预览正常打开，返回会话后保留原会话。 |
| 打开 **Desk**、打开交付物并拖动或缩放面板 | 原生 | 面板和浮窗可拖动、缩放，交付物刷新正常。 |
| 拖放本地文件或粘贴剪贴板图片到输入框 | 原生 | 附件上传并显示在暂存区，截图不会重复上传。 |

如果 Finder 启动时显示 Gateway 断开，从同一个能运行 `raven --version` 的终端直接启动包里的可执行文件，以沿用该终端的 `PATH`。

```sh
"$rune_app/Contents/MacOS/raven-rune"
```

可以用内置数据生成原生界面的截图和元素树，无需启动 Gateway 或显示服务器。`--scene` 可选择以下 56 个场景。

| 页面 | 场景 |
| --- | --- |
| 主界面和页面预览 | `demo`, `browser`, `dag`, `desk` |
| 引导与导入导出 | `onboard`, `onboard-azure`, `onboard-full`, `export`, `export-report`, `export-working`, `import-running`, `import-paused`, `import-finished`, `import-duplicate` |
| 知识库 | `knowledge`, `knowledge-document` |
| 技能与工具 | `skills`, `skills-hub`, `skills-hub-project`, `skills-tools`, `skills-mcp`, `skills-plugins` |
| 会话与连接 | `session-restore`, `session-restore-dag`, `draft`, `live-row`, `clarify-batch`, `agent-hub`, `agent-stale` |
| 浏览器直达 | `web-connections`, `preview-window` |
| 任务 | `tasks-sessions`, `tasks-no-questions` |
| 记忆 | `memory-cloud`, `memory-everme`, `memory-note`, `memory-error`, `memory-store`, `memory-everme-ready`, `memory-everme-empty`, `memory-everme-session`, `memory-everme-session-page`, `memory-profile`, `memory-switching` |
| 轨迹 | `trajectory`, `trajectory-paged`, `trajectory-fault`, `trajectory-long`, `trajectory-relations`, `trajectory-waterfall`, `trajectory-waterfall-long` |
| 基准 | `bench-transcript-600`, `bench-transcript-2400`, `bench-trajectory-1200`, `bench-block-400`, `bench-waterfall-1200` |

默认的 `onboard` 场景显示模型和搜索两步。`onboard-full` 还包括智能体与同步两步。`onboard-azure` 显示部署名和 API 版本字段。`export-report` 打开问题表单，`export-working` 显示放弃导出的确认框，`agent-stale` 用于演练智能体迁移。

在轨迹页展开智能体和回合，可在瀑布图上比较各次调用。可以缩放或平移时间轴，拖选时间范围来筛选行，或回放会话。选中条目后会打开浮动详情卡片，概览展示摘要，文件和消息按需加载。每个条目的各个标签页会分别记住滚动位置。关闭详情卡片后，焦点回到瀑布图。双击行可重置缩放。点按详情标签栏旁的图钉后，在同一会话中切换条目时会优先打开该标签。条目没有对应标签时仍会保留锁定设置，直到关闭应用或重新加载浏览器页面。两个瀑布图场景分别演示并行任务和 300 个回合的滚动。

```sh
cargo run --locked -- --scene demo --snap /tmp/raven-rune.png --tree /tmp/raven-rune.json
open /tmp/raven-rune.png
```

在 Linux 上，`cargo test --locked --lib` 运行共享状态机、协议和视图辅助函数的 1,081 个单元测试。208 个交互冒烟测试直接驱动窗口，每个用例都会启动独立的无头图形上下文，请串行运行。用例覆盖悬停或键盘聚焦时显示附件删除按钮、在轨迹详情内按 Escape 关闭详情、用 Enter 和空格键激活控件，以及拖动工作区分隔线。

```sh
cargo test --locked --test smoke -- --test-threads=1
```

主脚本 `scripts/smoke.json` 包含 78 个事件，在 52 个检查点核对元素树中的控件和布局警告。脚本操作会话菜单和删除确认框、折叠侧栏、遍历设置页各分区，依次访问 Browser、Skills（含详情弹窗和四个标签页）、Workspace、任务看板、Memory、Knowledge、Desk 内的任务图、Subagents、Agents、Trajectory 和 Desk，还会编辑定时任务，在智能体的模型选择器中切换提供商并选择模型，然后打开机器注册表单。`desktop/rune/tests/smoke.rs` 中的页面级用例覆盖引导向导、连接渠道表单、多题澄清、文件预览和降级提示、任务看板和列表、记忆后端与分页、窄屏布局、记忆图形动画与减少动态效果、轨迹渲染与虚拟滚动、Desk 面板的显示与收起、实例模式和模型菜单，以及浏览器、任务图、节点记录和文件变更。

桌面 CI 在 Linux 上运行单元测试、构建 wasm 包、用真实 Gateway 验证页面，并运行虚拟化回归测试和性能基准。Linux 和 Windows 都会渲染示例截图并运行冒烟测试。macOS 任务检查原生目标、构建应用包并用包内程序渲染示例截图。CI 还会核对包内程序的最低系统版本。macOS 菜单和快捷键的实际交互仍需在 Mac 上验证。

## 性能基准

`src/lib.rs` 中的基准场景驱动真实的无头视图，测量启动、大转录与大轨迹的布局、滚动、元素树规模以及进程峰值内存（`wait4` 采集 RSS）。在本目录构建二进制并运行报告脚本：

```sh
cargo build --locked --bin raven-rune
python3 scripts/bench_rune.py --binary target/debug/raven-rune
# 运行三次取中位数，并输出 JSON 与 Markdown 报告：
python3 scripts/bench_rune.py --binary target/debug/raven-rune --repeat 3 \
  --json-out /tmp/rune-bench.json --markdown-out /tmp/rune-bench.md
# 确定性的虚拟化回归测试（CI 也会运行）：
cargo test --locked --test bench -- --test-threads=1
```

结构性边界（例如长列表把每一行都挂载出来）被破坏时脚本以非零状态退出，并打印 Markdown 表格。耗时与内存只用于比较，不设门禁，因为 CI 运行机速度会波动。

### 覆盖内容

| 用例 | 场景 | 测量项 |
| --- | --- | --- |
| `startup-demo` | `demo` | 冷启动、首帧渲染（`--snap --first-pixels`）、峰值 RSS、元素树 |
| `transcript-600-initial`, `transcript-2400-initial` | `bench-transcript-600`, `bench-transcript-2400` | 600 条 / 300 回合与 2400 条 / 1200 回合的虚拟化转录：首次布局 CPU、挂载数、元素树规模、RSS |
| `transcript-2400-rendered` | `bench-transcript-2400` | 2400 条转录的冷启动首帧渲染（首像素标记、RSS） |
| `transcript-2400-scroll` | `bench-transcript-2400` | 2400 条转录的六个滚动检查点（滚轮事件）：每个检查点的挂载行数、逐帧 CPU p50/p95/max、RSS |
| `trajectory-1200-initial`, `trajectory-1200-scroll` | `bench-trajectory-1200` | 1200 条目、240 区块、241 标签页：瀑布图滚动、概览分区和虚拟化标签页 |
| `block-400` | `bench-block-400` | 400 条消息的大纲，虚拟化行默认折叠 |
| `waterfall-1200` | `bench-waterfall-1200` | 1200 回合瀑布图虚拟行 |

`desktop/rune/tests/bench.rs` 与脚本都会检查结构边界：转录在 600、2400 条及每个滚动检查点的挂载行数都不超过 40，且滚动会改变挂载窗口。轨迹检查覆盖概览分区，挂载行数不超过 40，标签页不超过 24。400 条消息的大纲默认折叠，挂载行数不超过 40。1200 回合的瀑布图也最多挂载 40 行。两项检查都会对比转录从 600 条增加到 2400 条时的挂载行数。

### 未覆盖

- **GPU 显存（VRAM）**：未测量。Rune 无头工具不提供显存计数器，wgpu 没有可移植的进程级显存查询，CI 运行机也没有独立 GPU（Rune 从 wgpu 回退时报告为 `cpu-painter`）。`startup-demo` 与 `transcript-2400-rendered` 会记录实际渲染器（`wgpu-headless` 或 `cpu-painter`）。真实 GPU 显存需在目标硬件上用厂商工具测量。
- 真实显示提交节奏、垂直同步、合成器开销与交互输入延迟：所有运行使用 Rune 的虚拟无头时钟和离屏帧；帧 CPU 时间只覆盖布局、提交以及（对渲染用例）首帧光栅化，不包括稳定的 60 fps GPU 显示循环。
- macOS 与 Windows 原生窗口路径、WebAssembly 包以及 Gateway / LLM / 网络延迟。
- 长时间运行的内存增长：RSS 只记录单次运行的进程峰值内存。

### 基线

2026-12-31 在 Linux x86_64（Ubuntu 24.04.4，Intel Xeon Platinum 8457C，32 个逻辑 CPU，rustc 1.99.1，Python 3.13.13）上用 debug 构建（`cargo build --offline --bin raven-rune`）测得。使用全新的 `RUNE_PREFS_DIR` 运行 `python3 scripts/bench_rune.py --binary target/debug/raven-rune --repeat 3`（三次运行取中位数）。墙钟时间、CPU 时间与峰值 RSS 受机器负载影响。渲染用例使用 `wgpu-headless`，窗口 1060x730。layout-only 用例跳过 GPU 初始化。CI 工作流会在 ubuntu-latest 上运行回归测试和脚本，并把 Markdown 报告写入任务摘要。

| 用例 | 场景 | 渲染器 | 墙钟 ms | CPU ms | 峰值 RSS MiB | 首帧 ms | 帧 CPU p50/p95/max ms | 元素数 | 挂载 | 元素树 KiB |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `startup-demo` | `demo` | wgpu-headless | 7021.0 | 7562.6 | 329.2 | 1144.2 | 1144.2 / 1144.2 / 1144.2 | 296 | 2 行 | 301.2 |
| `transcript-600-initial` | `bench-transcript-600` | layout-only | 1622.6 | 1614.0 | 127.7 | 1167.2 | 37.7 / 1167.2 / 1167.2 | 875 | 6 行 | 853.8 |
| `transcript-2400-initial` | `bench-transcript-2400` | layout-only | 2763.5 | 2762.2 | 153.7 | 1713.5 | 95.7 / 1713.5 / 1713.5 | 2675 | 6 行 | 2551.9 |
| `transcript-2400-rendered` | `bench-transcript-2400` | wgpu-headless | 7724.3 | 8254.3 | 350.7 | 1865.6 | 1865.6 / 1865.6 / 1865.6 | 2675 | 6 行 | 2551.5 |
| `transcript-2400-scroll` | `bench-transcript-2400` | layout-only | 20848.0 | 20840.4 | 157.7 | 1704.8 | 105.6 / 346.3 / 1704.9 | 2675 | 6-7 行 / 6 个检查点 | 2551.9 |
| `trajectory-1200-initial` | `bench-trajectory-1200` | layout-only | 1188.7 | 1178.8 | 116.5 | 761.3 | 0.9 / 761.3 / 761.3 | 2108 | 24 条目 / 240 区块 / 11 标签页 | 2613.9 |
| `trajectory-1200-scroll` | `bench-trajectory-1200` | layout-only | 4218.8 | 4214.0 | 122.6 | 763.5 | 1.0 / 100.8 / 763.5 | 2108 | 24-36 条目 / 240 区块 / 12 标签页 | 2613.9 |
| `block-400` | `bench-block-400` | layout-only | 565.1 | 560.2 | 97.1 | 414.1 | 0.4 / 414.1 / 414.1 | 236 | 10 条消息 | 282.6 |
| `waterfall-1200` | `bench-waterfall-1200` | layout-only | 978.3 | 976.6 | 111.9 | 627.5 | 0.5 / 627.5 / 627.5 | 1876 | 25 行 | 1361.9 |

### 基线观察

- 转录列表启用虚拟化后，600 条与 2400 条都只挂载 6 行，六个滚动检查点为 6-7 行（静止时条目 id 2395-2400，五次滚轮后为 2250-2256）。layout-only 运行的峰值 RSS 从 127.7 MiB（600 条）升到 153.7 MiB（2400 条）。渲染首帧从 329.2 MiB（`demo`）升到 350.7 MiB（2400 条）。
- 回合导航条（`src/view.rs` 的 `turn_nav`）为每个回合挂载一个标记和一条竖条（300 回合 600 个元素，1200 回合 2400 个元素）。元素总数从 875 增至 2675，元素树 JSON 从 854 KiB 增至 2552 KiB，稳态布局帧 CPU p50 从 37.7 ms 增至 95.7 ms。React 参考实现（`features/transcript/TurnNav.tsx`）通过 `turns.map` 为每个回合挂载一个按钮和一条竖条。两端都完整挂载导航条，开销随回合数线性增长。
- 轨迹概览在同一滚动面板内挂载全部 240 个区块分区，初始挂载 24 条目（滚动时 24-36 条目）和 11-12 个虚拟化标签页。元素总数 2108，元素树 2614 KiB，稳态布局帧 CPU p50 为 0.9-1.0 ms。400 条消息的大纲默认折叠并挂载 10 条消息（236 个元素，p50 0.4 ms）。1201 行瀑布图挂载 25 行（1876 个元素，p50 0.5 ms）。

## 4. 浏览器构建（迁移验证）

浏览器构建需要 Bash 和 Python 3.11 或更高版本（`PATH` 中可用 `python3`）。在 `desktop/rune` 目录里执行以下命令。

```sh
rustup target add wasm32-unknown-unknown
cargo install wasm-bindgen-cli --version 0.2.130 --locked
cargo fetch --locked
sh web.sh --dev --out target/web
RAVEN_UI_DIST=$PWD/target/web raven web --print-url
```

`web.sh` 会把参数转交给 Rune 的 `web-build.sh`（目标为 `raven-rune`），支持 `--example NAME`、`--features LIST`、`--no-default-features`、`--out DIR`、`--opt`、`--dev`、`--watch`、`--no-html`、`--names`，默认输出到 `target/web`；`--dev` 使用较快的 `web-dev` 配置，`--opt` 调用 `wasm-opt` 压缩 wasm。构建完成后，它只改写带有 `generated by rune web-build.sh` 标记的 `index.html`：标题改为 `Raven`，加入浅色和深色两套 `theme-color`、由 `desktop/rune/assets/raven-mark.svg` 内联的 favicon、深色背景与加载样式，并把 `Loading…` 改为 `Loading Raven...`。

`web_bundle.py` 会将 `web/manifest.webmanifest.in` 复制为 `manifest.webmanifest`，并打包图标和服务工作线程。页面和资源优先从网络加载，缓存版本随构建内容变化。`/?view=connections` 可直达“连接”。安装后的四个快捷入口为 `new`、`memory`、`tasks` 和 `skills`。`/?preview=1&path=README.md` 会打开独立文件预览，可通过 `session` 指定文件所属会话。

打开输出的登录链接，认证页会跳到 Rune 界面，左下角显示 **Local gateway connected**。

要把这个页面打进 wheel，先在 `desktop/rune` 构建发布版 bundle，再在仓库根目录打包：

```sh
sh web.sh --out target/web
uv build --wheel
```

wheel 构建钩子会把 `desktop/rune/target/web` 打包为 `raven/ui/dist`，因此安装后的 `raven web` 无需 `RAVEN_UI_DIST` 就会直接提供 Rune 页面。仓库根目录的 `make build-page`（也是 `make build` 的一环）和 Docker 的 web 阶段都只构建 Rune。工具链缺失或构建失败时，命令会报错退出。`make build-rune` 是 `make build-page` 的别名。原 Vite 开发命令已移除。开发时可运行 `make build-page RUNE_WEB_FLAGS=--dev`，再运行 `uv run raven web`。

若显式指定了 `RAVEN_UI_DIST`，目录中必须有 `index.html`。否则服务端依次查找打包页面和 `desktop/rune/target/web`，两者都必须包含 `index.html`、`app.js` 和 `app_bg.wasm`。显式指定的路径无效时会停止查找。

## 真实网关端到端检查

`tests/integration/test_rune_gateway_e2e.py` 使用隔离的 `RAVEN_HOME`、临时配置和已构建的 Rune bundle，驱动真实桌面启动链路 `raven web --print-url`。测试会兑换一次性登录链接得到按端口命名的会话 cookie，通过 HTTP 检查 `/`、`/app.js`、`/app_bg.wasm`、`manifest.webmanifest` 和 `/sw.js`，再建立真实的 `/rpc` WebSocket 完成 `system.hello`、`session.create`、`session.list`、`config.set` 与 `config.get`，并核对配置写入磁盘。整个过程不需要模型凭据或外网。安装了 Playwright 与 Chromium 时，另一个用例会在真实浏览器中加载同一个 wasm 页面，经 `/auth` 登录并等待页面的 `system.hello` 与网关响应。

先构建 bundle，然后在仓库根目录运行：

```sh
(cd desktop/rune && sh web.sh --dev --out target/web)
uv run --frozen --python 3.12 --extra browser --extra dev --dev pytest \
  tests/integration/test_rune_gateway_e2e.py -m integration -q -n 0 --tb=short
```

`RAVEN_UI_DIST` 可指向其他完整的 Rune bundle。bundle 缺失时本地跳过、CI 失败；桌面 workflow 的 `Rune web bundle` 任务会在 Linux 上构建 wasm、安装 browser extra 并运行该文件，浏览器用例使用 runner 自带的 Chrome。

记录提交号、macOS 版本、机器架构、`codesign` 结果和界面停留的步骤，便于定位实机差异。
