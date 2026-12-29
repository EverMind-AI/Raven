# Raven Rune 桌面宿主打包与验证

Raven Rune 原生界面支持 macOS、Linux 和 Windows，并与浏览器构建共用同一份 Rune 视图。应用默认用 Rune 原生界面渲染完整功能；macOS 上仍可通过 `RAVEN_RUNE_WEB_HOST=1` 使用加载 React 页面的旧 WebKit 宿主。Gateway 与已安装的 Raven CLI 版本不变。

## 会话与导航

窗口宽度不足 640 个逻辑像素时，会话侧栏改为抽屉，底部可切换会话、智能体、技能、记忆和任务。输入框会为软键盘留出空间。桌面侧栏仍可拖动调宽。

新会话在首次发送时创建。发送前可以暂存目录、知识库、模型、推理设置与权限。切换会话时，Desk 布局和选中的 DAG 运行按会话保存。浅色、深色或跟随系统的选择会在重启后保留。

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

`cargo test --locked --lib` 运行单元测试；交互冒烟测试见第 3 节。`cargo test --locked` 会同时运行两者。

把测试通过的版本打包并打开。首次构建会下载 Cargo 依赖并编译 Rune。

```sh
rune_app="$PWD/build/Raven Rune.app"
sh build.sh &&
  file "$rune_app/Contents/MacOS/raven-rune" &&
  codesign --verify --deep --strict --verbose=2 "$rune_app" &&
  open "$rune_app"
```

预期结果是生成 `desktop/rune/build/Raven Rune.app`，`file` 显示 Mach-O 可执行文件，Apple Silicon 原生构建显示 `arm64`，`codesign` 返回成功。构建脚本使用本机 ad hoc 签名，并执行包内的 WebKit 导航自测。`build.sh` 末尾的 `--web-host-self-test` 只运行旧 WebKit 宿主的导航策略矩阵，不打开窗口，也不检查 Rune 界面；Rune 界面的无头校验见下文的快照与交互冒烟命令。启动后应看到 Rune 原生的会话侧栏、消息区和输入框。 [Apple 验签说明](https://developer.apple.com/library/archive/documentation/Security/Conceptual/CodeSigningGuide/Procedures/Procedures.html)

## 3. 实机验证

原生 Rune 界面已覆盖会话、输入框、Settings、Skills、Workspace、Browser、Desk、Tasks、DAG、Memory、Knowledge、Subagents 和 Import/Export 等主要页面；旧 WebKit 宿主只作为回退保留。

界面图标与 React 版共用同一套图形（Hugeicons，另加页面自绘的用量、归档、服务商和智能体四个标记），侧栏、页头、设置导航与各页关闭按钮都使用它们。设置页是左侧图标导航栏，分三组共 9 项：偏好设置（通用、用量）、能力（服务商、模型、定时任务、连接渠道）、维护（归档、导入/导出、关于）。React 版设置导航只有 7 项（通用、用量、模型服务商、模型配置、定时任务、归档、关于），Channels 与 Skills & Tools 是侧栏页面；Rune 版把连接渠道与导入/导出放进设置页，因此两者项目并不完全相同。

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

启动 WebView 宿主：

```sh
RAVEN_RUNE_WEB_HOST=1 "$rune_app/Contents/MacOS/raven-rune"
```

如果 Finder 启动时显示 Gateway 断开，从同一个能运行 `raven --version` 的终端直接启动包里的可执行文件，以沿用该终端的 `PATH`。

```sh
"$rune_app/Contents/MacOS/raven-rune"
```

可以用内置数据生成原生界面的截图和元素树，无需启动 Gateway 或显示服务器。`--scene` 可选择以下 30 个场景。

| 页面 | 场景 |
| --- | --- |
| 主界面和页面预览 | `demo`, `onboard`, `browser`, `dag`, `desk` |
| 会话与连接 | `session-restore`, `draft`, `agent-hub` |
| 浏览器直达 | `web-connections`, `preview-window` |
| 任务 | `tasks-sessions`, `tasks-no-questions` |
| 记忆 | `memory-cloud`, `memory-everme`, `memory-note`, `memory-error`, `memory-store`, `memory-everme-ready`, `memory-everme-empty`, `memory-everme-session`, `memory-everme-session-page`, `memory-profile`, `memory-switching` |
| 轨迹 | `trajectory`, `trajectory-paged`, `trajectory-fault`, `trajectory-long`, `trajectory-relations`, `trajectory-waterfall`, `trajectory-waterfall-long` |

在轨迹页切换列表和瀑布图时，选中条目会同步定位。展开智能体和回合，可以在同一时间轴上比较各次调用。点按详情标签栏旁的图钉后，在同一会话中切换条目时会优先打开该标签。条目没有对应标签时仍会保留锁定设置，直到关闭应用或重新加载浏览器页面。两个瀑布图场景分别演示并行任务和 300 个回合的滚动。

```sh
cargo run --locked -- --scene demo --snap /tmp/raven-rune.png --tree /tmp/raven-rune.json
open /tmp/raven-rune.png
```

`cargo test --locked --lib` 只运行共享状态机、协议和视图辅助函数的单元测试。147 个交互冒烟测试直接驱动窗口，每个用例都会启动独立的无头图形上下文，请串行运行。

```sh
cargo test --locked --test smoke -- --test-threads=1
```

主脚本 `scripts/smoke.json` 会在 51 个检查点核对元素树。脚本操作会话菜单和删除确认框、折叠侧栏、遍历设置页各分区，依次访问 Browser、Skills（含详情和四个分页）、Workspace、Tasks、Memory、Knowledge、DAG、Subagents、Agents、Trajectory 和 Desk，还会编辑定时任务并操作智能体与机器表单。`tests/smoke.rs` 中的页面级用例覆盖引导向导、连接渠道表单、文件预览和降级提示、任务看板和列表、记忆后端与分页、轨迹渲染与虚拟滚动、Desk 浮窗以及 Browser 和 DAG。

桌面 CI 在 Linux 上运行单元测试并构建 wasm 包，在 Linux 和 Windows 上渲染示例截图并运行冒烟测试。macOS 任务检查原生目标、构建应用包并用包内程序渲染示例截图。`sh build.sh` 最后的 `--web-host-self-test` 检查旧 WebKit 宿主的导航策略。macOS 菜单和快捷键的实际交互仍需在 Mac 上验证。

目前还没有性能、显存或大转录基准，CI 也不运行这类测量，测试集只检查行为。后续计划是为大转录滚动、长列表布局、窗口显存与首帧耗时补充基准并记录基线，再决定哪些进入 CI 门禁。

## 4. 浏览器构建（迁移验证）

共享的 Rune 视图也可以编译为 wasm32：

```sh
rustup target add wasm32-unknown-unknown
cargo install wasm-bindgen-cli --version 0.2.130 --locked
sh web.sh --dev --out target/web
RAVEN_UI_DIST=$PWD/target/web raven web --print-url
```

`web.sh` 会把参数转交给 Rune 的 `web-build.sh`（目标为 `raven-rune`），支持 `--example NAME`、`--features LIST`、`--no-default-features`、`--out DIR`、`--opt`、`--dev`、`--watch`、`--no-html`、`--names`，默认输出到 `target/web`；`--dev` 使用较快的 `web-dev` 配置，`--opt` 调用 `wasm-opt` 压缩 wasm。构建完成后，它只改写带有 `generated by rune web-build.sh` 标记的 `index.html`：标题改为 `Raven`，加入 `theme-color`、由 `ui-web/src/assets/raven-mark.svg` 内联的 favicon、深色背景与加载样式，并把 `Loading…` 改为 `Loading Raven...`。

`web_bundle.py` 会将 `web/manifest.webmanifest.in` 复制为 `manifest.webmanifest`，并打包图标和服务工作线程。页面和资源优先从网络加载，缓存版本随构建内容变化。`/?view=connections` 可直达 Agent Hub，其他快捷入口包括 `new`、`memory`、`tasks` 和 `skills`。`/?preview=1&path=README.md` 会打开独立文件预览，可通过 `session` 指定文件所属会话。

打开输出的登录链接，认证页会跳到 Rune 界面，左下角显示 **Local gateway connected**。

要把这个页面打进 wheel，先在 `desktop/rune` 构建发布版 bundle，再在仓库根目录打包：

```sh
sh web.sh --out target/web
uv build --wheel
```

wheel 构建钩子会把 `desktop/rune/target/web` 打包为 `raven/ui/dist`，因此安装后的 `raven web` 无需 `RAVEN_UI_DIST` 就会直接提供 Rune 页面。仓库根目录的 `make build-page`（也是 `make build` 的一环）和 Docker 的 web 阶段优先构建 Rune，工具链缺失或构建失败时回退到 React。`RAVEN_UI=rune` 要求 Rune 构建成功，`RAVEN_UI=react` 指定 React。选中 React 后，旧的 Rune 产物会移到 `desktop/rune/target/previous-web.*/` 下，避免它遮住新页面。`make build-rune` 可直接构建 Rune。

服务端依次查找 `RAVEN_UI_DIST`、打包页面、完整的 `desktop/rune/target/web` 和 `ui-web/dist`。显式指定的路径无效时会停止查找。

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
