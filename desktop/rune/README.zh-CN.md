# Raven Rune macOS 打包与验证

在 Mac 上构建 `Raven Rune.app`。Rune 提供窗口，WKWebView 加载本机 Raven Gateway 提供的原版界面。会话、设置、技能与工具、工作区随已安装的 Raven CLI 版本更新。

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
git clone --branch feat/rune_macos_prototype --single-branch \
  https://github.com/EverMind-AI/Raven.git raven-rune-macos
cd raven-rune-macos/desktop/rune
git rev-parse --short HEAD
rustup show active-toolchain
cargo test --locked
```

把测试通过的版本打包并打开。首次构建会下载 Cargo 依赖并编译 Rune。

```sh
rune_app="$PWD/build/Raven Rune.app"
sh build.sh &&
  file "$rune_app/Contents/MacOS/raven-rune" &&
  codesign --verify --deep --strict --verbose=2 "$rune_app" &&
  open "$rune_app"
```

预期结果是生成 `desktop/rune/build/Raven Rune.app`，`file` 显示 Mach-O 可执行文件，Apple Silicon 原生构建显示 `arm64`，`codesign` 返回成功。构建脚本使用本机 ad hoc 签名，并执行包内的 WebKit 导航自测。启动后应看到原版 Raven 的会话侧栏和输入框。 [Apple 验签说明](https://developer.apple.com/library/archive/documentation/Security/Conceptual/CodeSigningGuide/Procedures/Procedures.html)

## 3. 实机验证

| 操作 | 预期结果 |
| --- | --- |
| 打开 **Settings** 和 **Skills & Tools** | 现有设置与工具页面正常打开，返回会话后保留原会话。 |
| 打开侧栏已有会话 | 用户消息和 Raven 回复按顺序载入。 |
| 点击 **New session**，发送一条要求列出三项内容的消息 | 回复逐段出现，Markdown 列表正常渲染。 |
| 在工作区打开文件预览、下载测试文件或从输入框选择本地文件 | 原版工作区和预览正常打开，下载与文件选择由 macOS 窗口处理。 |
| 发送一条需要持续输出的消息，生成时点击 **Stop** | 当前回合停止，界面显示 **Turn stopped**。 |
| 在会请求工具确认的测试会话里，发起一个无副作用的操作 | 出现 **Approval required**，能看到操作详情，也能选择 **Allow once** 或 **Deny**。 |
| 切换中文输入法，用回车确认候选词，再发送 | 确认候选词时只提交文字给输入框，结束组词后才发送消息。 |
| 退出应用后重新打开，再选中刚才的会话 | 已保存的会话和消息可以重新载入。 |

如果 Finder 启动时显示 Gateway 断开，从同一个能运行 `raven --version` 的终端直接启动包里的可执行文件，以沿用该终端的 `PATH`。

```sh
"$rune_app/Contents/MacOS/raven-rune"
```

需要单独验证此前的 Rune 原生会话原型时，可以生成示例界面的截图和元素树。示例使用内置数据。

```sh
cargo run --locked -- --scene demo --snap /tmp/raven-rune.png --tree /tmp/raven-rune.json
open /tmp/raven-rune.png
```

记录提交号、macOS 版本、机器架构、`codesign` 结果和界面停留的步骤，便于定位实机差异。
