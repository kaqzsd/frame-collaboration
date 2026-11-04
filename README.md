# 帧间 · 项目协作

协作子网站的独立源码仓库：像聊天一样提交文字、文件和修改意见，由获授权的电脑领取任务，再把回复和图片传回网页。

正式站：[projects.zuichenji.cn](https://projects.zuichenji.cn/)。Windows 安装包仍在独立的 [frame-studio-windows](https://github.com/kaqzsd/frame-studio-windows) 仓库发布。

## 现在包含什么

- 邀请注册、电脑接入、连接码、提供方授权和用户任务范围。
- 项目聊天、文件上传、选择模型和推理强度、进度与后续修改。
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
