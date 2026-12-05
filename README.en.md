<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="xunhub/web/favicon.svg#readme-wordmark">
    <img src="xunhub/web/favicon-light.svg#readme-wordmark" width="48" height="48" align="texttop" alt="">
  </picture>
  <strong><em>XunHub</em></strong>
</h1>

**A local message inbox and daily digest for Windows**

Assignments drop in class groups, sign-up links scatter across club chats, a 16:00 deadline shifts to 21:00 the next morning, and "PDF only" sits in a separate follow-up. XunHub brings these scattered notices into one place so you can spot what actually needs action, verify the latest instructions, and stay ahead of every deadline.

**[Install on Windows](#install-on-windows)** · [Demo video](#demo-video) · [Try a sample](#try-it-with-a-sample-message) · [Build from source](#build-and-run-the-desktop-app) · [Development notes](docs/DEVELOPMENT.md) · [简体中文](README.md)

- **One inbox across channels:** Automatically collect notices from the **QQ and WeChat** conversations you follow, and manually import messages from channels such as DingTalk into the same inbox.
- **Cross-day updates with original evidence:** Actionable changes and to-dos stay cleanly separated from optional notices. When a reschedule or addendum matches an earlier notice, XunHub surfaces the latest deadline, links every original message in a side drawer, and tracks completion independently under **Upcoming deadlines (近期未截止)**.
- **100% local, light in the background:** Rules handle filtering and basic alerts with zero model overhead. When a digest is needed, the bundled **Qwen3.5-2B** model runs on demand on your CPU and exits when idle to free memory—nothing ever leaves your PC.

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/digest-demo-dark.png">
    <img src="docs/images/digest-demo-light.png" width="680" alt="XunHub daily digest with schedule changes and upcoming tasks on the left and the original and revised notices on the right.">
  </picture>
  <p><em>Fictional example: the deadline moves from 16:00 to 21:00 with an added format requirement, while the right drawer preserves the full evidence timeline.</em> <a href="docs/images/digest-demo-dark.png">Dark image</a> · <a href="docs/images/digest-demo-light.png">Light image</a></p>
</div>

## Demo video

https://github.com/user-attachments/assets/baa267ab-9277-4d92-98b0-d98ee0174136

> Full 4m32s recording of the native Windows desktop app (Chinese voiceover & subtitles), walking through live CPU-based daily digest generation, cross-day reschedule evidence tracing, task completion tracking, missed-notice entry & local preferences, unified multi-channel inbox, native account onboarding & interactive walkthrough, model scheduling, and real-time dark/light theme switching. The inline player uses a compressed preview; for the full 1080p HD original, download it from the [v0.2.1 Release](https://github.com/edwyj/xunhub/releases/tag/v0.2.1).

## How XunHub works

### Multi-channel, completely local

Followed QQ and WeChat conversations flow into one unified inbox, alongside manually imported notices from channels like DingTalk. Search across sources, manage read/unread states, inspect original text and rule-extracted deadline anchors, and monitor per-conversation collection status under **Message Sources (消息来源)**. Messages, digests, and preferences stay strictly on your machine—no cloud account or API key required. [See the inbox](docs/images/inbox-demo.png)

### Cross-day tracking with traceable evidence

The daily overview groups entries into **Changes & To-dos (变动与待办)** and **Worth noting (可留意)** while filtering out group chatter. When a course chat extends a deadline or adds requirements the next day and XunHub can link it to the original notice, the briefing leads with the latest effective requirement. Click any entry to verify the full timeline (**Original → Change → Addendum**) in the right drawer, then check off completed tasks under **Upcoming deadlines (近期未截止)** independently of read status.

### Rule-first, lightweight background

Routine filtering, deadline extraction, and basic desktop alerts run on local rules and keep working even if the model is turned off. For digests, XunHub groups work into small per-conversation time windows and reuses saved summaries whenever the input hasn't changed, avoiding redundant inference.

### A 2B model running purely on CPU

Daily use and verification run **Qwen3.5-2B** (`Q4_K_M` 4-bit GGUF) on the local CPU via **llama.cpp**. Any ordinary Windows laptop or desktop with enough available RAM can run it without a dedicated GPU; digest speed depends on your CPU and message volume. [Qwen3.5-2B model card](https://huggingface.co/Qwen/Qwen3.5-2B) · [llama.cpp](https://github.com/ggml-org/llama.cpp)

### On-demand scheduling, idle memory release

Digests run on a schedule or on manual click. With model-assisted urgent checks enabled, approaching deadlines take priority between digest batches (running at most two urgent checks in a row before advancing the next digest batch). The inference child starts on demand at lower process priority, defers startup when free memory is tight, shares one process across back-to-back tasks, and shuts down once idle to release RAM. Thread presets, idle timeout, refresh interval, and battery policy are all configurable in the UI.

## Install on Windows

Download `XunHub-Setup-win-x64.exe` (and its matching `.sha256` checksum) from [Releases](../../releases) and double-click to install on 64-bit Windows 10 or 11. The installer bundles the embedded Python runtime, desktop runtime, CPU llama.cpp, and Qwen3.5-2B model out of the box. If WebView2 Runtime is missing, the installer guides you through installing it, and you can optionally create desktop and Start menu shortcuts.

On first launch, XunHub opens **Overview (概览)** and presents **Message Sources (消息来源)**. Connect WeChat or QQ right away, or choose **Set up later (稍后接入)** to explore first. The **User Guide (使用指引)** in the top-right corner walks through following chats, using the inbox, running digests, and tuning settings with real UI controls—skippable and replayable anytime.

When uninstalling from Windows **Settings → Apps**, you can choose whether to delete your local data and config; by default `%LOCALAPPDATA%\XunHub` is preserved so reinstalling picks up where you left off. Silent uninstalls also keep data unless `/DELETEUSERDATA` is passed.

### Connect QQ and WeChat

1. Sign in to the official WeChat or QQ client on Windows and keep local sync active.
2. Open **Message Sources (消息来源)** in the XunHub desktop app, switch to the platform tab, and click **Find accounts (自动查找账号)**. After explicit consent, XunHub inspects local folder names and structure only—nothing is uploaded. Pick your account and click **Connect selected account (接入所选账号)** (or use **Select manually (手动选择)** for custom locations).
3. Follow the conversations you want and view live collection status in the same dialog. You can switch or disconnect accounts later while keeping collected history. Coverage depends on what the official client has synced locally and version compatibility.

No account handy yet? Open **Inbox (收件箱)** and click **Import message (导入消息)** to try the workflow with a single notice.

### Use the local digest

Fresh installs enable the bundled Qwen3.5-2B model by default. Once messages arrive from followed chats, click **Generate digest (整理摘要)** on the overview page and select any entry to inspect original messages and change timelines. The model toggle, CPU thread presets, idle timeout, battery policy, and refresh interval live under **Digest and Model (整理与模型)**.

Manually imported notices go to the inbox for reading and rule parsing. To add a missed or external-channel notice directly into today's briefing, click **Add a missed notice (补记遗漏)** on the overview page and choose **Include in digest (进摘要)**.

## Try it with a sample message

To test from source without signing in to QQ/WeChat or loading a model, install Python 3.11+ and run the following in PowerShell from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m xunhub --config config/example.json --data-dir data/demo --port 18768
```

In a second PowerShell window, generate a fictional notice due in 45 minutes (Chinese text exercises the built-in deadline rules):

```powershell
$deadline = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8)).AddMinutes(45)
"通知：请同学们$($deadline.ToString('yyyy年MM月dd日 HH:mm'))前完成班级签到。"
```

Open `http://127.0.0.1:18768/inbox`, click **Import message (导入消息)**, choose **Other (其他)**, enter `虚构班群` as the source, paste the notice, leave original time blank, and click **Save and process (保存并整理)**. It appears immediately under **Unread (未读)** with its original text, source, and parsed deadline.

This trial is isolated in `data/demo/` with automatic collection and the model disabled. Press `Ctrl+C` in the server terminal when finished.

## Build and run the desktop app

Requires Windows, 64-bit Python 3.11+, the .NET 10 SDK, and Microsoft Edge WebView2 Runtime. Run from the repository root (skip line 1 if `.venv` already exists):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
if (-not (Test-Path config/local.json)) { Copy-Item config/example.json config/local.json }
dotnet publish desktop/XunHub.Desktop -c Release
.\start.cmd
```

The desktop app listens on `127.0.0.1:18767` by default; `start-web.cmd` opens the same local profile in a browser (run one entry point at a time). Closing the window keeps XunHub running in the system tray—exit from the tray or run `stop.cmd` to stop the background service.

Use `start.cmd --setup` to launch straight into **Message Sources**. To enable digests when running from source, configure your own `llama-server.exe` and GGUF model paths in `config/local.json`. [llama.cpp b12651](https://github.com/ggml-org/llama.cpp/releases/tag/b12651) · [Example Q4_K_M GGUF weights](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/blob/main/Qwen3.5-2B-Q4_K_M.gguf)

## Data and collection coverage

- **How much history can XunHub collect?** Automatic collection depends on what the official clients have synced locally and client version compatibility. History gaps may occur, and images, cards, or attachments may only yield partial text—always verify critical arrangements in the original chat.
- **Where is my data stored?** Installed builds store messages, digests, and configuration under `%LOCALAPPDATA%\XunHub`. Source runs use `data/` and `config/` inside the repository. The local server binds strictly to loopback (`127.0.0.1`).
- **How do I back up my data?** Exit cleanly from the system tray, wait for the background process to stop, and copy the data and config directories. Always use fictional messages when sharing screenshots or opening issues.

## Tech stack and project layout

Backend built with **Python, FastAPI, and SQLite**; frontend built with plain **HTML, CSS, and JavaScript**; Windows desktop shell built with **.NET 10, WinForms, and WebView2**.

| Path | Contents |
| --- | --- |
| [`xunhub/`](xunhub/) | Python backend for message intake, rule-based filtering, SQLite storage, desktop reminders, and local digests |
| [`xunhub/web/`](xunhub/web/) | Overview briefing, unified inbox, settings, and onboarding UI |
| [`desktop/XunHub.Desktop/`](desktop/XunHub.Desktop/) | Native Windows shell, theme-adaptive icons, local account discovery, and WebView2 host |
| [`tests/`](tests/) and [`fixtures/`](fixtures/) | Automated regression suite and fictional scenarios |

## Development checks

Install the Windows Python dependencies, Node.js, and the .NET 10 SDK, then run from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Get-ChildItem xunhub/web -Filter *.js | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "JavaScript syntax check failed for $($_.Name)" }
}
dotnet publish desktop/XunHub.Desktop -c Release --nologo
```

Windows CI runs these same checks for rules, frontend syntax, and the desktop build. All tests use fictional fixtures and require no QQ/WeChat sign-in, model weights, or credentials.

On an x64 Windows machine with Git, PowerShell 7, 64-bit Python 3.13, and the .NET 10 SDK, run `pwsh -NoProfile -File scripts/build-windows-installer.ps1` to produce `artifacts/windows-installer/dist/XunHub-Setup-win-x64.exe` and its SHA-256 checksum file. [Packaging script](scripts/build-windows-installer.ps1) · [Bundled resources](deployment/windows/BUNDLED_RESOURCES.md)

## AI tool use

This is a personal open-source project led by the author, who owns requirements, product design, and technical direction. Codex, Claude Code, and Antigravity collaborate on exploring approaches, implementation, debugging, testing, and documentation.

## Feedback and contributing

When filing an issue, please include your Windows version, launch method, expected vs. actual behavior, and minimal reproduction steps using fictional messages. Documentation improvements, fictional test cases, and regression tests are always welcome. For security concerns, please follow the [security reporting process](SECURITY.md).

## License and third-party resources

XunHub source code is licensed under **Apache-2.0**. Adapted third-party components, their origins, and their licenses are documented in the notices file. [Project license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

The Windows installer bundles **llama.cpp** (MIT) and Unsloth's **Qwen3.5-2B `Q4_K_M`** GGUF weights (both base model and quantized weights are listed under Apache-2.0). [llama.cpp license](https://github.com/ggml-org/llama.cpp/blob/b12651/LICENSE) · [Qwen3.5-2B license](https://huggingface.co/Qwen/Qwen3.5-2B/blob/main/LICENSE) · [Unsloth GGUF model card](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF)
