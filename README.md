<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="xunhub/web/favicon.svg#readme-wordmark">
    <img src="xunhub/web/favicon-light.svg#readme-wordmark" width="48" height="48" align="texttop" alt="">
  </picture>
  <strong><em>XunHub</em></strong>
</h1>

**面向 Windows 的本地消息收件箱与每日摘要**

作业发在班群，报名链接散在社团群，时间改了还要回翻昨天的通知。XunHub 把这些消息集中到一处，方便查找需要处理的事项、核对最新要求，以及跟进截止时间。

**[Windows 安装](#下载安装)** · [用示例体验](#先用虚构消息体验) · [从源码运行](#从源码运行桌面版) · [开发文档](docs/DEVELOPMENT.md) · [English](README.en.md)

- 你关注的 **QQ、微信会话自动进入同一个收件箱**，钉钉等渠道的通知也可以手动导入。
- **待办和可留意的消息分开显示**，能关联的跨天更正会附上原通知。可以核对新截止时间，并在「近期未截止」里标记完成。
- **消息和推理都留在本机**，后台用规则筛选消息，再按需启动 Qwen3.5-2B 在 CPU 上生成摘要。模型空闲后释放内存。

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/digest-demo-dark.png">
    <img src="docs/images/digest-demo-light.png" width="680" alt="XunHub 每日摘要。左侧汇总改期、待办和近期截止事项，右侧显示改期前后的原通知。">
  </picture>
  <p><em>虚构示例。作业从 16:00 延至 21:00，右侧保留改期依据。</em> <a href="docs/images/digest-demo-dark.png">深色原图</a> · <a href="docs/images/digest-demo-light.png">浅色原图</a></p>
</div>

## 设计特色

### 多渠道，完全本地

自动接收已关注的 QQ、微信会话，也可以手动导入钉钉等渠道的通知。在同一个收件箱里搜索、管理已读状态，点开查看原文和提醒记录。「消息来源」可以查看各会话的接收情况。消息和摘要都留在本机，XunHub 无需云服务账号或 API 密钥。 [查看收件箱示例](docs/images/inbox-demo.png)

### 低占用后台

日常筛选、截止时间识别和基础提醒由规则完成，关闭模型也能照常使用。需要生成摘要时，XunHub 按会话和时间窗口分成小批处理，并复用输入没有变化的摘要，减少重复推理。

### 2B 小模型，纯 CPU 推理

项目日用和验证采用 Qwen3.5-2B 的 `Q4_K_M` 四位量化 GGUF，通过 llama.cpp 在本机 CPU 上运行。有足够可用内存的普通 Windows 笔记本和台式机即可运行，无需独立显卡。整理速度取决于 CPU 和消息量。 [Qwen3.5-2B 模型说明](https://huggingface.co/Qwen/Qwen3.5-2B) · [llama.cpp](https://github.com/ggml-org/llama.cpp)

### 模型按需调度，空闲释放

摘要可以定时生成，也可以手动触发。开启模型辅助的紧急判断后，临期候选在批次之间优先处理。如果两类任务都在排队，最多连续判断两项，就继续整理一批摘要。

模型进程以较低优先级按需启动，可用内存不足时暂缓启动。连续任务共用同一进程，空闲后退出并释放内存。线程数和空闲保留时间可以调整。

概览会把摘要分成「变动与待办」和「可留意」。例如课程群隔天发来实验报告的延期通知，确认能关联原通知时，概览会显示更新后的截止时间。可以点开核对新旧原文，做完后在「近期未截止」里标记完成。

## 下载安装

从 [Releases](../../releases) 下载 `XunHub-Setup-win-x64.exe`，发布页同时提供同名的 `.sha256` 校验文件。在 x64 Windows 10 或 11 上双击安装。安装包内置桌面程序、运行所需的 Python 环境、CPU 版推理程序和 Qwen3.5-2B 模型。系统缺少 WebView2 运行时时，安装器会提示并联网补装。首次打开会出现设置向导。只想试用时，可以先跳过设置，在收件箱里点「导入消息」。

### 接入自己的消息

1. 登录 Windows 上的官方 QQ 或微信客户端，保持消息同步。
2. 在 XunHub 向导里选择对应的本机账号文件夹，程序会保存配置。征得同意后，向导也会自动查找 QQ 或微信的账号目录：只检查目录名和文件结构，不打开、不读取聊天内容；找到多个账号时由你选择。找不到或不同意自动查找时，仍可手动选择文件夹。若文件夹不在默认位置，可从官方客户端的文件或存储设置打开数据目录。
3. 进入 XunHub 后，点「消息来源」选择要关注的会话，查看接收状态。

之后可以从开始菜单的「XunHub 设置」或托盘的「设置接入与模型」重新打开向导。接收范围取决于客户端已同步的内容和版本兼容性。

### 启用本地摘要

在向导中使用内置模型，即可开启本地摘要。之后可在「整理与模型」调整开关、CPU 线程数和刷新间隔，也可以到概览点「整理摘要」主动处理当天的消息。

## 先用虚构消息体验

如果想从源码体验，准备 Python 3.11 或更新版本，以下命令在 PowerShell 中从项目根目录运行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m xunhub --config config/example.json --data-dir data/demo --port 18768
```

另开一个 PowerShell 窗口，用下面的命令生成一条虚构通知。

```powershell
$deadline = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8)).AddMinutes(45)
"通知：请同学们$($deadline.ToString('yyyy年MM月dd日 HH:mm'))前完成班级签到。"
```

把 `http://127.0.0.1:18768/inbox` 粘贴到浏览器地址栏，点「导入消息」。平台选「其他」，来源填「虚构班群」，粘贴刚生成的通知，原消息时间留空，再点「保存并整理」。通知会出现在「未读」，点开可以查看原文和来源。

体验使用独立的 `data/demo/`，示例配置关闭了自动采集和模型。体验结束后，在启动服务的终端按 `Ctrl+C`。

## 从源码运行桌面版

准备 Windows、64 位 Python 3.11 或更新版本、.NET 10 SDK 和 Microsoft Edge WebView2 Runtime。在项目根目录运行，已创建 `.venv` 的话可以跳过第一行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
if (-not (Test-Path config/local.json)) { Copy-Item config/example.json config/local.json }
dotnet publish desktop/XunHub.Desktop -c Release
.\start.cmd
```

桌面窗口默认使用 `127.0.0.1:18767`，也可以用 `start-web.cmd` 在浏览器里打开同一套数据。一次启动其中一个入口。关窗口后桌面版继续在托盘运行，从托盘退出或运行 `stop.cmd` 可以停止后台。

开发者可以用 `start.cmd --setup` 打开同一设置向导。源码环境里启用摘要时，在向导中选用自己的 `llama-server.exe` 和 GGUF 文件。 [llama.cpp b12651](https://github.com/ggml-org/llama.cpp/releases/tag/b12651) · [Q4_K_M GGUF 示例](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/blob/main/Qwen3.5-2B-Q4_K_M.gguf)

## 数据与接收范围

- **消息能接到多少？** 自动接收依赖官方客户端已同步到本机的记录及客户端版本兼容性。历史消息可能有缺口，图片、卡片和附件可能只显示部分内容，重要通知以原会话为准。
- **数据存在哪里？** 安装版的消息、摘要和配置默认存放在本机 `%LOCALAPPDATA%\XunHub`。从源码运行时，数据在项目的 `data/`，私有配置在 `config/`。网页只监听回环地址。
- **怎么备份？** 从托盘退出，等后台停止后复制对应的数据和配置目录。分享截图或问题反馈时请使用虚构内容。

## 技术栈与项目结构

后端使用 Python、FastAPI 和 SQLite，前端使用原生 HTML、CSS 和 JavaScript。Windows 桌面宿主使用 .NET 10、WinForms 和 WebView2。

| 路径 | 内容 |
| --- | --- |
| [`xunhub/`](xunhub/) | Python 后端，负责消息接入、规则筛选、SQLite 存储、提醒和摘要 |
| [`xunhub/web/`](xunhub/web/) | 概览、收件箱及设置界面 |
| [`desktop/XunHub.Desktop/`](desktop/XunHub.Desktop/) | Windows 桌面窗口和 WebView2 宿主 |
| [`tests/`](tests/) 与 [`fixtures/`](fixtures/) | 自动化测试和虚构场景 |

## 开发检查

安装 Windows Python 依赖、Node.js 和 .NET 10 SDK，然后在项目根目录运行。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Get-ChildItem xunhub/web -Filter *.js | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "JavaScript 语法检查失败 $($_.Name)" }
}
dotnet publish desktop/XunHub.Desktop -c Release --nologo
```

Windows CI 使用这些检查验证规则、网页行为和桌面构建。测试使用虚构数据，无需登录 QQ 或微信，也无需模型或密钥。

在装有 Git、PowerShell 7、64 位 Python 3.13 和 .NET 10 SDK 的 Windows x64 构建机上，运行 `pwsh -NoProfile -File scripts/build-windows-installer.ps1` 可生成 `artifacts/windows-installer/dist/XunHub-Setup-win-x64.exe` 和 SHA-256 校验文件。 [打包脚本](scripts/build-windows-installer.ps1) · [内置资源清单](deployment/windows/BUNDLED_RESOURCES.md)

## AI 工具使用

这是个人项目，由作者组织开发、确定需求和技术路线。Codex、Claude Code 和 Antigravity 协作参与方案探索、代码实现、调试、测试和文档整理。

## 反馈与贡献

提 Issue 时可以附上 Windows 版本、启动方式、预期与实际表现，以及用虚构消息复现的步骤。修正文档、补充虚构场景和回归用例都欢迎。安全问题请按[安全报告说明](SECURITY.md)提交。

## 许可证与第三方资源

XunHub 源码采用 Apache-2.0。代码中改编的第三方组件及其来源、许可证见声明。 [项目许可证](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)

安装包内置 llama.cpp（MIT）和 Unsloth 提供的 Qwen3.5-2B `Q4_K_M` GGUF 权重。底模和量化权重均标注 Apache-2.0。 [llama.cpp 许可证](https://github.com/ggml-org/llama.cpp/blob/b12651/LICENSE) · [Qwen3.5-2B 许可证](https://huggingface.co/Qwen/Qwen3.5-2B/blob/main/LICENSE) · [Unsloth GGUF 模型卡](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF)
