# NapCat 实验配置

此目录用于兼容试验。Windows 版日常接收可以使用 QQ 的本地消息来源配置。

如需运行这里的 Compose，将经过验证的镜像摘要写到本地 `.env` 的 `NAPCAT_IMAGE`，再从此目录启动 Compose。端口仅绑定回环地址。运行生成的账号会话、配置和插件状态存放在 `private/`，作为本机数据处理。

XunHub 的旧 QQ 后台和 QQ 本地数据库接收互斥。试验连接与凭据路径在本机私有配置中设定，可从项目根目录的 [示例配置](../../config/example.json) 开始。
