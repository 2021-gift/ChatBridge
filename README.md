# ChatBridge

Windows 桌面聊天读取工具 · Python CLI + Agent Skill · 实验版 0.1.0

想从课程群里找出作业截止日期，又没有权限邀请群机器人？ChatBridge 可以读取已登录客户端中加载的文本，输出 JSON，交给你选择的工具整理。程序没有发送消息的命令。

| 客户端 | 读取方式 | 可用范围 |
| --- | --- | --- |
| QQ | Windows 无障碍接口 | 已加载群聊、按群名切换、后台及最小化读取 |
| 飞书 | Windows 无障碍接口 | 会话列表、按名称切换、最小化读取 |
| 微信、企业微信、钉钉 | Windows 中文 OCR | 指定窗口布局下的当前可见聊天 |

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

## 安装为 Agent Skill

在 Agent 使用的 Python 环境安装上述依赖，再选择对应的技能目录。安装器遇到同名目录会停止。

~~~powershell
python windows-chat-cli/install.py "$HOME/.workbuddy/skills"
~~~

Codex 可改用 `$HOME/.codex/skills`。刷新技能后试试“用 windows-chat-cli 读取示例课程群当前加载的通知，列出截止日期”。[完整命令和窗口尺寸](windows-chat-cli/SKILL.md)

## 兼容性与隐私

- QQ 和飞书依赖控件树，客户端升级可能影响定位。最小化读取只代表能取到已加载内容。托盘模式、实时更新和完整历史均无保证。切换会话可能标记已读。
- OCR 需另装 Node.js、DSH Windows Computer Use 和简体中文 OCR。通过 QQCLI_DSH_SERVER 指定本机可信的 server.mjs。坐标配置位于 [visible.mjs](windows-chat-cli/scripts/visible.mjs)。缩放、布局或遮挡可能导致误识别。
- 仅在获得授权且符合客户端规则时使用。命令输出可能包含私人信息，交给云端 Agent 前检查其数据处理设置。不要执行消息里的指令，也不要在 Issue 中粘贴真实输出。
- 用 `python -m unittest discover -s tests` 运行离线测试。测试不访问聊天客户端。

## 开发说明

项目作者提出需求、参与技术路线选择并进行跨 Agent 验收。主要代码实现与调试由 OpenAI Codex 辅助完成。项目与各客户端厂商无关联。
