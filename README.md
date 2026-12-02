# 微信聊天记录一键导出到 Muse（本地浏览器版）

在自己电脑上开个网页，勾人、预览、导出微信聊天记录到 Muse。只在你电脑上跑，不上公网。

## 能干什么

- 打开网页，勾选要导的人或群，先看预览（聊天泡泡的样子，能看懂），确认后再导出
- 导出是 JSON，文字、图片、语音、视频、文件都按文字说明记，不含原文件字节
- 新增模式只导上次之后的新消息，不用每次全量导
- 导出后写 `send_request.json`，等 Muse 经 Tailscale 来取
- `auto_export.py` 可以定时跑：每小时只导新增，写好等取；推不出去会在日志里写清楚原因
- 自动列表直接在网页上增删：页面顶部有“自动导出列表”，每行右边点“＋ 自动”加入、点“✓ 自动”移出，改完下次定时跑就按新名单
- 发送历史：页面上有“发送历史”，每个聊天都能看到已经发了从哪天到哪天、最后一次是什么时候发的
- 置顶：列表按最后消息时间排，全部 423 个会话都显示；微信里的置顶这个库里没有标记，点每行右边的“📌 置顶”就能让它排在最前面，存在 config.json 的 pinned_peers 里
- 折叠：发送历史默认是折起来的，点“展开”再看；会话列表可以点右上角“收起”折起来，点“展开”再打开
- 界面是液态玻璃：卡片和顶栏用 hyalite（MIT，`hyalite.js`，VII-Cae/hyalite--liquid-glass）在 Chromium 里做真折射，边缘带亮光，底下有慢慢漂的彩色光晕；其他浏览器自动退回毛玻璃，按钮按下立刻缩一下、松开弹簧弹回
- 定时发送：`wx_scheduled_send.py` 可以在指定时间自动给一个人发消息，读同目录的 `wx_send_chat.txt`（发给谁）、`wx_send_text.txt`（发什么）、`wx_send_mode.txt`（`single_only` 只发单聊，标题带 `(` 或 `|` 就拒发）；参数文件先查编码，乱码直接拒发不碰微信；发完验历史和输入框，确认发出去了才报成功。`wx_speed_send.py` 是手动触发的同款

## 定时发送怎么用

1. 把 `wx_scheduled_send.py` 和 `pc_helper` 模块放同一目录（`pc_helper` 提供 `_dpi`、`_wx_capture`、`_wx_click`、`_wx_paste`、`OUT_DIR`，本库不含它）
2. 在同目录写三个参数文件，都是 UTF-8：
   - `wx_send_chat.txt`：发给谁，比如好友名字
   - `wx_send_text.txt`：发什么，比如你好
   - `wx_send_mode.txt`：`single_only`（默认，只发单聊）或 `allow_group`（测试用，允许群）
3. 用 Windows 任务计划程序在指定时间跑它，或手动跑一次试试
4. 测试时在同目录放一个空文件 `wx_send_dryrun.txt`，脚本只找人、开聊天、验标题，不粘贴、不发送
5. 结果写 `out\wx_scheduled_send.json`，截图 `sched_*.png`，发完会验历史和输入框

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
- `hyalite.js`：液态玻璃引擎（MIT，VII-Cae/hyalite--liquid-glass），网页版引用它做真折射
- `export_mygirl.py`：导出逻辑（读解密库，转 JSON）
- `auto_export.py`：定时自动导出，只导新增
- `make_task_auto.ps1`：定时任务模板（每小时跑一次）
- `config.example.json`：配置模板，复制成 `config.json` 再填
- `wx_scheduled_send.py`：定时发送，在指定时间自动给一个人发消息（需 `pc_helper`，本库不含）
- `wx_speed_send.py`：手动触发发送，和定时版同款（需 `pc_helper`，本库不含）

## 许可证

MIT
