# 微信一键导出（本地浏览器版）

在自己电脑上开个网页，勾人、预览、导出微信聊天记录。只在你电脑上跑，不上公网。

## 能干什么

- 打开网页，勾选要导的人或群，先看预览（聊天泡泡的样子，能看懂），确认后再导出
- 导出是 JSON，文字、图片、语音、视频、文件都按文字说明记，不含原文件字节
- 新增模式只导上次之后的新消息，不用每次全量导
- 导出后写 `send_request.json`，等接收方（比如你的 AI 助手）经 Tailscale 来取
- `auto_export.py` 可以定时跑：每小时只导新增，写好等取；推不出去会在日志里写清楚原因

## 不能干什么

- 不取密钥、不解密。你的微信库必须是已经解密好的明文 SQLite（比如用 `wcdb-key-tool` 解出的那份），这个工具只读那份，不碰 `all_keys.json`，也不碰加密原库
- 不上传到任何公网，不发文件本身。发送只是写个清单，等接收方来取
- 媒体目前是占位符：图片显示 `[图片]`，语音 `[语音]`，视频 `[视频]`，文件显示文件名，不含原文件

## 需要什么

- Windows 电脑，微信 4.x，聊天记录在本地
- Python 3.8+，装一个依赖：`pip install zstandard`
- 已经解密好的库，目录里有 `message/message_*.db`、`contact/contact.db`、`session/session.db`

## 怎么装

1. 把 `config.example.json` 复制成 `config.json`，填好三样：
   - `decrypted`：解密库的路径
   - `out_dir`：导出 JSON 放哪里
   - `me_wxid`：你自己的微信号 `wxid_xxx`
   - `port`：网页端口，默认 8765（被占了就换一个）
   - `auto_peers`：定时自动导的会话 `username` 列表，空着就用以前导过的
2. 跑网页版：`python wechat_export_server.py`，浏览器打开 `http://127.0.0.1:8765`，输入同目录 `password.txt` 里的密码（首次运行自动生成）
3. 勾选人/群，选“新增”或“全部”，点预览，确认后点导出，再点发送

## 定时自动推送

跑一次试试：`python auto_export.py`

没问题后，用 Windows 任务计划程序定时跑它：

- 参考 `make_task_auto.ps1`，改好里面的路径后右键用 PowerShell 跑一次，它会建一个每小时跑一次的任务
- 每次跑完写 `auto_export.log`，成功写“推送就绪”，失败写“推送失败”加原因，定时任务也会显示失败
- 如果这次 0 条新消息，日志写“无新消息”，不算失败
- 如果解密库不见了、磁盘满了、库被微信占用锁住了，脚本会直接报错退出，日志里能看到是哪一步失败

## 安全

- 只绑 `127.0.0.1`，不对外暴露端口，不做端口转发、不绑域名
- 全站要密码，密码在同目录 `password.txt`，只有本机能读，改完密码要重启服务
- `config.json`、`password.txt`、导出的 JSON、解密库都不要进仓库，看 `.gitignore`
- 聊天记录是你自己的，导出的 JSON 也只在你电脑上，别传网盘、别进 git

## 文件

- `wechat_export_server.py`：网页版，预览/导出/发送
- `export_mygirl.py`：导出逻辑（读解密库，转 JSON）
- `auto_export.py`：定时自动导出，只导新增
- `make_task_auto.ps1`：定时任务模板（每小时跑一次）
- `config.example.json`：配置模板，复制成 `config.json` 再填

## 许可证

MIT
