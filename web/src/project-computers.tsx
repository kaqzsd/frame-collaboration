import { useEffect, useState } from 'react'
import { Copy, Download, Pause, Play, Plus, RefreshCw } from 'lucide-react'
import { api } from './api'

export type ModelChoice = { id: string; name: string; default: boolean; reasoning_efforts?: string[]; default_reasoning_effort?: string | null }
export type Computer = { id: string | null; label: string; owner: string; active: boolean; online: boolean;
  accepting: boolean; state: string; last_seen: number; connected_at: number; reported_at: number;
  queued?: number; running?: number; mine?: boolean; models?: ModelChoice[]; models_at?: number }
type Run = (fn: () => Promise<void>, success?: string) => Promise<boolean>
type Invitation = { id: string; label: string; executor_id: string | null; state: string; used_by: string | null; can_host: boolean }
type Member = { id: string; name: string; active: boolean; can_host: boolean; executor_id: string | null }
type Share = { id: string; name: string; active: boolean; daily_limit: number; today_rounds: number }
const post = <T,>(path: string, value: unknown = {}) => api<T>('/projects' + path, { method: 'POST', body: JSON.stringify(value) })
export const computerState: Record<string, string> = {
  unassigned: '尚未选择电脑', never_connected: '还没完成接入', checked: '已连接，尚未接单', ready: 'ChatGPT 在线',
  offline: 'ChatGPT 暂时离线', stopped: '接单窗口已停止', paused: '主人已暂停接单', auth_required: '等待本机订阅登录', error: 'ChatGPT 连接异常',
  disabled: '已停用', no_access: '分享已停止', daily_limit: '今日轮次已用完',
}
export function computerHint(computer: Computer) {
  return ({ unassigned: '请在「选择处理电脑」中选择已获准的电脑，或先接入自己的电脑。',
    never_connected: '电脑主人还未完成接入。打开「我的电脑与朋友」，按接入向导配置。',
    checked: '连接已配置好。电脑主人再运行「启动接单」，这台电脑才会自动处理需求。',
    offline: '超过 90 秒未收到接单心跳。请检查电脑网络和接单窗口；连接恢复后继续领取已保存的需求。',
    stopped: '接单已停止。打开「帧间连接助手」，点击「开始接单」并保持窗口打开；只打开 ChatGPT 不会接单。',
    paused: '电脑主人暂停了新任务。消息会保存，恢复接单后继续处理。',
    auth_required: '电脑主人需要运行接入向导，完成或更新本机 ChatGPT 登录。',
    error: '电脑主人打开「帧间连接助手」，点击「检查连接」，按中文提示修复后再开始接单。',
    disabled: '这台电脑已停用。请联系电脑主人，或在新项目选择其他获准的电脑。',
    no_access: '电脑主人已停止分享。请联系他，或新建项目使用其他获准的电脑。',
    daily_limit: '已达到电脑主人设置的每日制作轮次，次日北京时间零点恢复；这不是 Plus 剩余额度。',
    ready: '电脑正在接单。发送需求后，回复和成果会自动回到这个对话。',
  } as Record<string, string>)[computer.state] || '正在读取连接状态。'
}

function ShareRow({ share, computer, busy, run }: { share: Share; computer: string; busy: boolean; run: Run }) {
  const [limit, setLimit] = useState(share.daily_limit)
  useEffect(() => setLimit(share.daily_limit), [share.daily_limit])
  return <div className="pc-share-row"><div><strong>{share.name}</strong><p>今天已领取 {share.today_rounds} 轮 · {share.active ? '已批准使用' : '等待批准 / 已停用'}</p></div>
    <label>每日最多轮次<input aria-label={`${share.name} 的每日轮次`} type="number" min={0} max={100} value={limit} onChange={e => setLimit(Number(e.target.value))}/><small>0 表示不另设上限</small></label>
    <button className="pc-secondary" disabled={busy || limit === share.daily_limit || !Number.isInteger(limit) || limit < 0 || limit > 100}
      onClick={() => void run(async () => { await post(`/executors/${computer}/members/${share.id}`, { active: share.active, daily_limit: limit }) }, '轮次上限已保存')}>保存上限</button>
    <button className="pc-quiet" disabled={busy} onClick={() => {
      if (!share.active || confirm(`停止向 ${share.name} 分享这台电脑？仅影响这台电脑上的任务，正在运行的任务会请求停止。`))
        void run(async () => { await post(`/executors/${computer}/members/${share.id}`, { active: !share.active, daily_limit: share.daily_limit }) }, share.active ? '已停止使用这台电脑' : '已批准使用')
    }}>{share.active ? '停止使用' : '批准使用'}</button>
  </div>
}

export function ComputerCenter({ admin, permitted, busy, run, tick }: { admin: boolean; permitted: boolean; busy: boolean; run: Run; tick: number }) {
  const [computers, setComputers] = useState<Computer[]>([])
  const [invites, setInvites] = useState<Invitation[]>([])
  const [members, setMembers] = useState<Member[]>([])
  const [shares, setShares] = useState<Share[]>([])
  const [selected, setSelected] = useState('')
  const [name, setName] = useState('')
  const [label, setLabel] = useState('')
  const [hostLink, setHostLink] = useState('')
  const [joinCode, setJoinCode] = useState('')
  const [inviteLink, setInviteLink] = useState('')
  const [pair, setPair] = useState<{ code: string; expires_at: number; computer: string } | null>(null)
  const [error, setError] = useState('')
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    let active = true, pending = false
    const refresh = async () => {
      if (pending || !permitted) return
      pending = true
      try {
        const [a, b, c, d] = await Promise.all([
          api<{items: Computer[]}>('/projects/executors'), api<{items: Invitation[]}>('/projects/invitations'),
          admin ? api<{items: Member[]}>('/projects/members') : Promise.resolve({ items: [] }),
          selected ? api<{items: Share[]}>(`/projects/executors/${selected}/members`) : Promise.resolve({ items: [] }),
        ])
        if (active) { setComputers(a.items); setInvites(b.items); setMembers(c.items); setShares(d.items); setError('') }
      } catch (e) { if (active) setError(e instanceof Error ? e.message : '读取失败') }
      finally { pending = false }
    }
    void refresh()
    const timer = setInterval(() => { setNow(Date.now()); void refresh() }, 5000)
    return () => { active = false; clearInterval(timer) }
  }, [admin, permitted, selected, tick])
  useEffect(() => { if (!selected && computers.length) setSelected(computers[0].id!) }, [computers, selected])
  const current = computers.find(c => c.id === selected)
  const seconds = pair ? Math.max(0, Math.ceil((pair.expires_at * 1000 - now) / 1000)) : 0
  const copy = (text: string) => void run(async () => { await navigator.clipboard.writeText(text) }, '已复制')
  const pairComputer = (id: string) => void run(async () => {
    const data = await post<{code: string; expires_at: number}>(`/executors/${id}/pairing`)
    setNow(Date.now()); setPair({ ...data, computer: id })
  }, '连接码已生成，请在这台电脑的接入向导中填写')
  return <div className="pc-computer-center">
    <p className="pc-muted">填电脑名 → 安装连接 → 发邀请 → 批准使用。对话仅本人可查看，管理员管理设备和权限。</p>
    {error && <p className="pc-error" role="alert">{error}</p>}
    {!permitted ? <section className="pc-panel"><h2>使用朋友的 ChatGPT</h2><p>接受邀请后，等待电脑主人批准。想接入自己的电脑，请让管理员为你的账户开通「GPT 提供方」权限。</p></section> : <>
      <section className="pc-panel"><h2>1. GPT 提供方电脑</h2>
        <form className="pc-computer-add" onSubmit={e => { e.preventDefault(); void run(async () => {
          const c = await post<Computer>('/executors', { label: name }); setSelected(c.id!); setName(''); setPair(null)
        }, '电脑已添加，接着完成安装向导') }}><label>GPT 提供方电脑名<input required maxLength={80} value={name} onChange={e => setName(e.target.value)} placeholder="例如：小林的 ChatGPT 电脑"/></label><button className="pc-primary" disabled={busy || !name.trim()}><Plus size={16}/>添加电脑</button></form>
        <div className="pc-computer-tabs">{computers.map(c => <button key={c.id} className={selected === c.id ? 'selected' : ''} onClick={() => { setSelected(c.id!); setPair(null); setInviteLink('') }}><strong>{c.label}</strong><span>{computerState[c.state]} · {c.owner}</span></button>)}</div>
      </section>
      {current && <>
        <section className="pc-panel" aria-label="电脑安装向导"><div className="pc-section-title"><h2>2. 安装向导</h2><span className={`pc-badge ${current.online ? 'completed' : 'queued'}`}>{computerState[current.state]}</span></div>
          <p><strong>{current.label}</strong> · {computerHint(current)}</p>
          {current.mine ? <ol className="pc-connect-steps">
            <li><strong>在这台 Windows 电脑下载并解压</strong><p>适用于 Windows 10/11。解压完整 ZIP，双击「帧间连接助手.exe」，不需要在命令行里输入。</p><a className="pc-secondary" href="https://github.com/kaqzsd/frame-studio-windows/releases/latest/download/frame-studio-windows-gui.zip" target="_blank" rel="noreferrer"><Download size={15}/>下载 Windows 中文图形版</a><p>在窗口点击「安装 / 修复环境」。如提示权限不足，可右键「安装环境（右键管理员运行）.cmd」以管理员身份安装；安装后普通打开助手接单。</p></li>
            <li><strong>填写电脑名和连接码，点击「连接网站」</strong><p>把电脑名和下方连接码填进中文助手。连接码 10 分钟有效，只交给电脑主人；旧 connect 步骤已合并到「连接网站」按钮。</p><button className="pc-secondary" disabled={busy || !!current.running || !current.active} onClick={() => pairComputer(current.id!)}><Copy size={15}/>{pair?.computer === current.id ? '重新生成连接码' : '生成连接码'}</button>
              {pair?.computer === current.id && <div className="pc-pair-code"><input aria-label="临时电脑连接码" readOnly value={seconds ? pair.code : '连接码已过期'}/><button className="pc-secondary" disabled={!seconds} onClick={() => copy(pair.code)}>复制连接码</button><small>剩余 {Math.ceil(seconds / 60)} 分钟</small></div>}</li>
            <li><strong>按窗口提示登录，再点击「开始接单」</strong><p>需要授权时，助手会显示「打开官方登录页」和一次性代码。授权后点击「开始接单」，保持窗口打开，本站显示「ChatGPT 在线」即可使用；「停止接单」会等待当前任务完成。</p><p className="pc-muted">Windows 直接执行，没有系统沙箱，请只批准可信用户。</p></li>
          </ol> : <p className="pc-muted">由 {current.owner} 登录自己的账户完成电脑安装。管理员可以管理使用权限，不能取得他人的电脑连接码。</p>}
          <details><summary>电脑管理</summary>{!!current.running && <button className="pc-quiet" disabled={busy} onClick={() => { if (confirm('仅在已到这台电脑确认旧任务进程全部停止后继续。是否确认？有效心跳未过期时无法解除。')) void run(async () => { await post(`/executors/${current.id}/recover`, { stopped_confirmed: true }) }, '过期占用已解除，用户可以重试') }}>确认旧进程停止后解除占用</button>}<div className="pc-computer-actions"><button className="pc-secondary" disabled={busy || !current.active} onClick={() => void run(async () => { await post(`/executors/${current.id}/settings`, { accepting: !current.accepting }) }, current.accepting ? '已暂停新任务' : '已恢复接单')}>{current.accepting ? <Pause size={15}/> : <Play size={15}/>} {current.accepting ? '暂停接单' : '恢复接单'}</button>{current.active ? <button className="pc-quiet" disabled={busy} onClick={() => { if (confirm('停用电脑并撤销连接？运行中的任务会请求停止，文件保留。')) void run(async () => { await api(`/projects/executors/${current.id}`, { method: 'DELETE' }); setPair(null) }, '电脑已停用') }}>停用电脑</button> : current.mine && <button className="pc-secondary" disabled={busy} onClick={() => void run(async () => { await post(`/executors/${current.id}/rotate`) }, '已启用，请重新生成连接码')}>重新启用</button>}</div></details>
        </section>
        <section className="pc-panel"><h2>3. 邀请注册链接</h2><p className="pc-muted">邀请朋友使用「{current.label}」。注册后还需你批准，才会调用这台电脑。</p><form className="pc-computer-add" onSubmit={e => { e.preventDefault(); void run(async () => {
          const value = await post<{code: string}>('/invitations', { label, executor_id: current.id, require_approval: true }); setInviteLink(`${location.origin}/projects#invite=${encodeURIComponent(value.code)}`)
        }, '邀请已生成，复制链接发给朋友') }}><label>给谁的邀请（选填）<input maxLength={80} value={label} onChange={e => setLabel(e.target.value)} placeholder="朋友的称呼"/></label><button className="pc-primary" disabled={busy || !current.active}><Plus size={15}/>生成邀请链接</button></form>
          {inviteLink && <div className="pc-pair-code"><input aria-label="新邀请链接" value={inviteLink} readOnly/><button className="pc-secondary" onClick={() => copy(inviteLink)}>复制邀请链接</button><small>7 天有效，仅限一人使用。</small></div>}
          <details><summary>邀请记录</summary><div className="pc-invite-list">{invites.filter(i => i.executor_id === current.id).map(i => <div key={i.id}><strong>{i.label || '朋友邀请'}</strong><span>{i.used_by || ({ available: '待注册', used: '已注册', revoked: '已作废', expired: '已过期' }[i.state])}</span>{i.state === 'available' && <button className="pc-text-button" disabled={busy} onClick={() => void run(async () => { await api('/projects/invitations/' + i.id, { method: 'DELETE' }) }, '邀请已作废')}>作废</button>}</div>)}</div></details>
        </section>
        <section className="pc-panel"><h2>4. 批准使用用户</h2><p className="pc-muted">这里只显示用户和权限，不显示他们的对话。每天轮次按北京时间零点重置，0 表示本站不另设上限。</p>{shares.map(share => <ShareRow key={share.id} share={share} computer={current.id!} busy={busy} run={run}/>)}{!shares.length && <p className="pc-muted">朋友注册后会出现在这里。</p>}</section>
      </>}
      {admin && <section className="pc-panel"><h2>网站用户权限</h2><p className="pc-muted">开启「GPT 提供方」后，该用户可以接入自己的电脑并邀请朋友。</p>
        {members.map(m => <div className="pc-host-member" key={m.id}><strong>{m.name}</strong><label className="pc-check"><input aria-label={`${m.name} 的电脑主人权限`} type="checkbox" checked={m.can_host} disabled={busy || !m.active} onChange={e => { const checked = e.target.checked; void run(async () => { await post(`/members/${m.id}/hosting`, { can_host: checked }) }, '权限已更新') }}/>GPT 提供方</label><span>{m.active ? '协作访问已开通' : '访问已关闭'}</span>{m.active && <button className="pc-quiet" disabled={busy} onClick={() => { if (confirm(`关闭 ${m.name} 的协作站访问？`)) void run(async () => { await api('/projects/members/' + m.id, { method: 'DELETE' }) }, '访问已关闭') }}>关闭访问</button>}</div>)}
        <details><summary>邀请新的 GPT 提供方</summary><button className="pc-secondary" disabled={busy} onClick={() => void run(async () => { const value = await post<{code: string}>('/invitations', { can_host: true, label: 'GPT 提供方' }); setHostLink(`${location.origin}/projects#invite=${encodeURIComponent(value.code)}`) }, '提供方邀请已生成')}>生成提供方邀请</button>{hostLink && <div className="pc-pair-code"><input aria-label="提供方邀请链接" value={hostLink} readOnly/><button className="pc-secondary" onClick={() => copy(hostLink)}>复制链接</button></div>}</details>
      </section>}
    </>}
    {!admin && <section className="pc-panel"><h2>接受朋友邀请</h2><form className="pc-computer-add" onSubmit={e => { e.preventDefault(); void run(async () => {
      let code = joinCode.trim(); if (code.includes('#invite=')) code = decodeURIComponent(code.split('#invite=')[1]); await post('/join', { invitation_code: code }); setJoinCode('')
    }, '邀请已接受，请等待电脑主人批准使用') }}><label>邀请链接或邀请码<input required value={joinCode} onChange={e => setJoinCode(e.target.value)}/></label><button className="pc-secondary" disabled={busy || !joinCode.trim()}>接受邀请</button></form></section>}
    <p className="pc-muted pc-host-footnote"><RefreshCw size={13}/>连接状态每 5 秒刷新。电脑主人、站主都不能通过本站读取其他用户的对话。</p>
  </div>
}
