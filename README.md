# 帧间 · 项目协作

协作子网站的独立源码仓库：像聊天一样提交文字、文件和修改意见，可由网站后端直接调用 Sub2API 回复，也可交给已授权的制作电脑。

正式站：[projects.zuichenji.cn](https://projects.zuichenji.cn/)。Windows 安装包仍在独立的 [frame-studio-windows](https://github.com/kaqzsd/frame-studio-windows) 仓库发布。

## 现在包含什么

- 邀请注册、电脑接入、连接码、提供方授权和用户任务范围。
- 项目聊天、文件上传、选择模型和推理强度、进度与后续修改。
- 项目所有者可在项目设置中删除自己的项目。确认后，网站会一并删除对话、附件和交付文件。
- 图片直接预览、单张原图下载；聊天不再展示自动项目成果 ZIP。
- 账户名和密码修改；普通用户及管理员的对话访问边界。
- Windows 中文连接助手源码及执行端协议、模拟测试。

**这是独立的代码仓库和前端开发入口，正式环境后端仍与主站共用账号、数据库和服务。** 为了让本地测试与线上一致，`remote_platform/` 保留了所需共享后端及完整迁移链，其中包含视频/代购模块的兼容代码；这些模块的页面、素材、生产数据和运维环境没有导入。不要把本仓库的整个前端构建目录直接覆盖主站。

账号之间的访问控制不等于对服务器运营者进行端到端加密；本项目没有声称数据库持有者无法读取明文。执行电脑上的任务权限和订阅能力取决于执行端配置及服务商规则，本仓库不保证任何账号都具备全部模型或图片功能。

## 本地运行

需要 Python 3.12+、Node.js 22.18+（或 Node.js 24）和 Git。

```bash
git clone https://github.com/kaqzsd/frame-collaboration.git
cd frame-collaboration
python3.12 -m venv .venv
# macOS / Linux
source .venv/bin/activate
# Windows PowerShell 则运行：.venv\Scripts\Activate.ps1
python -m pip install -e '.[test]'
cd web
npm ci
npm run build
cd ..
python -m remote_platform.bootstrap --development
python -m uvicorn remote_platform.app:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```

Windows 可用 `py -3.12 -m venv .venv` 替代创建环境命令。打开 <http://127.0.0.1:8000/projects>。独立开发入口 `/` 也显示协作页面。本地随机管理员密码写在 `runtime/administrator.txt`，不要提交该文件。初始化只生成本地凭据，不连接正式站或调用模型。

改前端时，可在另一个已激活环境的终端运行 `cd web && npm run dev`，然后打开 <http://127.0.0.1:5173/projects>；API 转发到本机 8000 端口。

如只想看演示界面，在完成前端构建后运行 `python -m tools.preview_projects`，打开 <http://127.0.0.1:8780/__preview__>。演示使用临时数据和本机登录入口，**只能监听本机，不能发布到公网**。

## 网站后端直接调用 Sub2API

在网站服务进程的私有运行环境注入以下配置，重启网站服务。数据库启动时会执行 0012 增量迁移，既有项目继续使用原来的制作电脑。

| 环境变量 | 用途 |
| --- | --- |
| `PLATFORM_SUB2API_API_KEY` | 已有 Sub2API 凭据，由服务端的私有环境文件或秘密管理器提供 |
| `PLATFORM_SUB2API_MODEL` | 使用当前凭据在网关 `/v1/models` 清单中核对的文本模型 |
| `PLATFORM_SUB2API_ALLOW_MEMBERS` | 默认 false，仅管理员可用。设为 true 可把站点网关开放给已获准进入项目协作的成员 |

有直连权限的用户登录协作网站，点「新建项目」，选择「Sub2API 直连」，再在项目内发送消息。服务端向 `https://sub2api.zuichenji.cn/v1/responses` 发起请求，凭据保存在服务端。项目聊天会保存回复和模型名，后续消息会带上同一项目的对话历史。网关故障时，用户可以在项目中查看失败状态并重试。

直连支持文字和 UTF-8 文本附件，每个附件上限 64 KiB，对话历史与附件合计 256 KiB。可用于对话、代码和资料分析。需要操作本机文件、运行命令或使用本地 Codex 工具时可选择制作电脑。

## 在 macOS 上用 Sub2API 领取一个网站任务

先在协作网站把测试项目授权给这台制作电脑，并将任务加入队列。在已激活的 Python 环境中，从仓库根目录运行下例，把凭据文件路径和项目 ID 换成实际值。`--token-file` 指向网站签发给这台电脑的执行凭据。工作器还会检查本机 Codex 已有的 ChatGPT 登录状态和有效期。

网关密钥由工作器进程的 `SUB2API_API_KEY` 环境变量提供。若启动环境尚未注入密钥，以下 macOS 默认 zsh 命令会提示隐藏输入。子 shell 退出后，此次输入的密钥随之释放。

```zsh
(
  if [[ -z "${SUB2API_API_KEY:-}" ]]; then
    read -rs 'SUB2API_API_KEY?Sub2API 密钥（隐藏输入）: '
    print
  fi
  export SUB2API_API_KEY
  python -m project_worker \
    --site https://projects.zuichenji.cn \
    --token-file '/实际路径/制作电脑凭据文件' \
    --root "$HOME/Library/Application Support/frame-collaboration/worker" \
    --project-id '实际测试项目ID' \
    --sub2api-model gpt-6.1-sol
)
```

默认轮询一次，最多执行一项任务。`--sub2api-model` 指定网站未选模型时的默认值。若网站已选模型，工作器使用网站选择，并用当前密钥的在线模型清单核对。此部署的 API 根地址为 `https://sub2api.zuichenji.cn/v1`，可用模型取自该地址下的 `/models`。模型清单随密钥分组和网关配置变化。

工作器为每项任务通过本地 Codex app-server 指定 Sub2API 提供方，按原协议领取任务、上报状态并回传成果。继续同一项目时，使用同一制作电脑和 `--root`，工作器会用该项目保存的明确会话 ID 续跑。默认隔离模式给任务分配独立工作目录与 Codex 配置，个人登录、skills 和 MCP 保持各自在原有环境中的使用范围。

## 朋友如何修改

1. Fork 本公开仓库，在自己的仓库创建分支。
2. 修改页面或功能，运行下面的检查。
3. 向本仓库提交 Pull Request，写明需求、改动和测试结果。
4. 站主把 PR 链接和需求交给维护者（Codex）审核、合并并发布到网站。

**合并代码不会自动发布网站。** CI 只检查代码，没有服务器密码、SSH 密钥或部署权限。无需朋友访问站主电脑、生产数据库或 ChatGPT 登录信息。

```bash
python -m pytest -q
cd web
npm run build
```

测试默认使用临时数据库和模拟执行器，不调用真实模型。真实 Windows GUI、订阅登录、网络和模型能力需要另行真机验收。

## 改哪里

| 目录 | 用途 |
| --- | --- |
| `web/src/projects.tsx`、`projects.css` | 聊天、图片与项目页面 |
| `web/src/project-computers.tsx` | 电脑接入、安装向导、邀请和授权 |
| `web/src/account.tsx` | 账户设置 |
| `remote_platform/projects.py`、`project_hosts.py`、`project_files.py` | 任务、设备、图片下载 API |
| `project_worker/`、`distribution/windows/` | Windows 连接与执行端源码 |
| `tests/` | 协作、权限、执行端及账号测试 |
| `integration/source-map.json` | 与原网站源码的逐文件对应关系和导入基线 |

发布流程见 [同步到正式站](docs/SYNC-TO-PRODUCTION.md)，贡献要求见 [CONTRIBUTING.md](CONTRIBUTING.md)。当前初始版本包含 2026-11-04 已上线的图片预览功能。

公开仓库方便查看与 Fork；尚未选择开源授权许可证。第三方组件按各自许可证使用，见 `THIRD-PARTY-NOTICES.txt`。
