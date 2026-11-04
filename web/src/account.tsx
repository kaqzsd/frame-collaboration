import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { api, setActor } from './api'
import type { Actor } from './types'
import { HomeLink } from './home-link'
import { siteLinks } from './site-routing'
import './projects.css'

export function AccountPage() {
  const [actor, identity] = useState<Actor | null>(null)
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const links = siteLinks(location.hostname)
  const signedIn = actor && actor.role !== 'guest'
  const update = (who: Actor) => { setActor(who); identity(who); setName(who.role === 'guest' ? '' : who.name) }
  useEffect(() => { void api<Actor>('/auth/guest', { method: 'POST' }).then(update).catch(e => setError(e.message)) }, [])
  async function submit(e: FormEvent) {
    e.preventDefault(); setError(''); setNotice('')
    if (signedIn && next !== confirm) { setError('两次输入的新密码不一致'); return }
    setBusy(true)
    try {
      const who = await api<Actor>(signedIn ? '/account' : '/auth/login', { method: 'POST', body: JSON.stringify(signedIn
        ? { username: name, current_password: password, new_password: next || null }
        : { username: name, password }) })
      update(who); setPassword(''); setNext(''); setConfirm('')
      setNotice(signedIn ? '账户已更新，其他旧登录已失效。新用户名和密码适用于这些子站。' : '登录成功，可以进入任一已获准的子站。')
    } catch (e) { setError(e instanceof Error ? e.message : '操作失败') }
    finally { setBusy(false) }
  }
  return <div className="pc pc-account-page"><header className="pc-topbar"><div className="site-heading"><HomeLink/><strong>统一账户</strong></div><span>{signedIn ? actor.name : '登录与账户设置'}</span></header>
    <main className="pc-account-main"><section className="pc-panel"><h1>{signedIn ? '账户设置' : '登录账户'}</h1><p className="pc-muted">生图与视频、胖东来代购、项目协作共用同一个账户。项目协作仍需邀请与使用批准。</p>
      {error && <p className="pc-error" role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
      <form className="pc-account-form" onSubmit={e => void submit(e)}><label>{signedIn ? '用户名' : '账户名'}<input autoComplete="username" required pattern={signedIn ? '[A-Za-z0-9_]{3,32}' : undefined} maxLength={signedIn ? 32 : 100} value={name} onChange={e => setName(e.target.value)}/></label>
        {signedIn && <small>3–32 位字母、数字或下划线，不区分大小写。</small>}
        <label>{signedIn ? '当前密码（验证本人）' : '密码'}<input required type="password" autoComplete="current-password" maxLength={512} value={password} onChange={e => setPassword(e.target.value)}/></label>
        {signedIn && <><label>新密码（不修改请留空）<input type="password" autoComplete="new-password" minLength={8} maxLength={128} value={next} onChange={e => setNext(e.target.value)}/></label><label>再次输入新密码<input type="password" autoComplete="new-password" required={!!next} value={confirm} onChange={e => setConfirm(e.target.value)}/></label></>}
        <button className="pc-primary" disabled={busy || !actor}>{busy ? '正在处理…' : signedIn ? '保存账户修改' : '登录'}</button>
      </form>
      {signedIn && <button className="pc-quiet" disabled={busy} onClick={() => { setBusy(true); void api('/auth/logout', { method: 'POST' }).then(() => api<Actor>('/auth/guest', { method: 'POST' })).then(who => { update(who); setNotice('已退出登录') }).catch(e => setError(e.message)).finally(() => setBusy(false)) }}>退出全部子站的当前登录</button>}
    </section><nav className="pc-account-links" aria-label="应用入口"><a href={links.ai}>生图与视频</a><a href={links.shopping}>胖东来代购</a><a href={links.projects}>项目协作</a></nav></main></div>
}
