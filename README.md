# XunHub

XunHub 是面向 Windows 的本地通知收件箱。课程、项目或社团分散在几个群里时，可以在一处查看作业、签到、报名和改期通知，点开就能看到原文和消息来源。

- **低占用，适合后台常驻。** 日常筛选和提醒用规则处理。由 XunHub 管理的本地模型按需加载，空闲后释放，推理线程数和空闲保留时间都可以调整。
- **消息和摘要完全在本机处理。** 消息存入本机 SQLite，摘要由本机模型生成。XunHub 无需云服务账号或 API 密钥。
- **多消息渠道进同一个收件箱。** 自动接收已关注的 QQ、微信会话，也可以手动导入钉钉等渠道的通知，统一搜索和管理已读状态。

[用虚构消息体验](#先用虚构消息体验) · [从源码运行桌面版](#从源码运行桌面版) · [接入自己的消息](#接入自己的消息)

## 可以做什么

- **在收件箱查通知。** 按未读、已读切换，搜索通知内容或来源。点开一条通知，可以看原文、接收与提醒记录，也可以重新标为未读。
- **在概览看紧急事项和每日摘要。** 启用本地模型后，摘要把「变动与待办」和「可留意」分组。点摘要句子可以追溯原文，仍有效的事项会出现在「近期未截止」，可以标记完成。
- **在「消息来源」查看接收情况。** 按会话设定关注对象，直接查看接收状态或历史缺口。

![XunHub 收件箱，左侧是筛选后的通知，右侧是选中通知的原文和来源](docs/images/inbox-demo.png)

上图使用虚构消息。

## 先用虚构消息体验

准备 Python 3.11 或更新版本。以下命令在 PowerShell 中从项目根目录运行。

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

当前提供源码。准备 Windows、64 位 Python 3.11 或更新版本、.NET 10 SDK 和 Microsoft Edge WebView2 Runtime。在项目根目录运行，已创建 `.venv` 的话可以跳过第一行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-windows.txt
if (-not (Test-Path config/local.json)) { Copy-Item config/example.json config/local.json }
dotnet publish desktop/XunHub.Desktop -c Release
.\start.cmd
```

桌面窗口默认使用 `127.0.0.1:18767`，也可以用 `start-web.cmd` 在浏览器里打开同一套数据。一次启动其中一个入口。关窗口后桌面版继续在托盘运行，从托盘退出或运行 `stop.cmd` 可以停止后台。

### 接入自己的消息

示例配置默认关闭自动采集。只绑定你有权读取的账号和会话，保持 Windows 上的官方客户端登录并同步。

- **QQ**　设置 `qq_account_id`，在 `qq_database.account_dir` 指定同一账号的数字目录，把 `qq_database.enabled` 改为 `true`，并保持 `qq_background.enabled` 为 `false`。可以用 `qq_groups` 提前选定群聊，启动后在「消息来源」管理关注对象。
- **微信**　把 `wechat_database.enabled` 改为 `true`，让 `wechat_database.binding_file` 指向自己的私有 JSON 文件。绑定文件包含 `account_dir`（客户端账号绝对路径）、`account_id`（为该绑定保留的 20 位小写十六进制标识）、`chats`（每项含 `chat_id` 与 `source_name`）、`since`（Unix 秒）和 `poll_seconds`（1 到 60 秒）。客户端账号目录、会话标识和绑定文件都留在本机。

`config/local.json` 中的采集路径和绑定文件路径相对于 `config/` 解析。配置完成后重启，在「消息来源」核对关注对象和接收状态。

### 可选的本地摘要

在 `config/local.json` 的顶层加入下列 `local_digest` 配置，将两个路径换为本机的 `llama-server` 程序和兼容的 GGUF 权重，再重启。摘要在本机 CPU 上生成，推理程序和模型权重需自行准备。

```json
{
  "local_digest": {
    "enabled": true,
    "server_file": "C:/你的目录/llama-server.exe",
    "model_file": "C:/你的目录/your-model.gguf"
  }
}
```

启用后，在概览点「整理摘要」可以主动整理当天消息。检查更早的内容时，可切换概览日期。

## 数据与接收范围

- **消息能接到多少？** 自动接收依赖官方客户端已同步到本机的记录及客户端版本兼容性。历史消息可能有缺口，图片、卡片和附件可能只显示部分内容，重要通知以原会话为准。
- **数据存在哪里？** 默认消息、摘要和处理状态存放在本机 `data/` 目录。网页只监听回环地址，接入配置来自 `config/local.json` 及用户指定的绑定文件。
- **怎么备份？** 从托盘退出或运行 `stop.cmd`，等后台停止后再复制 `data/`、`config/local.json` 和自己配置的绑定文件。分享截图或问题反馈时请使用虚构内容。

## 项目结构

| 路径 | 内容 |
| --- | --- |
| [`xunhub/`](xunhub/) | Python 后端，负责消息接入、规则筛选、SQLite 存储、提醒和摘要 |
| [`xunhub/web/`](xunhub/web/) | 概览、收件箱及设置界面 |
| [`desktop/XunHub.Desktop/`](desktop/XunHub.Desktop/) | Windows 桌面窗口和 WebView2 宿主 |
| [`tests/`](tests/) 与 [`fixtures/`](fixtures/) | 自动化测试和虚构场景 |

## 开发检查

安装 Windows Python 依赖、Node.js 和 .NET 10 SDK，然后在项目根目录运行。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Get-ChildItem xunhub/web -Filter *.js | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "JavaScript 语法检查失败 $($_.Name)" }
}
dotnet publish desktop/XunHub.Desktop -c Release --nologo
```

Windows CI 使用这些检查验证规则、网页行为和桌面构建。测试使用虚构数据，无需登录 QQ 或微信，也无需模型或密钥。

## 反馈与贡献

提 Issue 时可以附上 Windows 版本、启动方式、预期与实际表现，以及用虚构消息复现的步骤。修正文档、补充虚构场景和回归用例都欢迎。安全问题请按[安全报告说明](SECURITY.md)提交。

## 许可证

XunHub 源码采用 [Apache License 2.0](LICENSE)。项目使用的第三方软件和资产见 [第三方声明](THIRD_PARTY_NOTICES.md)。
