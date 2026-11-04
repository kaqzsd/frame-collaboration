"""Loopback-only interactive preview. This file must never enter production releases."""
import secrets
import tempfile
from pathlib import Path

from argon2 import PasswordHasher
from fastapi.responses import HTMLResponse, RedirectResponse
import uvicorn

from remote_platform.app import COOKIE, create_app
from remote_platform.config import ROOT, Settings
from remote_platform.models import Account, Actor, LoginSession, now, uid
from remote_platform.project_models import Project, ProjectFile, ProjectMember, ProjectMessage
from remote_platform.service import digest


def main():
    with tempfile.TemporaryDirectory(prefix='projects-ui-preview-') as directory:
        settings = Settings(data_dir=Path(directory), origin='http://127.0.0.1:8780',
                            admin_password_hash=PasswordHasher().hash(secrets.token_urlsafe(32)),
                            worker_token='', project_worker_token='', web_dist=ROOT / 'web/dist', _env_file=None)
        app = create_app(settings)
        admin_id, member_id, project_id = uid(), uid(), uid()
        with app.state.db.write() as s:
            s.add_all([Actor(id=admin_id, name='admin', role='admin'),
                       Actor(id=member_id, name='小林（预览）', role='member')])
            s.flush()
            s.add(Account(user_id=member_id, username='preview_member',
                          password_hash=PasswordHasher().hash(secrets.token_urlsafe(32))))
            s.add(ProjectMember(user_id=member_id))
            brief = '制作一个自然摄影作品展示网站，包含作品分类、关于摄影师和联系入口。希望留白充足、使用温暖的浅色，手机上也方便浏览。'
            s.add(Project(id=project_id, user_id=member_id, title='山野之间 · 摄影作品集', kind='website',
                          brief=brief, status='review', version=1, idem_key=uid(), request_hash='preview'))
            s.add(Project(user_id=member_id, title='每周阅读整理工具', kind='tool', brief='整理每周收藏的文章，按主题分类，输出方便查阅的阅读清单。',
                          status='draft', idem_key=uid(), request_hash='preview'))
            s.flush()
            s.add_all([
                ProjectMessage(project_id=project_id, author='小林（预览）', kind='request', body=brief, created_at=now() - 3600),
                ProjectMessage(project_id=project_id, author='小林（预览）', kind='feedback', body='首页优先展示风景照片，联系入口放在底部。', created_at=now() - 2400),
                ProjectMessage(project_id=project_id, author='制作助手（演示）', kind='delivery', version=1,
                               body='这是用于检查界面的演示交付。你可以下载示例文件、提交反馈或确认验收，所有操作只影响本机临时数据。', created_at=now() - 600),
            ])
            file_id = uid()
            content = '项目协作界面预览\n这是演示附件，不是已完成的网站。\n'
            (settings.data_dir / 'project-files' / file_id).write_text(content)
            s.add(ProjectFile(id=file_id, project_id=project_id, name='摄影作品集-预览说明.txt', kind='output',
                              version=1, published=True, size=len(content.encode()), sha256=digest(content), idem_key=uid()))

        @app.get('/__preview__/{role}')
        def preview_role(role: str):
            if role not in {'member', 'admin'}:
                response = RedirectResponse('/projects', status_code=303)
                response.delete_cookie(COOKIE)
                return response
            token = secrets.token_urlsafe(32)
            with app.state.db.write() as s:
                s.add(LoginSession(token_hash=digest(token), user_id=admin_id if role == 'admin' else member_id,
                                   csrf=secrets.token_urlsafe(32), expires_at=now() + 86400))
            response = RedirectResponse('/projects?project=' + project_id, status_code=303)
            response.set_cookie(COOKIE, token, httponly=True, samesite='strict', max_age=86400)
            return response

        @app.get('/__preview__')
        def preview_home():
            return HTMLResponse('''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>项目协作 · 本机预览</title>
<body style="background:#f5f6f0;color:#304b34;font-family:system-ui;padding:65px 24px"><main style="max-width:680px;margin:auto">
<p style="font-size:11px;letter-spacing:3px;color:#8b9b78">FRAME STUDIO / PREVIEW</p><h1>项目协作 · 邀请制空间</h1>
<p style="line-height:2;color:#7b8b6c">这是本机交互预览，使用临时演示数据。你可以创建项目、生成邀请、提交反馈和验收；不会修改正式网站，也不会启动 Codex 或消耗模型额度。</p>
<div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:32px">
<a style="padding:13px 20px;background:#34583e;color:white;border-radius:9px;text-decoration:none" href="/__preview__/member">朋友视角 →</a>
<a style="padding:13px 20px;background:#e3ead8;color:#34583e;border-radius:9px;text-decoration:none" href="/__preview__/admin">管理员视角 →</a>
<a style="padding:13px 20px;border:1px solid #d2dcc5;color:#34583e;border-radius:9px;text-decoration:none" href="/__preview__/guest">邀请注册入口 →</a>
</div></main></body></html>''')

        print('Local preview: http://127.0.0.1:8780/__preview__', flush=True)
        uvicorn.run(app, host='127.0.0.1', port=8780, log_level='warning')


if __name__ == '__main__':
    main()
