<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="xunhub/web/favicon.svg#readme-wordmark">
    <img src="xunhub/web/favicon-light.svg#readme-wordmark" width="48" height="48" align="texttop" alt="">
  </picture>
  <strong><em>XunHub</em></strong>
</h1>

**面向 Windows 的本地消息收件箱与每日摘要**

作业发在班群，报名链接散在社团群，原通知说下午四点交，隔天改到晚上九点，「只收 PDF」还藏在另一条补充里——XunHub 把多处群聊通知汇成一处，帮你筛出真正要办的事、核对最新要求，并一路跟进到截止前。

**[Windows 安装](#下载安装)** · [演示视频](#演示视频) · [虚构消息体验](#先用虚构消息体验) · [源码运行](#从源码运行桌面版) · [开发文档](docs/DEVELOPMENT.md) · [English](README.en.md)

- **多渠道收归一体**：自动同步你关注的 **QQ、微信会话**，钉钉等其他渠道的通知也能手动导入同一个收件箱。
- **跨天更正自动关联**：「变动与待办」和「可留意」清晰分栏；能关联上的改期与补充会直接合并显示最新截止时间，点开即可回看新旧原文，办完后在「近期未截止」勾选完成。
- **完全本地，轻载常驻**：日常筛选与基础提醒全由规则完成；需要摘要时再按需拉起内置的 **Qwen3.5-2B** 在纯 CPU 上推理，空闲后自动退出释放内存，数据全程不离开本机。

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/digest-demo-dark.png">
    <img src="docs/images/digest-demo-light.png" width="680" alt="XunHub 每日摘要。左侧汇总改期、待办和近期截止事项，右侧显示改期前后的原通知。">
  </picture>
  <p><em>虚构示例：作业截止从 16:00 延至 21:00 并补充格式要求，右侧完整保留改期依据。</em> <a href="docs/images/digest-demo-dark.png">深色原图</a> · <a href="docs/images/digest-demo-light.png">浅色原图</a></p>
</div>

## 演示视频

https://github.com/user-attachments/assets/baa267ab-9277-4d92-98b0-d98ee0174136

> 完整 4 分 32 秒原生 Windows 桌面版实录（含配音与字幕），依次演示「今日简报」实时 CPU 整理、跨天改期原文溯源与完成闭环、补记遗漏与偏好学习、多渠道统一收件箱、原生来源接入与新手指引、本地模型调度以及深浅双主题实时切换。页内嵌入版为适配展示经过压缩，如需 1080p 高清原片，可前往 [v0.2.1 Release](https://github.com/edwyj/xunhub/releases/tag/v0.2.1) 下载。

## 设计特色

### 多渠道聚合，数据留在本地

关注的 QQ 与微信会话自动汇入统一收件箱，钉钉等暂未自动接入的渠道也支持手动导入。所有通知可在同一界面内搜索、管理已读状态、查看完整原文与规则提取的截止依据，并在「消息来源」里透明查看各会话的接收与补采状态。消息、摘要与个人偏好全部保存在本机，无需任何云端账号或 API 密钥。[查看收件箱示例](docs/images/inbox-demo.png)

### 跨天追踪，每条结论都可回溯原文

概览将每日摘要拆分为「变动与待办」和「可留意」，滤除无关群聊闲聊。当课程群隔天发来作业延期或格式补充、且上下文足以关联原通知时，简报会直接呈现最新有效的截止时间与要求；点开条目即可在右侧抽屉按时间线核对「原通知 → 后续变动 → 后续补充」，做完后在「近期未截止」独立标记完成——读过通知与办完事项互不混淆。

### 规则打底，后台低占用

常规通知筛选、截止时间提取与基础桌面提醒全部由本地规则引擎承担，即便彻底关闭模型也能照常工作。生成每日摘要时，XunHub 按会话与时间窗口分小批整理，并对内容未变化的批次直接复用既有结果，避免反复消耗算力。

### 2B 小模型，纯 CPU 即可运行

日常使用与验证采用 **Qwen3.5-2B** 的 `Q4_K_M` 四位量化 GGUF 模型，通过 **llama.cpp** 在本机 CPU 上推理。只要可用内存充裕，普通 Windows 笔记本和台式机无需独立显卡即可流畅使用（实际整理耗时取决于 CPU 性能与当日消息量）。[Qwen3.5-2B 模型说明](https://huggingface.co/Qwen/Qwen3.5-2B) · [llama.cpp](https://github.com/ggml-org/llama.cpp)

### 按需拉起，空闲释放内存

摘要支持定时自动刷新，也可随时手动触发；开启模型辅助的紧急判断后，临期事项会在摘要批次之间优先插队处理（两类任务并发排队时，最多连续判断两项即推进一批摘要，避免饥饿）。推理子进程以低优先级按需启动，内存紧张时自动暂缓；连续任务复用同一进程，空闲超时后自动退出释放内存。CPU 线程数、空闲保留时间、刷新间隔与电池策略均可在界面内按需调节。

## 下载安装

前往 [Releases](../../releases) 下载 `XunHub-Setup-win-x64.exe`（同页附带 `.sha256` 校验文件），在 64 位 Windows 10 或 Windows 11 上双击即可安装。安装包已内置 Python 运行环境、桌面运行时、CPU 版 llama.cpp 及 Qwen3.5-2B 量化模型，开箱即用；若系统缺少 WebView2 Runtime，安装程序会引导联网补装，并可自选创建桌面与开始菜单快捷方式。

首次启动将直接进入「概览」并弹出「消息来源」，可立刻接入微信或 QQ，也可先点「稍后接入」浏览界面。右上角的「使用指引」直接复用真实控件，分五步带你熟悉会话关注、收件箱、每日摘要与常用设置，随时可跳过或重新打开。

通过 Windows「设置 → 应用」卸载时，可自主选择是否一并清除本机数据与配置；默认保留 `%LOCALAPPDATA%\XunHub`，日后重装即可无缝延续原有记录。静默卸载同样默认保留数据，仅在显式传入 `/DELETEUSERDATA` 时才会删除。

### 接入微信与 QQ

1. 在 Windows 本机登录官方微信或 QQ 客户端，保持消息正常同步。
2. 打开 XunHub 桌面版的「消息来源」，切换对应平台后点击「自动查找账号」。经你明确同意后，XunHub 仅在本机检查账号目录名与文件结构，不会上传任何信息；勾选目标账号并点「接入所选账号」即可（账号目录位于自定义路径时可改用「手动选择」）。
3. 在同一窗口勾选要关注的群聊或私聊，并查看实时接收状态。日后可随时更换账号或解除接入，已收录的历史通知仍会保留。实际接收范围取决于官方客户端已同步的本地记录及版本兼容性。

如果手边暂不方便接入账号，也可以先到「收件箱」点击「导入消息」，从一条通知快速体验完整整理流程。

### 使用本地摘要

全新安装默认启用内置的 Qwen3.5-2B 模型。已关注会话收到消息后，在「概览」点击「整理摘要」即可生成当日简报，点开任意条目可在右侧核对原文与改期时间线；模型开关、线程预设、空闲释放时间、电池策略与刷新周期集中在右上角「整理与模型」。

普通「导入消息」会进入「收件箱」供查阅与规则解析；若想将某条漏掉或其他渠道的通知直接补进当日简报，可在「概览」左侧点击「补记遗漏」并选择「进摘要」。

## 先用虚构消息体验

如果你希望直接从源码试用（无需登录 QQ/微信，也无需模型），准备好 Python 3.11 或更新版本后，在项目根目录的 PowerShell 中执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m xunhub --config config/example.json --data-dir data/demo --port 18768
```

另开一个 PowerShell 窗口，生成一条 45 分钟后截止的虚构通知：

```powershell
$deadline = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8)).AddMinutes(45)
"通知：请同学们$($deadline.ToString('yyyy年MM月dd日 HH:mm'))前完成班级签到。"
```

在浏览器打开 `http://127.0.0.1:18768/inbox`，点击「导入消息」：平台选「其他」，来源填「虚构班群」，粘贴刚生成的通知，原消息时间留空，点击「保存并整理」。这条通知会立即进入「未读」，点开即可查看原文、来源及规则提取的截止时间。

以上体验完全隔离在 `data/demo/` 目录中，示例配置默认关闭自动采集与本地模型；结束体验时在服务终端按 `Ctrl+C` 即可退出。

## 从源码运行桌面版

需要 Windows、64 位 Python 3.11 或更新版本、.NET 10 SDK 以及 Microsoft Edge WebView2 Runtime。在仓库根目录运行以下命令（如已建好 `.venv` 可跳过第一行）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
if (-not (Test-Path config/local.json)) { Copy-Item config/example.json config/local.json }
dotnet publish desktop/XunHub.Desktop -c Release
.\start.cmd
```

桌面版默认监听 `127.0.0.1:18767`，也可以用 `start-web.cmd` 在浏览器访问同一份数据（同一时间只启动一个入口即可）。关闭主窗口后程序会最小化到系统托盘继续运行，可通过托盘菜单退出或执行 `stop.cmd` 彻底停止后台。

开发者可用 `start.cmd --setup` 启动并直接打开「消息来源」。在源码环境下启用本地摘要时，需在 `config/local.json` 中填入本机的 `llama-server.exe` 与 GGUF 权重路径。[llama.cpp b12651](https://github.com/ggml-org/llama.cpp/releases/tag/b12651) · [Q4_K_M GGUF 示例](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/blob/main/Qwen3.5-2B-Q4_K_M.gguf)

## 数据与接收范围

- **能收到哪些消息？** 自动接收依赖官方客户端已同步到本机的记录及版本兼容性。历史记录可能存在缺口，图片、卡片与附件有时只能提取部分文本，重要安排请始终以原会话为准。
- **数据存在哪里？** 安装版默认将消息、摘要与配置存放在 `%LOCALAPPDATA%\XunHub`；源码运行则存放在仓库内的 `data/` 与 `config/`。本地服务仅绑定回环地址 `127.0.0.1`，不对外暴露端口。
- **如何安全备份？** 先从系统托盘完全退出 XunHub，确认后台停止后再复制数据与配置目录。对外分享截图或提交 Issue 时，请务必使用虚构消息，避免泄露真实聊天内容。

## 技术栈与项目结构

后端基于 **Python、FastAPI 与 SQLite** 构建，前端采用原生 **HTML、CSS 与 JavaScript**，Windows 桌面宿主使用 **.NET 10、WinForms 与 WebView2**。

| 路径 | 说明 |
| --- | --- |
| [`xunhub/`](xunhub/) | Python 后端：消息接入、规则筛选、SQLite 存储、桌面提醒与本地摘要 |
| [`xunhub/web/`](xunhub/web/) | 概览简报、统一收件箱及应用内设置与引导界面 |
| [`desktop/XunHub.Desktop/`](desktop/XunHub.Desktop/) | Windows 原生桌面窗口、深浅自适应图标、账号发现与 WebView2 宿主 |
| [`tests/`](tests/) 与 [`fixtures/`](fixtures/) | 自动化回归测试与脱敏虚构场景 |

## 开发与构建检查

安装 Windows Python 依赖、Node.js 和 .NET 10 SDK 后，可在项目根目录运行全套校验：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Get-ChildItem xunhub/web -Filter *.js | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "JavaScript 语法检查失败 $($_.Name)" }
}
dotnet publish desktop/XunHub.Desktop -c Release --nologo
```

Windows CI 同样执行这组检查来验证规则逻辑、前端语法与桌面端构建；所有测试均基于虚构数据，无需登录 QQ/微信，也不依赖模型或任何密钥。

在装有 Git、PowerShell 7、64 位 Python 3.13 与 .NET 10 SDK 的 Windows x64 机器上，运行 `pwsh -NoProfile -File scripts/build-windows-installer.ps1` 即可打包生成 `artifacts/windows-installer/dist/XunHub-Setup-win-x64.exe` 及对应的 SHA-256 校验文件。[打包脚本](scripts/build-windows-installer.ps1) · [内置资源清单](deployment/windows/BUNDLED_RESOURCES.md)

## AI 工具协作说明

本项目为个人独立发起与主导的开源项目，由作者负责需求定义、产品设计与技术路线拍板；Codex、Claude Code 与 Antigravity 协作参与方案探索、代码实现、排障测试及文档整理。

## 反馈与贡献

提交 Issue 时欢迎附上 Windows 版本、启动方式、预期与实际行为，以及用虚构消息复现的最小步骤。同样欢迎改进文档、补充虚构场景或贡献回归测试。如发现安全相关问题，请按[安全报告说明](SECURITY.md)渠道反馈。

## 许可证与第三方资源

XunHub 源码以 **Apache-2.0** 协议开源；代码中参考或改编的第三方组件来源与许可均列于声明文件。[项目许可证](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)

Windows 安装包内置 **llama.cpp**（MIT）与 Unsloth 提供的 **Qwen3.5-2B `Q4_K_M`** GGUF 量化权重（底模与量化权重均标注 Apache-2.0）。[llama.cpp 许可证](https://github.com/ggml-org/llama.cpp/blob/b12651/LICENSE) · [Qwen3.5-2B 许可证](https://huggingface.co/Qwen/Qwen3.5-2B/blob/main/LICENSE) · [Unsloth GGUF 模型卡](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF)
