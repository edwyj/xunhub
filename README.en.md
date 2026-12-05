<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="xunhub/web/favicon.svg#readme-wordmark">
    <img src="xunhub/web/favicon-light.svg#readme-wordmark" width="48" height="48" align="texttop" alt="">
  </picture>
  <strong><em>XunHub</em></strong>
</h1>

**A local inbox and daily digest for Windows**

Assignments arrive in class chats, sign-up links land in club groups, and a new deadline can send you back to yesterday's messages. XunHub gives you one place to find what needs attention, verify the latest instructions, and follow up before deadlines.

**[Install on Windows](#install-on-windows)** · [Try a sample](#try-it-with-a-sample-message) · [Build from source](#build-and-run-the-desktop-app) · [Development notes](docs/DEVELOPMENT.md) · [简体中文](README.md)

- **Receive notices automatically** from the QQ and WeChat chats you follow. You can also import notices from channels such as DingTalk into the same inbox.
- **Review to-dos and changes separately from items worth noting.** When XunHub matches a correction to the original notice, you can check the updated deadline and mark the task done.
- **Keep messages and inference on your PC.** Rules filter messages in the background. Qwen3.5-2B runs on the CPU when a digest is needed and frees its memory when idle.

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/digest-demo-dark.png">
    <img src="docs/images/digest-demo-light.png" width="680" alt="XunHub daily digest with schedule changes and upcoming tasks on the left and the original and revised notices on the right.">
  </picture>
  <p><em>Fictional example. The deadline moves from 16:00 to 21:00, with the original and revised notices alongside.</em> <a href="docs/images/digest-demo-dark.png">Dark image</a> · <a href="docs/images/digest-demo-light.png">Light image</a></p>
</div>

## How XunHub works

### One inbox, entirely local

Receive messages automatically from the QQ and WeChat conversations you follow. You can also import notices manually from other channels such as DingTalk. Search, manage read status, and look up the original text and reminder history in one inbox. Check each conversation's collection status under **Message Sources (消息来源)**. Messages and digests stay on your device. XunHub requires no cloud account or API key. [See the inbox](docs/images/inbox-demo.png)

### Lightweight background processing

Rules handle routine filtering, deadline detection, and basic reminders, even with the model turned off. For digests, XunHub processes small batches grouped by conversation and time window. It reuses results when the input is unchanged, which reduces repeated inference.

### A 2B model with CPU-only inference

We use and test Qwen3.5-2B with `Q4_K_M` 4-bit GGUF weights, running on the local CPU through llama.cpp. A typical Windows laptop or desktop with enough available memory can run it without a dedicated GPU. Digest speed depends on the CPU and how many messages need processing. [Qwen3.5-2B model card](https://huggingface.co/Qwen/Qwen3.5-2B) · [llama.cpp](https://github.com/ggml-org/llama.cpp)

### On-demand model scheduling

Run a digest on a schedule or start one manually. With model-assisted urgent checks enabled, items with approaching deadlines take priority between batches. When both queues have work, the scheduler runs at most two urgent checks before returning to a digest batch.

XunHub starts the model at a lower process priority and defers startup when available memory is low. Consecutive jobs share the model process, which shuts down when idle to free memory. You can adjust the thread count and idle timeout.

The overview groups digest entries into changes and to-dos, and items worth noting. If a course chat posts a lab report extension the next day and XunHub can match it to the original notice, the overview shows the new deadline. Open both messages to check the change, then mark the task complete under **Upcoming deadlines (近期未截止)**.

## Install on Windows

Download `XunHub-Setup-win-x64.exe` from [Releases](../../releases) and run it on x64 Windows 10 or 11. The release includes a matching `.sha256` checksum file. The installer bundles the runtime and Qwen3.5-2B model. If WebView2 Runtime is missing, the installer guides you through downloading it. You can choose whether to add desktop and Start menu shortcuts.

On first launch, XunHub opens **Overview (概览)** and shows **Message Sources (消息来源)**. Connect WeChat or QQ, or choose **Set up later (稍后接入)** to explore the app first. The **User Guide (使用指引)** in the top-right corner walks you through following conversations, reading the inbox, and using the digest and settings. You can skip it and come back any time.

When you uninstall from Windows **Settings → Apps**, you can choose whether to remove your local data and configuration as well. By default, `%LOCALAPPDATA%\XunHub` is kept so a later reinstall can continue using it. Silent uninstalls keep the data unless `/DELETEUSERDATA` is passed.

### Connect QQ and WeChat

1. Sign in to the official WeChat or QQ client on Windows and keep it synced.
2. In the XunHub desktop app, open **Message Sources (消息来源)**, select the platform, and choose **Find accounts (自动查找账号)**. With your consent, XunHub checks local folder names and file structure. Select your account and choose **Connect selected account (接入所选账号)**. If you keep your account folder in a custom location, choose **Select manually (手动选择)**.
3. In the same window, follow the conversations you want and check their collection status. You can change or disconnect the account here later and keep the notices already collected. Coverage depends on what the official client has synced and which client version you use.

You can also start with a single notice by selecting **Import message (导入消息)** in the inbox.

### Use the local digest

A fresh install enables the bundled Qwen3.5-2B model. After messages arrive from conversations you follow, select **Generate digest (整理摘要)** on the overview page. Open a digest item to read its original messages or see what changed. The digest switch, CPU thread count, and refresh interval are under **Digest and Model (整理与模型)**.

Manually imported notices appear in the inbox. To add a notice to the digest, select **Add a missed notice (补记遗漏)** on the overview page, then choose **Include in digest (进摘要)**.

## Try it with a sample message

To try the source version, install Python 3.11 or newer and run these commands in PowerShell from the repository root.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m xunhub --config config/example.json --data-dir data/demo --port 18768
```

In a separate PowerShell window, generate a sample notice. The demo uses Chinese text to exercise the message rules.

```powershell
$deadline = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8)).AddMinutes(45)
"通知：请同学们$($deadline.ToString('yyyy年MM月dd日 HH:mm'))前完成班级签到。"
```

Open `http://127.0.0.1:18768/inbox` in your browser and select **Import message (导入消息)**. Choose **Other (其他)** as the platform, enter `虚构班群` as the source, and paste the notice. Leave the original message time blank and select **Save and process (保存并整理)**. The notice appears under **Unread (未读)**. Select it to see the original text and source.

The demo uses a separate `data/demo/` directory. The example configuration leaves automatic collection and the model disabled. Press `Ctrl+C` in the terminal running the service when you finish.

## Build and run the desktop app

Install 64-bit Python 3.11 or newer, the .NET 10 SDK, and the Microsoft Edge WebView2 Runtime on Windows. Run these commands from the repository root. Skip the first command if you already created `.venv`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
if (-not (Test-Path config/local.json)) { Copy-Item config/example.json config/local.json }
dotnet publish desktop/XunHub.Desktop -c Release
.\start.cmd
```

The desktop app uses `127.0.0.1:18767` by default. Alternatively, run `start-web.cmd` to open the same local data in a browser. Start one entry point at a time. Closing the desktop window leaves XunHub running in the system tray. To stop it, exit from the tray or run `stop.cmd`.

When running from source, `start.cmd --setup` points directly to **Message Sources** in the main window. To enable digests in this environment, set your own `llama-server.exe` and GGUF model paths in `config/local.json`. [llama.cpp b12651](https://github.com/ggml-org/llama.cpp/releases/tag/b12651) · [Example Q4_K_M GGUF weights](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/blob/main/Qwen3.5-2B-Q4_K_M.gguf)

## Data and collection coverage

- **How much history can XunHub collect?** Automatic collection depends on which records the official clients synced to the device and which client versions are compatible. Some history may be missing, and images, cards, or attachments may show only partial content. Refer to the original conversation for important details.
- **Where is my data stored?** The installed app keeps messages, digests, and settings under `%LOCALAPPDATA%\XunHub`. When running from source, data stays in the project's `data/` directory and private settings in `config/`. The web app listens only on loopback.
- **How do I back up my data?** Exit from the tray, wait for XunHub to stop, then copy the corresponding data and settings directories. Use fictional content when sharing screenshots or reporting issues.

## Tech stack and project layout

The backend uses Python, FastAPI, and SQLite. The frontend uses plain HTML, CSS, and JavaScript. The Windows desktop host uses .NET 10, WinForms, and WebView2.

| Path | Contents |
| --- | --- |
| [`xunhub/`](xunhub/) | Python backend for message intake, rule-based filtering, SQLite storage, reminders, and digests |
| [`xunhub/web/`](xunhub/web/) | Overview, inbox, and settings UI |
| [`desktop/XunHub.Desktop/`](desktop/XunHub.Desktop/) | Windows desktop window and WebView2 host |
| [`tests/`](tests/) and [`fixtures/`](fixtures/) | Automated tests and fictional test scenarios |

## Development checks

Install the Windows Python dependencies, Node.js, and the .NET 10 SDK, then run the following from the repository root.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Get-ChildItem xunhub/web -Filter *.js | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "JavaScript syntax check failed for $($_.Name)" }
}
dotnet publish desktop/XunHub.Desktop -c Release --nologo
```

Windows CI runs these checks for the rules, web interface, and desktop build. Tests use fictional data and require no QQ or WeChat sign-in, model, or credentials.

To build the installer, use an x64 Windows machine with Git, PowerShell 7, 64-bit Python 3.13, and the .NET 10 SDK. Run `pwsh -NoProfile -File scripts/build-windows-installer.ps1` to create `artifacts/windows-installer/dist/XunHub-Setup-win-x64.exe` and its SHA-256 checksum file. [Packaging script](scripts/build-windows-installer.ps1) · [Bundled resources](deployment/windows/BUNDLED_RESOURCES.md)

## AI tool use

This is a personal project. The author organizes development, sets requirements, and makes technical decisions. Codex, Claude Code, and Antigravity collaborate on exploring options, implementing code, debugging, testing, and writing documentation.

## Feedback and contributing

When opening an issue, include your Windows version, how you started XunHub, what you expected, what happened, and steps to reproduce the issue with fictional messages. Documentation fixes, fictional test cases, and regression tests are welcome. Report security issues through the [security reporting process](SECURITY.md).

## License and third-party resources

XunHub source code is licensed under Apache-2.0. The notices document the third-party code adaptations, their sources, and their licenses. [Project license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

The installer includes llama.cpp (MIT) and Unsloth's Qwen3.5-2B `Q4_K_M` GGUF weights. Both the base model and the quantized weights are listed under Apache-2.0. [llama.cpp license](https://github.com/ggml-org/llama.cpp/blob/b12651/LICENSE) · [Qwen3.5-2B license](https://huggingface.co/Qwen/Qwen3.5-2B/blob/main/LICENSE) · [Unsloth GGUF model card](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF)
