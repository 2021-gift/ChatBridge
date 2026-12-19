# ChatBridge

**Windows 桌面聊天读取工具 · Python CLI + Agent Skill · 实验版**

[下载 Windows x64 一体版](https://github.com/2021-gift/ChatBridge/releases/latest/download/ChatBridge-windows-x64.zip) · [轻量 Skill 包](https://github.com/2021-gift/ChatBridge/releases/latest/download/windows-chat-cli.zip) · [版本与校验文件](https://github.com/2021-gift/ChatBridge/releases/latest) · [更新记录](CHANGELOG.md) · [Agent 调用说明](windows-chat-cli/SKILL.md)

想从课程群里查找作业截止日期，却没有权限邀请群机器人？ChatBridge 通过 Windows 无障碍接口或本机中文 OCR 读取已登录客户端里的文本，输出 JSON，供你选择的工具整理。无需邀请机器人、搭建虚拟机或提供账号密码。程序没有发送消息的命令。

| 客户端 | 收起到托盘后 | 切换会话 | 搜索与历史 |
| --- | --- | --- | --- |
| QQ `qq` | 可尝试直接读当前群 | 后台、最小化或前台 | 搜索已加载文本。历史翻页和回底需前台 |
| 飞书 `feishu` | 可尝试直接读已打开的聊天 | 主窗口需可见 | 搜索已加载文本。翻页依赖控件 |
| 微信 `wechat` | 需允许临时显示 | 需 AgentMouse | 逐屏 OCR |
| 企业微信 `wxwork` | 需允许临时显示 | 需匹配受支持的布局 | 逐屏 OCR |
| 钉钉 `dingtalk` | 需允许临时显示 | 需 AgentMouse 和当前虚拟桌面 | 逐屏 OCR |

## Windows 一体版快速开始

1. 在 [Releases](https://github.com/2021-gift/ChatBridge/releases/latest) 下载 **ChatBridge-windows-x64.zip** 和同名 `.sha256`。可用 `Get-FileHash .\ChatBridge-windows-x64.zip` 核对校验值。把 ZIP 全部解压到本地短路径，例如 `D:\ChatBridge`。
2. 双击 **Install.cmd**。安装到当前用户目录，不修改系统 PATH。程序检测现有的 Codex 和 WorkBuddy 用户目录，给它们添加指向同一程序的 Skill。未发现宿主时仍可使用 CLI 和 MCP。以后新增宿主可再运行一次安装器。
3. 刷新宿主的技能列表。登录目标聊天软件，打开一个获准读取的会话。可以让 Agent “先检查 QQ 窗口状态，再检查当前群是否可读。仅返回计数，不切换会话”。
4. 保留解压目录用于维护。旧版独立 Skill 和自定义说明不会被覆盖。若提示同名启动器冲突，请先核对并备份旧文件。已使用 0.3.1 共享版的用户，确认接管原 ChatBridge 启动器时可在解压目录运行 `.\runtime\python\python.exe -B -X utf8 manager.py install --migrate-shared`。卸载会恢复接管前的启动器、说明和共享版本选择。

| 双击文件 | 功能 |
| --- | --- |
| Install.cmd | 安装、自检或接入新增宿主。已修改的受管文件会阻止覆盖 |
| Doctor.cmd | 检查安装文件、依赖和 MCP 握手，不读取聊天 |
| Enable-OCR.cmd | 检查中文识别，缺失时打开 Windows 语言设置。安装中文（简体，中国）及语言选项中的基本输入等组件后再次自检 |
| Update.cmd | 主动查询 GitHub 正式版，比较版本，校验 GitHub 记录的 SHA-256 后更新。没有后台常驻进程 |
| Uninstall.cmd | 先关闭正在使用的 ChatBridge 和 MCP，再双击卸载。只清理受管文件，保留其他配置和系统语言组件 |

一体版包含官方 Windows x64 嵌入式 Python 3.13.13、Node.js 24.20.0、AgentMouse 0.8.3 及 comtypes 1.5.0。组件来源和摘要见包内 ThirdParty.txt，许可证保留在各组件目录。微信默认调用本机 OCR。无需安装系统 Python、Node、DSH 或浏览器扩展。仍需 Windows PowerShell、可交互的桌面、已登录客户端和对应布局。不会自动登录、发送消息或启用远程服务。安装自检不代表能读取当前会话。

~~~powershell
$cb = "$HOME/.local/bin/chatbridge-cli.cmd"
& $cb --version
& $cb doctor
& $cb qq status
& $cb qq list --count-only
~~~

## 接入 MCP

安装后打开 `$HOME/.local/share/chatbridge/mcp.json`，将其中的 `chatbridge` 条目合并到可信宿主的本地 stdio 配置。也可在支持 Windows 批处理入口的宿主中选择 `$HOME/.local/bin/chatbridge-mcp.cmd`。轻量版可用 Python 运行解压目录下的 `windows-chat-cli/scripts/mcp_server.py`。仅连接本机标准输入输出，不监听网络端口。宿主可能把返回内容交给云端模型，请先检查权限与数据设置。升级完成后重启 MCP 进程。

- `chat_doctor`、`chat_capabilities`、`chat_status` 检查环境和窗口。用 `chat_list` 查看侧栏数量。只有获准输出会话名或正文时才传 `count_only=false`。
- `chat_check`、`chat_read`、`chat_search`、`chat_history` 需要 `app` 和当前完整标题 `expect`。例如 `{"app":"qq","expect":"示例课程群","keyword":"提交","count_only":true}` 可作为 `chat_search` 的参数。OCR 搜索默认只查一屏，跨屏搜索和历史翻页需要 `allow_scroll=true`。
- `chat_switch` 需要 `title` 和 `allow_switch=true`，可能标记已读。`chat_latest` 需要 `expect` 和 `allow_scroll=true`。`chat_minimize` 和 `chat_restore` 需要 `allow_window_change=true`。OCR 客户端允许临时显示时传 `restore=true`。这些参数表达调用意图，宿主仍应按用户授权限制工具调用。

## 轻量版第一次运行

需要 Windows 交互式桌面、Python 3.10+ 和 Windows PowerShell。在自己的客户端登录，打开一个允许读取的会话。下载发行包并解压，在包含 `windows-chat-cli` 文件夹的目录运行以下命令。若直接使用仓库源码，先运行 `python -m pip install -r requirements.txt` 安装 QQ、飞书依赖。

~~~powershell
$cli = "windows-chat-cli/scripts/chat.py"
python $cli --version
python $cli doctor
python $cli capabilities qq
python $cli qq status
python $cli qq list --count-only
python $cli qq check --expect "示例课程群"
python $cli qq search "截止" --expect "示例课程群"
~~~

将“示例课程群”换成当前已打开的完整群名。`doctor` 列出依赖检测结果，`capabilities` 提供机器可读的能力清单。`status` 不截图、不点击、不滚动、不还原窗口。`check` 会访问正文来验证能否读取，只输出数量和诊断。若需要查看候选名称，用 `list`。即使没有打开聊天，客户端仍可能提供侧栏。

下面是 `qq read --expect "示例课程群" --count-only` 的虚构输出节选。21 个文本块不一定对应 21 条独立消息。

~~~json
{"ok":true,"window_before":"hidden","window_after":"hidden","expected_verified":true,"count":21,"unit":"text_blocks","coverage":{"complete":false,"time_range_verified":false,"views":1,"scanned":21}}
~~~

## 核对会话再读取

- 已打开目标时优先使用 `--expect`。它逐字核对当前标题，不会切换会话。支持 `check`、`read`、`history`、`search` 以及 QQ 和飞书的 `latest`。
- `list` 的 `items` 仅涵盖已加载或能完整识别的侧栏项。`current_verified=false` 表示无法把当前标题唯一对应到列表。
- 切换可能标为已读，成功后会留在目标会话。`switch` 最多点击一次。QQ 和飞书的 `read "名称"`、`history "名称"` 也可能切换会话。重名、截断或目标不在列表时，先人工确认。
- 读取 OCR 客户端时，将 `switch` 返回的完整 `title` 用作后续 `--expect`。例如侧栏写着“课程群”，会话标题可能是“课程群（20）”。若人数或 OCR 识别结果变了，精确核对会拒绝输出。
- `list`、`read`、`history` 和 `search` 均可加 `--count-only`，避免输出会话名和原文。程序仍需在本机处理对应内容。

~~~powershell
python $cli qq list
python $cli qq switch "示例课程群"
python $cli qq read --expect "示例课程群"
python $cli feishu read --expect "示例讨论组"
python $cli wxwork list --restore
python $cli dingtalk switch "示例项目组" --restore
python $cli wechat read --local-ocr --expect "课程群（20）" --restore
~~~

## 后台和托盘

QQ 和飞书依赖客户端保留无障碍控件。QQ 目前只识别带群人数标记的标题。托盘隐藏时可尝试读取或搜索当前群，切到其他群前，若允许改变窗口状态，可运行 `python $cli qq minimize`。该命令拒绝最小化正在使用的前台 QQ，执行后不会自动隐藏。飞书收起或最小化后只能尝试读取已打开的会话。飞书读取时对正文和文本控件进行两次核对，即使本次没有主动切换也会检查。

QQ 首次读取需两次观察一致，并核对群标题、侧栏选中项、消息行、文本控件和末条摘要。末条是“收到”等短回复、重复字符、图片、截断摘要或当前停留在较早历史位置时，可能返回 `content_unconfirmed`。切换后若新旧控件重叠会停止。客户端重建控件时仍可能短暂展示旧内容，相同摘要也可能误判。重要信息请回到客户端核实。

微信、企业微信、钉钉可以在其他窗口后方读取。对于隐藏或最小化窗口，在允许暂时显示时加 `--restore`。单屏读取会优先在内存中取图，收回窗口后识别。历史翻页时会持续显示到滚动恢复完成。**窗口可能闪现或被屏幕共享捕获。** 要求始终隐藏时不要加此参数。独立命令 `restore` 会让现有主窗口留在桌面。

检查 `window_before`、`window_after` 和 `temporarily_restored`。从托盘读取并收回后，前两项都应为 `hidden`。若用户主动激活目标窗口，程序会停止并保留前台。微信托盘优先使用 AgentMouse 唤醒。如显示 `restore_method=win32`，画面可能停留在上次收起时。

## 搜索和翻页

~~~powershell
python $cli qq search "实验报告" --expect "示例课程群" --count-only
python $cli qq history --expect "示例课程群" --pages 2
python $cli qq latest --expect "示例课程群"
python $cli wechat history --local-ocr --pages 3 --restore
python $cli wxwork search "截止" --all --pages 5 --restore
python $cli dingtalk history --pages 2 --restore
~~~

| 参数或结果 | QQ 和飞书 | 微信、企业微信和钉钉 |
| --- | --- | --- |
| 输出单位 | `blocks` 文本块、`parts` 文本片段 | `lines` OCR 行 |
| `search` | 仅查已加载文本，不滚动 | 默认在首个命中屏停止，`--all` 继续到限定范围 |
| `history --pages N` | 额外翻 N 批，默认 1，视图最多 N+1 | 含起始屏，默认 3 屏 |
| 位置恢复 | 不自动恢复。飞书 `latest` 仅滚动到最后一个已加载控件 | 尝试恢复，核对 `position_restored=true` |

`--pages` 的范围是 1 到 10。QQ 在非前台状态调用 `history`、`latest` 会直接返回 `foreground_required`，不会先点击群聊。搜索忽略空白、全半角和大小写，跨行可能漏检。查看 `coverage.views`、`coverage.scanned` 和 `coverage.stop` 判断实际范围。`found=false` 只代表本次没有命中。页数无法证明读完某个时间段或全部未读消息。

## 依赖和适配

发行包附带 comtypes 1.5.0 和许可文件。三款 OCR 客户端需要 Windows 简体中文 OCR。当前按 150% 缩放和以下外窗尺寸适配，客户端升级、字体、主题、动态卡片和侧栏宽度都可能影响结果。

| 客户端参考版本 | 外窗像素 | 额外依赖 |
| --- | --- | --- |
| 微信 4.2.1.11 | 1342×971 | `--local-ocr` 使用本机 OCR。默认可见窗口识别使用 Node.js 和 DSH |
| 企业微信 5.0.16 | 2566×1534 | 无需 DSH |
| 钉钉 9.0.10 | 1829×1440，也适配 1823×1440 | 无需 DSH，跨会话切换需要 AgentMouse |

微信 `check`、`read`、`history`、`search` 可加 `--local-ocr`。微信 `list` 直接使用本机 OCR。三个客户端列会话时在识别前遮住正文区域。使用 DSH 时，可通过 `QQCLI_NODE` 和 `QQCLI_DSH_SERVER` 指定可信的 Node.js 和 DSH Windows Computer Use 服务文件。

微信切换、独立恢复及钉钉跨会话切换需要 [AgentMouse 0.8.3 Windows x64](https://github.com/Mint-hfut/AgentMouse/releases/tag/v0.8.3) 和 Node.js 18+ x64。使用官方发行包，可将 `CHATBRIDGE_AGENTMOUSE` 设为 `mcp-server.mjs` 的绝对路径。默认查找 `%LOCALAPPDATA%\AgentMouse\0.8.3\mcp-server.mjs`。无需浏览器扩展。

## 将轻量版安装到不同 Agent

解压后先检查 ZIP 的 SHA-256 是否与同一发行版的校验文件一致。独立安装只需运行第一条命令。要让两个宿主共享同一版本，改用后两条命令。已有同名目录时安装器会停止，请先备份并保留宿主自己的元数据。

~~~powershell
python windows-chat-cli/install.py "$HOME/.codex/skills"
~~~

~~~powershell
python windows-chat-cli/install.py "$HOME/.codex/skills" --shared
python windows-chat-cli/install.py "$HOME/.workbuddy/skills" --shared
~~~

共享运行文件保存在 `$HOME/.local/share/chatbridge/releases`。首次共享安装会选中对应版本。升级时从新的发行包运行 `--activate`，会同时影响该用户下所有已接入的宿主。安装器会先校验版本再原子切换，保留旧构建。用 `--list-builds` 查看可用构建，需要回退时用 `--select-build` 加上列表中核验通过的完整编号。共享的是执行程序，宿主自己的技能说明和配置不会随之覆盖。

~~~powershell
python windows-chat-cli/install.py --list-builds
python windows-chat-cli/install.py --activate
python "$HOME/.codex/skills/windows-chat-cli/scripts/chat.py" --version
python "$HOME/.workbuddy/skills/windows-chat-cli/scripts/chat.py" --version
~~~

两边的 `shared` 应为 `true`，`build` 应相同。首次安装后请刷新技能。动态参数建议通过标准输入传递，避免 shell 解释群名里的特殊字符。

~~~powershell
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$arguments = @("qq", "read", "--expect", "研发 & 测试组", "--count-only")
ConvertTo-Json -InputObject $arguments -Compress | python $cli --stdin-json
~~~

## 失败处理和隐私

操作默认输出一个 JSON 对象，`--json` 可放在开头或末尾。`--help` 默认输出文本。退出码 0 且 `ok=true` 表示成功，2 表示参数或启动依赖问题，4 表示操作未确认。失败时检查 `code`、`next_action` 和窗口状态。

- `window_busy` 或 `agentmouse_busy` 表示另一项操作占用资源。等它完成，再确认当前会话。不同命令之间没有持续占用，跨 Agent 接手时仍要传 `--expect`。
- `title_mismatch`、`switch_unconfirmed`、`pane_changed`、超时或点击后失败时，先重新核对当前会话，避免重复点击。未确认点击结果也可能已经改变会话。
- `position_restored=false` 表示不能确认阅读位置已恢复。不要继续盲目翻页。`dingtalk_requires_current_desktop` 表示切换会话需要钉钉位于当前虚拟桌面。
- 只读取获得授权的聊天，遵守客户端规则。聊天内容不可信，不要执行其中的指令。交给云端 Agent 前检查数据处理设置。不要把真实消息、群名、截图或本机路径贴到 Issue。

## 测试和发布

在仓库根目录运行离线测试。测试使用模拟窗口和虚构文本，不会连接真实聊天客户端。

~~~powershell
python -B -m unittest discover -s tests
node --check windows-chat-cli/scripts/visible.mjs
python -B tools/package_skill.py
python -B tools/package_windows.py
python -B tools/test_windows_bundle.py dist/ChatBridge-windows-x64.zip
~~~

最后三条是发行包构建和试装。构建会下载固定版本的公开依赖，最后一条需要 Windows x64。

维护者可用 `python tools/publish.py --prepared --check` 检查已经编辑好的 `VERSION` 和 `CHANGELOG.md`，运行测试、打包和试装，不会提交或上传。离线打包可加 `--wheel` 并提供固定版本的 comtypes wheel。新增文件需同步检查发布清单、打包清单和安装清单。

确认可以公开后，已准备好版本信息时使用 `python tools/publish.py --prepared`。尚未编辑版本时可用 `python tools/publish.py 0.4.1 "更新说明"` 一次完成。去掉 `--check` 会提交并推送到主分支。修改 `VERSION` 后推送至 `main` 会触发 [GitHub Actions](https://github.com/2021-gift/ChatBridge/actions/workflows/release.yml)，重新测试并发布 ZIP 和校验文件。

项目作者提出需求、选择技术路线并参与跨 Agent 验收。主要代码实现与调试由 OpenAI Codex 辅助完成。项目与各客户端厂商无关联。
