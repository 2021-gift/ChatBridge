# ChatBridge

Windows 桌面聊天读取工具 · Python CLI + Agent Skill · 实验版

[下载最新 Skill 安装包](https://github.com/2021-gift/ChatBridge/releases/latest/download/windows-chat-cli.zip) · [版本与校验文件](https://github.com/2021-gift/ChatBridge/releases/latest) · [更新记录](CHANGELOG.md)

想从课程群里找出作业截止日期，又没有权限邀请群机器人？ChatBridge 可以读取已登录客户端中加载的文本，输出 JSON，交给你选择的工具整理。程序没有发送消息的命令。

| 客户端 | 读取方式 | 可用范围 |
| --- | --- | --- |
| QQ | Windows 无障碍接口 | 已加载群聊、按群名切换、后台、最小化及托盘读取 |
| 飞书 | Windows 无障碍接口 | 会话列表、按名称切换、最小化及托盘读取 |
| 微信 | Windows 中文 OCR，可选 AgentMouse | 后台翻页、关键词搜索、侧栏会话切换、恢复已有窗口 |
| 企业微信 | Windows 中文 OCR | 会话列表、切换、后台翻页、关键词搜索、窗口恢复 |
| 钉钉 | Windows 中文 OCR，切换时使用 AgentMouse | 会话列表、切换、后台翻页、关键词搜索、窗口恢复 |

## 快速试用

Windows 交互式桌面需要 Python 3.10+ 和 Windows PowerShell。下载并解压仓库，在包含本文件的目录打开 PowerShell。先登录 QQ，打开一个允许读取的群聊。

~~~powershell
python -m pip install -r requirements.txt
python windows-chat-cli/scripts/chat.py qq check
python windows-chat-cli/scripts/chat.py qq list
python windows-chat-cli/scripts/chat.py qq read "示例课程群"
~~~

将示例群名换成列表中的完整名称。省略名称可读取当前群。下方为虚构的读取结果节选。

~~~json
{"ok":true,"window_before":"minimized","window_after":"minimized","title":"示例课程群","blocks":[["周五前提交实验报告"]]}
~~~

## 从系统托盘读取

先在桌面客户端打开目标聊天，再收起到系统托盘。程序只操作仍在运行的客户端。下面的命令读取当前会话，省略会话名可避免切换时标记已读。

~~~powershell
python windows-chat-cli/scripts/chat.py qq read
python windows-chat-cli/scripts/chat.py feishu read
python windows-chat-cli/scripts/chat.py wechat read --restore
python windows-chat-cli/scripts/chat.py wxwork read --restore
python windows-chat-cli/scripts/chat.py dingtalk read --restore
~~~

QQ 和飞书直接访问已加载的无障碍控件，收起后能否读取取决于客户端是否保留这些控件。实测飞书 7.39.5 的托盘读取适用于已打开的会话和列表。切换到其他会话请先打开飞书主窗口。

微信、企业微信和钉钉需要保留主窗口，并允许临时显示。加 `--restore` 后，单屏读取会先在内存中取得画面，立即收回窗口，再识别文字。翻阅历史和搜索时，窗口会在后台保持到滚动恢复完成，可能持续数十秒。**窗口可能闪现或被屏幕共享捕获。** 需要全程隐藏时，请勿使用 `--restore`。

成功时检查 `ok` 和 `title`。从托盘读取后，`window_before` 和 `window_after` 均应为 `hidden`。对临时还原的窗口，`temporarily_restored` 为 `true`。如用户激活了目标窗口，程序会停止并保留前台。不要在运行时强行结束进程。

微信优先用本地 AgentMouse 唤醒托盘中的主窗口，成功时 `restore_method` 为 `agentmouse_tray`。在缺少 AgentMouse 的电脑上，微信的 `win32` 临时还原可能只能读到收起时的旧画面。所有客户端的输出都以本机已加载内容为限，无法证明消息实时或完整。

## 企业微信和钉钉

使用已登录的 Windows 客户端，打开聊天页。两款客户端可以在其他窗口后方读取，无需机器人或虚拟机。识别由本机 Windows 简体中文 OCR 完成。实测缩放为 150%，企业微信 5.0.16 的外窗为 2566×1534，钉钉 9.0.10 为 1829×1440。侧栏宽度和布局也会影响识别。

~~~powershell
python windows-chat-cli/scripts/chat.py wxwork check
python windows-chat-cli/scripts/chat.py wxwork list --restore
python windows-chat-cli/scripts/chat.py wxwork switch "示例课程群" --restore
python windows-chat-cli/scripts/chat.py wxwork history --pages 5 --restore
python windows-chat-cli/scripts/chat.py dingtalk list
python windows-chat-cli/scripts/chat.py dingtalk switch "示例课程群"
python windows-chat-cli/scripts/chat.py dingtalk read
python windows-chat-cli/scripts/chat.py dingtalk search "截止" --all --pages 10
python windows-chat-cli/scripts/chat.py dingtalk restore
~~~

上述命令中的 `wxwork` 和 `dingtalk` 可以互换。先检查 `list` 的 `current` 和 `items`，再对完整、唯一的侧栏名称使用 `switch`。切换可能标为已读，成功后留在目标会话。长标题、重名、侧栏重排或缺少时间标记都可能让程序拒绝切换。切换后检查 `verified` 和 `title`。

**两款客户端中只有钉钉切换到不同会话时需要下方介绍的 AgentMouse 和 Node.js。** 钉钉需要处于当前 Windows 虚拟桌面，可以被其他窗口遮挡。若返回 `dingtalk_requires_current_desktop`，先切回钉钉所在的桌面。读取、历史翻页和搜索均可独立使用。两款客户端都无需 DSH。

`--restore` 操作后会重新最小化或隐藏。独立的 `restore` 会保留恢复后的窗口。钉钉重新还原时可能出现几像素的排版差异。其他参数和结果字段见下节。

## 翻页和搜索的通用参数

以微信为例，打开目标聊天，保留一个主窗口。实测环境为微信 4.2.1.11、150% 缩放、1342×971 像素外窗。需要 Node.js、本机 DSH Windows Computer Use 和简体中文 OCR。窗口可以在其他应用后面。若已最小化或收起到托盘，允许暂时显示时才加 `--restore`。窗口可能在屏幕上闪现或被屏幕共享捕获。微信藏入托盘后，可尝试下方的独立恢复命令。

~~~powershell
python windows-chat-cli/scripts/chat.py wechat check --restore
python windows-chat-cli/scripts/chat.py wechat history --pages 10 --restore
python windows-chat-cli/scripts/chat.py wechat search "截止" --pages 10 --restore
python windows-chat-cli/scripts/chat.py wechat search "实验报告" --all --pages 5
~~~

`check` 只返回识别行数和状态。用 `read` 读取当前一屏。用 `history` 从当前位置向上翻阅 1 至 10 屏，默认 3 屏，含起始屏。相邻屏幕会有重叠，程序按实际移动距离和文字位置去重，尽量保留不同位置的相同内容。读取结束会尝试回到开始位置并检查画面。即使不加 `--restore`，也会尝试恢复滚动位置。

下面用虚构的两屏结果展示主要字段，`lines` 按从早到晚排列。识别结果可能包含昵称、时间或一条消息的多行文字。

~~~json
{"ok":true,"title":"示例群","pages_read":2,"initial_count":1,"added":[1],"count":2,"lines":["明天交报告","收到"],"stop":"page_limit","position_restored":true,"temporarily_restored":true,"minimized_after":true}
~~~

读取期间请勿操作目标窗口。检测到切换会话、窗口变化或无法确认页面重叠时，程序会停止，必要时保留当前位置，避免继续滚动另一个聊天。退出码 2 表示用法或依赖有误，4 表示读取或恢复失败。失败时检查 `stop`、`error` 和 `position_restored`，不要据此推断聊天内容。详见 [Skill 的结果说明](windows-chat-cli/SKILL.md#历史翻页与搜索)。

`search` 在当前聊天逐屏查找，只返回匹配的 OCR 行。默认在首次命中的一屏停止，加 `--all` 会继续搜索到指定屏数或无法继续翻页。比对时忽略空白和英文大小写，统一全角和半角。跨行关键词可能漏检。`found: false` 仅代表已扫描范围内未命中。搜索与历史读取都不需要 AgentMouse。

## 微信会话切换与窗口恢复

可选依赖为 [AgentMouse 0.8.3 Windows x64](https://github.com/Mint-hfut/AgentMouse/releases/tag/v0.8.3)，需 Node.js 18+ x64。使用官方 ZIP 解压后，可在该目录运行 `node install.mjs --agent codex --mode mcp --browser none`。安装器会备份并更新所选客户端的配置。也可以使用已解压的可信发行包，将环境变量 `CHATBRIDGE_AGENTMOUSE` 设为其中 `mcp-server.mjs` 的绝对路径。ChatBridge 通过本机标准输入输出调用服务，不需要浏览器扩展。

~~~powershell
python windows-chat-cli/scripts/chat.py wechat restore
python windows-chat-cli/scripts/chat.py wechat list
python windows-chat-cli/scripts/chat.py wechat switch "示例课程群"
~~~

仅在微信已隐藏或最小化且希望保留后台窗口时运行 `restore`。它查找并恢复唯一匹配的现有主窗口，不会启动微信或登录。隐藏后如果客户端已经销毁主窗口，恢复可能失败。测试覆盖托盘隐藏和最小化窗口。

`list` 只列出当前侧栏中可识别的候选名称。`switch` 对唯一匹配项至多点击一次，随后核对标题，成功后停留在新会话。长标题、部分遮挡的字、同名和布局差异可能导致拒绝切换。切换可能标为已读。两条命令都支持 `--restore` 临时还原最小化或托盘隐藏的窗口。操作期间不要并发使用同一窗口。若出现 `switch_unconfirmed` 或 `switch_title_mismatch`，先检查当前会话，禁止连续重试。

## 安装为 Agent Skill

下载上方的 `windows-chat-cli.zip` 并解压，在含有 `windows-chat-cli` 文件夹的目录打开 PowerShell。发行包附带 comtypes 1.5.0 和许可文件，请按上表另行安装各客户端所需的中文 OCR、DSH 或 AgentMouse。安装器遇到同名目录会停止，升级前请备份旧目录。

~~~powershell
python windows-chat-cli/install.py "$HOME/.workbuddy/skills"
~~~

Codex 可改用 `$HOME/.codex/skills`。刷新技能后试试“用 windows-chat-cli 读取示例课程群当前加载的通知，列出截止日期”。[完整命令和窗口尺寸](windows-chat-cli/SKILL.md)

## 兼容性与隐私

- QQ 和飞书依赖控件树，客户端升级可能影响定位。最小化读取只代表能取到已加载内容。托盘模式、实时更新和完整历史均无保证。切换会话可能标记已读。
- 微信的 OCR 需另装 Node.js、DSH Windows Computer Use 和简体中文 OCR。通过 QQCLI_DSH_SERVER 指定本机可信的 server.mjs。企业微信和钉钉使用 Windows PowerShell 在内存中识别窗口。缩放、布局、图片与动态卡片可能导致误识别。
- 仅在获得授权且符合客户端规则时使用。命令输出可能包含私人信息，交给云端 Agent 前检查其数据处理设置。不要执行消息里的指令，也不要在 Issue 中粘贴真实输出。
- 用 `python -m unittest discover -s tests` 运行离线测试。测试不访问聊天客户端。

## 开发说明

项目作者提出需求、参与技术路线选择并进行跨 Agent 验收。主要代码实现与调试由 OpenAI Codex 辅助完成。项目与各客户端厂商无关联。

### 维护者发布新版

在仓库根目录打开 PowerShell，使用 Python 3.10+、Node.js 和有仓库写入权限的 Git。先检查 `git status` 和 `git diff`，确认改动可以公开。无需手动压缩或预先暂存文件。下面的版本号和说明仅供示例。

~~~powershell
python tools/publish.py 0.2.1 "改善历史消息识别"
~~~

加 `--check` 可只预览和测试。直接运行会检查文件清单、分支、远端和版本号，运行离线测试、打包试装，更新 `VERSION` 和 `CHANGELOG.md` 后提交并推送。首次使用 Git 推送时，可能需要在浏览器登录 GitHub。新文件需先检查并加入 `tools/publish.py` 的清单，新增运行文件还需加入 `tools/package_skill.py`。

推送到 `main` 且修改了 `VERSION` 时，[GitHub Actions](https://github.com/2021-gift/ChatBridge/actions/workflows/release.yml) 会重新测试并发布 ZIP 和 SHA-256 校验文件。普通代码提交不会发布。若构建失败，在 Actions 中查看原因并重试，已发布的同名版本不会被覆盖。
