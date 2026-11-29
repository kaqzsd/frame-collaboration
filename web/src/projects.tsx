import { siteLinks } from './site-routing'
import { useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { ArrowUpRight, Check, CheckCheck, ChevronRight, Clock3, Download,
  FileText, FolderKanban, KeyRound, LoaderCircle, LogOut, MessageSquare, Paperclip, Pause,
  Play, Plus, RefreshCw, Send, ShieldCheck, Sparkles, Trash2, Users, X } from 'lucide-react'
import { api, ApiError, setActor } from './api'
import type { Actor } from './types'
import './projects.css'
import { HomeLink } from './home-link'
import { ComputerCenter, computerState, computerHint } from './project-computers'
import type { Computer } from './project-computers'

type Access = { admitted: boolean; paused: boolean; worker_online: boolean; can_host: boolean }
type ExecutionMode = 'sub2api' | 'computer'
type ConnectionOptions = { items: Computer[]; sub2api?: { available: boolean; model: string | null } }
type Project = { id: string; title: string; kind: string; brief: string; status: string; version: number;
  execution_mode?: ExecutionMode;
  reasoning_effort?: string | null; selected_model?: string | null; owner: string; executor_id: string | null; cancel_requested: boolean; connection_lost: boolean; created_at: number; updated_at: number }
type ProjectFile = { member?: string; id: string; name: string; kind: string; version: number; size: number; published: boolean }
type Message = { reasoning_effort?: string | null; model?: string | null; files?: ProjectFile[]; seq: number; author: string; kind: string; body: string; version: number; created_at: number }
type Detail = Project & { executor: Computer | null; paused: boolean; files: ProjectFile[]; messages: Message[] }
type Run = (fn: () => Promise<void>, success?: string) => Promise<boolean>
const statuses: Record<string, string> = { draft: '待提交', queued: '排队中', running: '制作中',
  waiting_input: '待补充', review: '待验收', completed: '已完成', cancelled: '已取消', failed: '待处理' }
const kinds: Record<string, string> = { website: '网站与页面', tool: '工具与程序', document: '文档与资料', other: '其他想法' }
const textExtensions = ['.txt', '.md', '.csv', '.json', '.py', '.js', '.ts', '.html', '.css', '.xml', '.yaml', '.yml', '.log', '.tsv']
const statusLabel = (p: Project) => p.execution_mode === 'sub2api' && p.status === 'failed' ? '回复失败' : statuses[p.status]
const date = (n: number) => new Date(n * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
const size = (n: number) => n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.ceil(n / 1024)} KB`
const json = (value: unknown) => JSON.stringify(value)
const post = <T,>(path: string, value: unknown = {}, key?: string) => api<T>(path, {
  method: 'POST', body: json(value), headers: key ? { 'Idempotency-Key': key } : undefined,
})

function MessageText({ text }: { text: string }) {
  return <>{text.split(/(https?:\/\/[^\s<>"'`]+)/g).map((part, i) => {
    if (!/^https?:\/\//.test(part)) return part
    const url = part.replace(/[),.;!?，。；！？）】]+$/, '')
    try {
      const target = new URL(url)
      if (target.username || target.password) return part
      return <span key={i}><a href={url} target="_blank" rel="noopener noreferrer">{url}</a>{part.slice(url.length)}</span>
    } catch { return part }
  })}</>
}

function useSubmissionKey() {
  const ref = useRef({ value: '', key: '' })
  return (value: unknown) => {
    const content = json(value)
    if (ref.current.value !== content || !ref.current.key) ref.current = { value: content, key: crypto.randomUUID() }
    return ref.current.key
  }
}

function Modal({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])
  return <dialog className="pc pc-modal" ref={ref} onCancel={e => { e.preventDefault(); onClose() }} aria-label={title}>
    <div className="pc-modal-head"><h2>{title}</h2><button type="button" className="pc-icon" aria-label="关闭窗口" onClick={onClose}><X size={20}/></button></div>
    {children}
  </dialog>
}

function Gate({ actor, code, setCode, run, busy, onIdentity }: {
  actor: Actor; code: string; setCode: (value: string) => void; run: Run; busy: boolean; onIdentity: (a: Actor) => void
}) {
  const [mode, setMode] = useState<'register' | 'login'>('register')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const existing = actor.role !== 'guest'
  function submit(event: FormEvent) {
    event.preventDefault()
    void run(async () => {
      if (existing) { await post('/projects/join', { invitation_code: code.trim() }); setCode('') }
      else {
        const who = await post<Actor>(mode === 'login' ? '/auth/login' : '/projects/register', {
          username, password, ...(mode === 'register' ? { invitation_code: code.trim() } : {}),
        })
        onIdentity(who); setPassword(''); if (mode === 'register') setCode('')
      }
    }, existing ? '已加入项目协作' : mode === 'register' ? '账户已创建，欢迎加入' : '登录成功')
  }
  return <section className="pc-gate">
    <div className="pc-gate-story"><span className="pc-eyebrow">FRAME STUDIO / COLLABORATION</span>
      <h1>你的想法，<br/>我们一起完成<span>。</span></h1>
      <p>一个从需求到交付的共同空间。<br/>写下想法，查看成果，再一起把细节做好。</p>
      <div className="pc-gate-steps">{[['01', '说清想法', '需求、参考和附件，都放在一起。'], ['02', '看见进展', '每一轮制作都有状态和交付记录。'], ['03', '一起打磨', '留下修改意见，满意后确认完成。']].map(([n, title, body]) => <div key={n}><span>{n}</span><div><strong>{title}</strong><p>{body}</p></div></div>)}</div>
      <div className="pc-private"><ShieldCheck size={16}/>邀请制空间 · 项目按账号和制作范围分配</div>
    </div>
    <div className="pc-entry-card"><div className="pc-key"><KeyRound size={28}/></div>
      <h2>{existing ? '加入项目协作' : mode === 'register' ? '一份邀请，一个开始。' : '欢迎回来。'}</h2>
      <p>{existing ? '输入管理员提供的专用邀请码，开启你的项目空间。' : '已有网站账号可以直接登录，再使用邀请码加入。'}</p>
      {!existing && <div className="pc-segment"><button className={mode === 'register' ? 'selected' : ''} onClick={() => setMode('register')}>受邀注册</button><button className={mode === 'login' ? 'selected' : ''} onClick={() => setMode('login')}>已有账号登录</button></div>}
      <form onSubmit={submit}>
        {!existing && <><label>用户名<input required autoComplete="username" value={username} onChange={e => setUsername(e.target.value)} maxLength={32} pattern={mode === 'register' ? '[A-Za-z0-9_]{3,32}' : undefined} placeholder="3–32 位字母、数字或下划线"/></label><label>密码<input type="password" required minLength={mode === 'register' ? 8 : undefined} maxLength={128} autoComplete={mode === 'register' ? 'new-password' : 'current-password'} value={password} onChange={e => setPassword(e.target.value)} placeholder="至少 8 位"/></label></>}
        {(existing || mode === 'register') && <label>项目协作邀请码<input required value={code} onChange={e => setCode(e.target.value)} autoComplete="off" minLength={16} maxLength={128} placeholder="粘贴你的专用邀请码"/></label>}
        <button className="pc-primary pc-wide" disabled={busy}>{busy ? <LoaderCircle size={17} className="spin"/> : <ArrowUpRight size={17}/>} {existing ? '使用邀请加入' : mode === 'register' ? '创建账号并加入' : '登录账户'}</button>
      </form><small>邀请码仅可使用一次，7 天内有效。<br/>已有的视频工作台账号可以继续使用。</small>
    </div>
  </section>
}

function useConnectionOptions(enabled = true) {
  const [options, setOptions] = useState<ConnectionOptions | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!enabled) return
    let active = true, pending = false
    const refresh = async () => {
      if (pending) return
      pending = true
      try {
        const data = await api<ConnectionOptions>('/projects/connection-options', { signal: AbortSignal.timeout(15000) })
        if (active) { setOptions(data); setError('') }
      } catch (e) {
        if (active) setError(e instanceof Error ? e.message : '暂时无法读取处理方式，正在重试。')
      } finally { pending = false }
    }
    refresh(); const timer = setInterval(refresh, 5000)
    return () => { active = false; clearInterval(timer) }
  }, [enabled])
  return { options, error }
}
const computerKey = (id: string | null) => id || '__legacy__'

function CreateProject({ run, busy, onSetup, onCreated }: { run: Run; busy: boolean; onSetup: () => void; onCreated: (p: Project) => void }) {
  const [title, setTitle] = useState('')
  const [executorId, setExecutorId] = useState('')
  const [mode, setMode] = useState<ExecutionMode | null>(null)
  const { options, error } = useConnectionOptions()
  const key = useSubmissionKey()
  useEffect(() => {
    if (!options) return
    if (!mode) setMode(options.sub2api?.available ? 'sub2api' : 'computer')
    if (!executorId && options.items.length === 1) setExecutorId(computerKey(options.items[0].id))
  }, [options, mode, executorId])
  const computers = options?.items || []
  const direct = mode === 'sub2api'
  const available = direct ? options?.sub2api?.available : mode === 'computer' && computers.some(x => computerKey(x.id) === executorId)
  return <form className="pc-create" onSubmit={e => {
    e.preventDefault()
    if (!title.trim() || !available || error) return
    const data = { title: title.trim(), kind: 'other', ...(direct
      ? { execution_mode: 'sub2api' } : { executor_id: executorId === '__legacy__' ? null : executorId }) }
    void run(async () => { onCreated(await post<Project>('/projects', data, key(data))) }, '项目已打开，在下面输入需求并发送即可')
  }}>
    <label>项目名称<input autoFocus required maxLength={100} value={title} onChange={e => setTitle(e.target.value)} placeholder="例如：测试协助、我的网站、资料整理"/></label>
    {error && <p className="pc-warning" role="alert">{error}</p>}
    {!options && !error && <p className="pc-muted" role="status">正在读取可用处理方式…</p>}
    {(direct || options?.sub2api?.available) && <label>处理方式<select aria-label="处理方式" value={mode || ''} onChange={e => setMode(e.target.value as ExecutionMode)}>
      <option value="sub2api" disabled={!options?.sub2api?.available}>Sub2API 直连{options?.sub2api?.available ? '' : '（暂不可用）'}</option>
      <option value="computer">使用已授权的电脑</option>
    </select>{direct && options?.sub2api?.model && <small>模型 {options.sub2api.model}</small>}</label>}
    {mode === 'computer' && <><label>由哪台电脑处理<select required value={executorId} onChange={e => setExecutorId(e.target.value)}><option value="">请选择你有权使用的电脑</option>{computers.map(x => <option key={computerKey(x.id)} value={computerKey(x.id)}>{x.label} · {computerState[x.state]}</option>)}</select><small>只使用选中电脑的订阅，不会自动改用站主或其他人的电脑。</small></label>
    {!computers.length && <p className="pc-warning">还没有获准的电脑。接受邀请后，请等电脑主人批准；你也可以接入自己的电脑。</p>}
    <button type="button" className="pc-text-button" onClick={onSetup}>接入自己的电脑 / 接受朋友邀请</button></>}
    <div className="pc-form-foot"><span>{direct ? '可发送消息和 UTF-8 文本附件' : '需求和附件都在项目对话中发送'}</span><button className="pc-primary" disabled={busy || !title.trim() || !available || !!error}><Plus size={17}/>创建项目</button></div>
  </form>
}

function ProjectDetail({ project: p, admin, busy, run, onSetup, onDelete }: { project: Detail; admin: boolean; busy: boolean; run: Run; onSetup: () => void; onDelete: () => void }) {
  const [message, setMessage] = useState('')
  const [messageVersion, setMessageVersion] = useState(p.version)
  const [files, setFiles] = useState<File[]>([])
  const [uploading, setUploading] = useState('')
  const [delivery, setDelivery] = useState('')
  const [outcome, setOutcome] = useState('review')
  const [stopped, setStopped] = useState(false)
  const [executorId, setExecutorId] = useState(computerKey(p.executor_id))
  const direct = p.execution_mode === 'sub2api'
  const { options } = useConnectionOptions(!direct)
  const computers = options?.items || []
  const uploads = useRef(new Map<File, { key: string; id?: string }>())
  const outputKeys = useRef(new WeakMap<File, string>())
  const key = useSubmissionKey()
  const input = useRef<HTMLInputElement>(null)
  const output = useRef<HTMLInputElement>(null)
  const transcript = useRef<HTMLDivElement>(null)
  const followBottom = useRef(true)
  const base = '/projects/' + p.id
  const cancelled = p.status === 'cancelled' || p.cancel_requested
  const computerInUse = !direct && (p.status === 'running' || p.connection_lost || p.cancel_requested)
  const outputs = p.files.filter(f => f.kind === 'output')
  useEffect(() => { if (!message && !files.length) setMessageVersion(p.version) }, [p.version, message, files.length])
  useEffect(() => { setExecutorId(computerKey(p.executor_id)) }, [p.executor_id])
  useEffect(() => {
    if (followBottom.current && transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight
  }, [p.messages.length, p.status])
  const act = (action: string) => void run(async () => {
    await post(base + '/actions', { action, version: p.version, stopped_confirmed: stopped })
  }, action === 'accept' ? '已标记完成，以后仍可在这里继续提问' : action === 'cancel' ? '取消请求已处理' : '已重新排队')
  function selectFiles(selected: FileList | null) {
    if (!selected) return
    const next = [...selected]
    void run(async () => {
      if (files.length + next.length > 20) throw new Error('一次最多发送 20 个文件')
      if (next.some(f => !f.size || f.size > (direct ? 64 * 1024 : 10 * 1024 * 1024))) {
        throw new Error(direct ? '请选择非空文本文件，每个文件最多 64 KiB' : '请选择非空文件，每个文件不超过 10 MB')
      }
      if (direct) {
        const decoder = new TextDecoder('utf-8', { fatal: true })
        for (const file of next) {
          if (!textExtensions.some(ext => file.name.toLowerCase().endsWith(ext))) throw new Error('请选择支持的文本文件：' + textExtensions.join('、'))
          const data = await file.arrayBuffer()
          try { decoder.decode(data) } catch { throw new Error(file.name + ' 需要使用 UTF-8 编码') }
        }
      }
      setFiles(old => [...old, ...next])
    })
    if (input.current) input.current.value = ''
  }
  function sendMessage(e: FormEvent) {
    e.preventDefault()
    if (busy || (!message.trim() && !files.length) || messageVersion !== p.version) return
    void run(async () => {
      const ids: string[] = []
      try {
        for (const file of files) {
          let saved = uploads.current.get(file)
          if (!saved) { saved = { key: crypto.randomUUID() }; uploads.current.set(file, saved) }
          if (!saved.id) {
            setUploading('正在上传：' + file.name)
            const uploaded = await api<ProjectFile>(base + '/files?kind=input&staged=true', { method: 'POST', body: file,
              headers: { 'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(file.name), 'Idempotency-Key': saved.key } })
            saved.id = uploaded.id
          }
          ids.push(saved.id)
        }
        const data = { body: message.trim(), version: messageVersion, file_ids: ids }
        await post(base + '/chat', data, key(data))
        setMessage(''); setFiles([]); uploads.current.clear(); followBottom.current = true
      } finally { setUploading('') }
    }, '已发送，回复会自动显示在这个对话里')
  }
  async function uploadOutput(file: File | undefined) {
    if (!file) return
    await run(async () => {
      if (file.size > 10 * 1024 * 1024) throw new Error('单个文件不能超过 10 MB')
      if (!outputKeys.current.has(file)) outputKeys.current.set(file, crypto.randomUUID())
      await api(base + '/files?kind=output', { method: 'POST', body: file, headers: {
        'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(file.name), 'Idempotency-Key': outputKeys.current.get(file)! } })
    }, '成果已上传，填写回复后发布')
    if (output.current) output.current.value = ''
  }
  function fileLink(f: ProjectFile) {
    const params = new URLSearchParams(f.member ? { member: f.member } : {})
    const endpoint = '/api/v1' + base + '/files/' + f.id
    const download = endpoint + (params.size ? '?' + params : '')
    params.set('preview', 'true')
    const picture = /\.(png|jpe?g|webp|gif)$/i.test(f.name)
    const key = f.id + ':' + (f.member || '')
    if (picture) return <figure className="pc-image-result" key={key}>
      <img src={endpoint + '?' + params} alt={f.name} loading="lazy"/>
      <figcaption><span>{f.name}</span><a href={download} download><Download size={16}/>下载图片 · {size(f.size)}</a></figcaption>
    </figure>
    return <a key={key} href={download} download><FileText size={19}/><div><strong>{f.name}</strong><span>{f.kind === 'output' ? `V${f.version} · ` : ''}{size(f.size)}</span></div><Download size={16}/></a>
  }
  const effortLabels: Record<string, string> = { none: '不推理', minimal: '极低', low: '低', medium: '中', high: '高', xhigh: '很高', max: '最高', ultra: '超强' }
  const connection = p.executor
  const selectedModel = p.selected_model ? connection?.models?.find(m => m.id === p.selected_model) : connection?.models?.find(m => m.default)
  const efforts = selectedModel?.reasoning_efforts || []
  const statusText = !connection ? '' : p.paused ? '全站接单已暂停，消息会保留，恢复后继续处理。' :
    p.connection_lost ? '处理电脑连接中断，本轮任务已保留，请联系管理员确认旧进程停止后恢复。' :
    connection.state !== 'ready' ? computerHint(connection) :
    p.status === 'running' ? 'AI 正在处理。完成后，文字回复和下载文件会出现在下面。' :
    p.status === 'queued' ? '已发送，等待 AI 处理。你可以离开页面，稍后再来看。' : computerHint(connection)
  return <section className="pc-detail pc-chat-detail" aria-label="项目详情">
    <div className="pc-detail-title"><div><span className="pc-eyebrow">项目对话</span><h2>{p.title}</h2><p>{admin ? p.owner + ' · ' : ''}每次回复和文件都会保留在这里</p></div><span className={`pc-badge ${p.status}`}>{statusLabel(p)}</span></div>
    {direct && <div className="pc-connection" role="status"><div><strong>Sub2API 直连</strong>{p.selected_model && <span>{p.selected_model}</span>}</div></div>}
    {!direct && connection && <><div className="pc-connection" role="status"><div><span className={`pc-dot ${connection?.online ? 'online' : ''}`}/><strong>{connection.state === 'unassigned' ? '尚未选择处理电脑' : connection.label}</strong><span>{computerState[connection.state]}</span></div><p>{statusText}</p></div>
    <div className="pc-model-picker"><label>对话模型 <select aria-label="对话模型" value={p.selected_model || ''} disabled={busy || p.status === 'running' || p.connection_lost || cancelled} onChange={e => { const model = e.target.value || null; void run(async () => { await post(base + '/model', { model }) }, '模型已选择，下次回复生效') }}><option value="">{connection.models?.find(m => m.default)?.name ? `自动 · ${connection.models.find(m => m.default)!.name}` : '自动 · 电脑默认模型'}</option>{connection.models?.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}</select></label><label>推理强度 <select aria-label="推理强度" value={p.reasoning_effort || ''} disabled={busy || p.status === 'running' || p.connection_lost || cancelled || !efforts.length} onChange={e => { const reasoning_effort = e.target.value || null; void run(async () => { await post(base + '/reasoning', { reasoning_effort }) }, '推理强度已选择，下次回复生效') }}><option value="">{selectedModel?.default_reasoning_effort ? `自动 · ${effortLabels[selectedModel.default_reasoning_effort] || selectedModel.default_reasoning_effort}` : '自动 · 模型默认'}</option>{efforts.map(e => <option key={e} value={e}>{effortLabels[e] || e}</option>)}</select></label><small>{efforts.length ? '强度越高通常思考越久、消耗更多额度。切换模型后恢复自动；每条回复记录所用设置。' : '电脑完成连接检查后，会同步模型及支持的推理强度。'}</small></div></>}
    <div className="pc-chat-tools">
      <details className="pc-chat-files"><summary><FolderKanban size={15}/>项目文件{p.files.length ? `（${p.files.length}）` : ''}</summary><div className="pc-files">{p.files.length ? p.files.map(fileLink) : <p className="pc-muted">发送的附件和收到的成果会保存在这里。</p>}</div></details>
      <details className="pc-chat-settings"><summary>{direct ? '项目设置' : '选择处理电脑 / 项目设置'}</summary><div>
        {!direct && p.version === 0 && !['running', 'cancelled', 'completed'].includes(p.status) && !p.connection_lost && <form onSubmit={e => { e.preventDefault(); void run(async () => { await post(base + '/executor', { executor_id: executorId === '__legacy__' ? null : executorId }) }, '处理电脑已更新') }}><label>由哪台电脑处理<select value={executorId} onChange={e => setExecutorId(e.target.value)}><option value="" disabled>请选择获准的电脑</option>{!computers.some(x => x.id === p.executor_id) && <option value={computerKey(p.executor_id)} disabled>原电脑未配置或已停止分享</option>}{computers.map(x => <option key={computerKey(x.id)} value={computerKey(x.id)}>{x.label} · {computerState[x.state]}</option>)}</select></label><button className="pc-secondary" disabled={busy || !executorId || executorId === computerKey(p.executor_id)}>使用这台电脑</button><p className="pc-muted">任务将使用所选电脑登录账号的订阅，已制作过的项目保持原电脑。</p></form>}{!direct && <button className="pc-text-button" onClick={onSetup}>接入自己的电脑 / 接受朋友邀请</button>}
        {!cancelled && p.status !== 'completed' && <button className="pc-quiet" disabled={busy} onClick={() => { if (confirm('取消项目并停止处理？已有对话和文件会保留。')) act('cancel') }}>取消项目</button>}
        {p.status === 'failed' && <button className="pc-secondary" disabled={busy} onClick={() => act('retry')}>重试上次需求</button>}
        <button type="button" className="pc-quiet" disabled={busy || computerInUse} onClick={onDelete}><Trash2 size={15}/>删除项目</button>
        {computerInUse && <p className="pc-muted">请先停止电脑上的本轮任务，再删除项目。</p>}
        {!direct && admin && p.connection_lost && <div className="pc-warning"><label className="pc-check"><input type="checkbox" checked={stopped} onChange={e => setStopped(e.target.checked)}/>我已核对并停止旧执行进程</label><button className="pc-secondary" disabled={busy || !stopped} onClick={() => act('recover')}>解除执行占用</button></div>}
      </div></details>
      {p.status === 'review' && <button className="pc-quiet" disabled={busy} onClick={() => act('accept')}><CheckCheck size={16}/>标记完成</button>}
    </div>
    <div className="pc-chat-transcript" ref={transcript} role="log" aria-label="项目对话记录" aria-live="polite" onScroll={e => { const el = e.currentTarget; followBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 100 }}>
      {!p.messages.length && <div className="pc-chat-empty"><span><Sparkles size={28}/></span><h3>这个项目，你想让我帮你做什么？</h3><p>{direct ? '在下面发送消息，也可以附上 UTF-8 文本文件。' : '直接在下面说，也可以附上图片、文档或代码。'}<br/>收到结果后，继续告诉我哪里需要修改。</p><div><span>“帮我做一个个人介绍网页”</span><span>“帮我整理这份资料”</span></div></div>}
      {p.messages.map(m => {
        const mine = ['request', 'feedback', 'attachment'].includes(m.kind)
        const system = m.kind === 'system'
        const attached = m.kind === 'delivery' ? outputs.filter(f => f.version === m.version) : m.files || []
        return <article key={m.seq} className={`pc-chat-message ${mine ? 'from-user' : system ? 'from-system' : 'from-assistant'}`}><div className="pc-chat-message-meta"><strong>{system ? '进度' : mine ? admin ? m.author : '你' : 'AI 助手'}</strong>{!mine && !system && <span>{m.model || '模型未记录'}{m.reasoning_effort ? ` · 强度：${effortLabels[m.reasoning_effort] || m.reasoning_effort}` : ''}</span>}<time>{date(m.created_at)}</time></div><div className="pc-chat-bubble"><p><MessageText text={m.body}/></p>{attached.length > 0 && <div className="pc-files">{attached.map(fileLink)}</div>}</div></article>
      })}
      {['queued', 'running'].includes(p.status) && <article className="pc-chat-message from-assistant pc-chat-pending"><div className="pc-chat-message-meta"><strong>AI 助手</strong></div><div className="pc-chat-bubble">{p.status === 'running' ? <LoaderCircle className="spin" size={16}/> : <Clock3 size={16}/>}<span>{p.status === 'running' ? '正在处理，请稍等…' : !direct && connection && connection.state !== 'ready' ? `消息已保存：${computerState[connection.state]}。` : p.paused ? '消息已收到，等待恢复接单。' : '消息已收到，正在等待处理。'}</span></div></article>}
      {p.status === 'completed' && <p className="pc-chat-finished"><CheckCheck size={16}/>已标记完成。还需要调整？在下面继续说。</p>}
      {!direct && admin && !cancelled && ['queued', 'waiting_input', 'failed'].includes(p.status) && <details className="pc-admin-delivery"><summary>管理员手动回复与交付</summary><p className="pc-muted">用于人工交付。朋友只需使用下面的对话框。</p><button type="button" className="pc-secondary" disabled={busy} onClick={() => output.current?.click()}>上传本轮成果</button><input hidden type="file" aria-label="上传交付文件" ref={output} onChange={e => void uploadOutput(e.target.files?.[0])}/><form onSubmit={e => { e.preventDefault(); void run(async () => { await post(base + '/delivery', { body: delivery, outcome, version: p.version }); setDelivery('') }, '回复已发布') }}><label>处理结果<select value={outcome} onChange={e => setOutcome(e.target.value)}><option value="review">回复并交付成果</option><option value="waiting_input">请对方补充信息</option><option value="failed">暂时无法完成</option></select></label><label>交付说明或问题<textarea required rows={3} maxLength={8000} value={delivery} onChange={e => setDelivery(e.target.value)}/></label><button className="pc-primary" disabled={busy || !delivery.trim() || (outcome === 'review' && !outputs.some(f => f.version === p.version + 1))}>发布处理结果</button></form></details>}
    </div>
    {!cancelled ? <form className="pc-chat-composer" onSubmit={sendMessage}>
      {messageVersion !== p.version && <div className="pc-warning">收到新回复，请先查看再发送。<button type="button" className="pc-text-button" onClick={() => setMessageVersion(p.version)}>已查看，继续发送</button></div>}
      {files.length > 0 && <div className="pc-pending-files">{files.map((f, i) => <span key={i}><Paperclip size={14}/><span>{f.name}<small>{size(f.size)}</small></span><button type="button" className="pc-icon" aria-label={'移除附件 ' + f.name} disabled={busy} onClick={() => setFiles(old => old.filter((_, index) => index !== i))}><X size={14}/></button></span>)}</div>}
      <label className="pc-composer-label" htmlFor={'chat-' + p.id}>给 AI 发消息</label><textarea id={'chat-' + p.id} disabled={busy} rows={3} maxLength={8000} value={message} onChange={e => setMessage(e.target.value)} placeholder={p.version ? '继续提问，或告诉我想修改哪里…' : '输入你想完成的事，也可以添加文件…'} onKeyDown={e => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); e.currentTarget.form?.requestSubmit() } }}/>
      <input ref={input} type="file" multiple hidden accept={direct ? textExtensions.join(',') : undefined} aria-label="添加消息附件" onChange={e => selectFiles(e.target.files)}/>
      <div className="pc-composer-actions"><button type="button" className="pc-quiet" disabled={busy} onClick={() => input.current?.click()}><Paperclip size={17}/>添加文件</button><span>{uploading || (p.status === 'running' ? '现在发送的补充将在下一轮处理' : direct ? 'UTF-8 文本附件 · 每个文件最多 64 KiB' : '每个文件 ≤ 10 MB · Ctrl / ⌘ + Enter 发送')}</span><button className="pc-primary" disabled={busy || (!message.trim() && !files.length) || messageVersion !== p.version}>{busy ? <LoaderCircle size={16} className="spin"/> : <Send size={16}/>}发送</button></div>
    </form> : <p className="pc-chat-finished">项目已取消，对话和文件仍可查看。</p>}
  </section>
}

export function ProjectsApp() {
  const [actor, updateActor] = useState<Actor | null>(null)
  const [access, setAccess] = useState<Access | null>(null)
  const [code, setCode] = useState(() => new URLSearchParams(location.hash.slice(1)).get('invite') || '')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [connectionError, setConnectionError] = useState('')
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [tick, setTick] = useState(0)
  const [tab, setTab] = useState('projects')
  const [create, setCreate] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<Pick<Project, 'id' | 'title'> | null>(null)
  const [filter, setFilter] = useState('')
  const [offset, setOffset] = useState(0)
  const [nextOffset, setNextOffset] = useState<number | null>(null)
  const [items, setItems] = useState<Project[]>([])
  const [selected, setSelected] = useState(() => new URLSearchParams(location.search).get('project') || '')
  const [detail, setDetail] = useState<Detail | null>(null)
  const lock = useRef(false)
  const identity = (who: Actor) => { setActor(who); updateActor(who); setAccess(null); setItems([]); setDetail(null); setDeleteTarget(null); setConnectionError('') }
  const choose = (id: string) => { setSelected(id); setDetail(null); setDeleteTarget(null); history.replaceState(null, '', '/projects' + (id ? '?project=' + encodeURIComponent(id) : '')) }
  const run: Run = async (fn, success) => {
    if (lock.current) return false
    lock.current = true; setBusy(true); setError(''); setNotice('')
    try { await fn(); if (success) setNotice(success); setTick(v => v + 1); return true }
    catch (e) { setError(e instanceof Error ? e.message : '操作失败，请重试'); return false }
    finally { lock.current = false; setBusy(false) }
  }
  useEffect(() => {
    document.title = '项目协作 · 帧间'
    const acceptInvite = () => {
      const incoming = new URLSearchParams(location.hash.slice(1)).get('invite')
      if (incoming) setCode(incoming)
      if (location.hash) history.replaceState(null, '', location.pathname + location.search)
    }
    acceptInvite()
    window.addEventListener('hashchange', acceptInvite)
    void post<Actor>('/auth/guest').then(identity).catch(e => { setError(e.message); setLoading(false) })
    return () => window.removeEventListener('hashchange', acceptInvite)
  }, [])
  function deleteProject() {
    if (!deleteTarget || selected !== deleteTarget.id) return
    const id = deleteTarget.id
    void run(async () => {
      try {
        const result = await api<{ ok: boolean }>('/projects/' + id, { method: 'DELETE' })
        if (!result.ok) throw new Error('网站未确认删除，请重试')
      } catch (e) {
        // A retry can arrive after the first DELETE committed and its response was lost.
        if (!(e instanceof ApiError && e.status === 404)) throw e
      }
      setItems(current => current.filter(p => p.id !== id))
      choose('')
    }, '项目已移除')
  }
  useEffect(() => {
    if (!actor || deleteTarget) return
    let active = true, pending = false
    const refresh = async () => {
      if (pending) return
      pending = true
      try {
        const pollOptions = { signal: AbortSignal.timeout(15000) }
        const next = await api<Access>('/projects/access', pollOptions)
        if (!active) return
        setAccess(next)
        if (!next.admitted) { setItems([]); setDetail(null); setCreate(false); setConnectionError(''); return }
        const [list, project] = await Promise.all([
          api<{items: Project[]; next_offset: number | null}>(`/projects?offset=${offset}${filter ? '&status=' + filter : ''}`, pollOptions),
          selected ? api<Detail>('/projects/' + selected, pollOptions).catch(e => {
            if (e instanceof ApiError && [403, 404].includes(e.status)) {
              if (active) { setError(e.message); choose('') }
              return null
            }
            throw e
          }) : Promise.resolve(null),
        ])
        if (active) {
          setItems(list.items); setNextOffset(list.next_offset); setDetail(project); setConnectionError('')
          if (offset > 0 && !list.items.length) setOffset(Math.max(0, offset - 30))
        }
      } catch (e) {
        if (active) {
          if (e instanceof ApiError && [401, 403].includes(e.status)) {
            setAccess(null); setDetail(null); setItems([]); setConnectionError(''); setError(e.message)
          } else {
            setConnectionError('网站连接暂时中断，正在自动重试。当前对话和未发送文字已保留。')
          }
        }
      }
      finally { pending = false; if (active) setLoading(false) }
    }
    void refresh()
    const timer = setInterval(() => void refresh(), 5000)
    return () => { active = false; clearInterval(timer) }
  }, [actor?.id, actor?.csrf, tick, filter, offset, selected, deleteTarget])
  const isAdmin = actor?.role === 'admin'
  const viewingDirect = tab === 'projects' && detail?.execution_mode === 'sub2api'
  return <div className={`pc pc-app ${access?.admitted && tab === 'projects' ? 'pc-chat-app' : ''}`}>
    <header className="pc-topbar"><div className="site-heading"><HomeLink/><a className="pc-brand" href={siteLinks(location.hostname).projects}><span>帧</span>帧间<span className="pc-brand-sub">项目协作</span></a></div><div>{actor && actor.role !== 'guest' && <><a href="/account" className="pc-user" title="账户设置">{actor.name}</a><button className="pc-icon" aria-label="退出登录" disabled={busy} onClick={() => void run(async () => { await post('/auth/logout'); identity(await post<Actor>('/auth/guest')); choose(''); setTab('projects') }, '已退出登录')}><LogOut size={18}/></button></>}</div></header>
    {(error || connectionError || notice) && <div className={`pc-toast ${error || connectionError ? 'error' : ''}`} role={error || connectionError ? 'alert' : 'status'}><span>{error || connectionError || notice}</span><button className="pc-icon" aria-label="关闭提示" onClick={() => { setError(''); setNotice(''); setConnectionError('') }}><X size={16}/></button></div>}
    {loading ? <div className="pc-loading"><LoaderCircle className="spin"/>正在打开协作空间…</div> : !actor ? <div className="pc-loading"><p>暂时无法连接网站。</p><button className="pc-secondary" onClick={() => location.reload()}>重新连接</button></div> : !access?.admitted ? <Gate actor={actor} code={code} setCode={setCode} run={run} busy={busy} onIdentity={identity}/> : <div className="pc-workspace">
      <aside className="pc-sidebar"><div className="pc-space-mark"><span><FolderKanban size={23}/></span><div><strong>创作空间</strong><small>从一个想法开始</small></div></div><span className="pc-nav-label">工作空间</span><button className={tab === 'projects' ? 'active' : ''} onClick={() => setTab('projects')}><FolderKanban size={18}/>我的项目<ChevronRight size={15}/></button><button className={tab === 'invitations' ? 'active' : ''} onClick={() => setTab('invitations')}><Users size={18}/>{isAdmin ? '电脑接入与邀请' : '我的电脑与朋友'}<ChevronRight size={15}/></button>
        <div className="pc-sidebar-note"><ShieldCheck size={21}/><strong>安心分享你的想法</strong><p>{viewingDirect ? 'Sub2API 使用项目中的消息和文本附件生成回复。' : '只有你能在网站查看自己的对话、附件和成果。管理员只管理用户与电脑；处理电脑按任务读取必要内容。'}</p></div><div className="pc-worker">{!viewingDirect && <i className={access.worker_online ? 'online' : ''}/>}<span>{access.paused ? '新任务派发已暂停' : viewingDirect ? 'Sub2API 直连' : tab === 'invitations' ? '各台电脑独立接单' : '状态见项目中的处理电脑'}</span></div>
      </aside>
      <main className="pc-main">{code && <div className="pc-toolbar"><span>你收到了一份新的协作邀请。</span><button className="pc-secondary" disabled={busy} onClick={() => void run(async () => { await post('/projects/join', { invitation_code: code }); setCode(''); setTab('invitations') }, '邀请已接受')}>接受新邀请</button><button className="pc-quiet" onClick={() => setCode('')}>忽略</button></div>}<div className="pc-heading"><div><span className="pc-eyebrow">{tab === 'projects' ? 'IDEAS INTO REALITY' : 'MADE FOR COLLABORATION'}</span><h1>{tab === 'projects' ? '项目对话' : '连接电脑，邀请朋友。'}</h1><p>{tab === 'projects' ? '输入需求，添加文件，收到回复后继续聊。' : '先连接自己的 Plus 电脑，再决定让哪些朋友使用。'}</p></div>{tab === 'projects' && <button className="pc-primary" disabled={busy} onClick={() => setCreate(true)}><Plus size={18}/>新建项目</button>}</div>
        {tab === 'invitations' ? <ComputerCenter admin={isAdmin} permitted={!!access.can_host} run={run} busy={busy} tick={tick}/> : <>
          <div className="pc-toolbar"><div>{!viewingDirect && <span className={`pc-dot ${access.worker_online ? 'online' : ''}`}/>}<span>{access.paused ? '队列已暂停，需求仍可提交' : '发送后，回复和成果会自动出现在项目对话中'}</span></div><div>{isAdmin && <button className="pc-quiet" disabled={busy} onClick={() => void run(async () => { await post('/projects/scheduler', { paused: !access.paused }) }, access.paused ? '项目派单已恢复' : '项目派单已暂停')}>{access.paused ? <Play size={14}/> : <Pause size={14}/>} {access.paused ? '恢复项目派单' : '暂停项目派单'}</button>}<button className="pc-icon" aria-label="刷新项目" onClick={() => setTick(v => v + 1)}><RefreshCw size={16}/></button></div></div>
          <div className="pc-board"><section className="pc-project-list" aria-label="项目列表"><div className="pc-list-head"><h2>我的项目</h2><select aria-label="筛选项目状态" value={filter} onChange={e => { setFilter(e.target.value); setOffset(0) }}><option value="">全部状态</option>{Object.entries(statuses).map(([k, v]) => <option value={k} key={k}>{v}</option>)}</select></div>
            {items.map(p => <button className={`pc-project-card ${selected === p.id ? 'selected' : ''}`} key={p.id} onClick={() => choose(p.id)}><div><span className={`pc-badge ${p.status}`}>{statusLabel(p)}</span><span className="pc-card-version">{p.version ? 'V' + p.version : '新项目'}</span></div><h3>{p.title}</h3><p>{p.brief || '进入项目，发送第一条需求'}</p><div className="pc-card-foot"><span>{p.execution_mode === 'sub2api' ? 'Sub2API 直连' : isAdmin ? p.owner : kinds[p.kind]}</span><time>{date(p.updated_at)}</time></div></button>)}
            {!items.length && <div className="pc-list-empty"><FolderKanban size={28}/><p>{filter ? '暂无此状态的项目' : '还没有项目'}</p><span>{filter ? '试试其他筛选条件' : '从右上角新建一个开始'}</span></div>}
            {(offset > 0 || nextOffset !== null) && <div className="pc-pagination"><button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 30))}>上一页</button><span>第 {Math.floor(offset / 30) + 1} 页</span><button disabled={nextOffset === null} onClick={() => setOffset(nextOffset!)}>下一页</button></div>}
          </section>{detail ? <ProjectDetail key={detail.id} project={detail} admin={isAdmin} run={run} busy={busy} onSetup={() => setTab('invitations')} onDelete={() => { setError(''); setDeleteTarget({ id: detail.id, title: detail.title }) }}/> : <section className="pc-welcome"><div className="pc-welcome-art"><span className="pc-orbit"/><span className="pc-paper"><FileText size={35}/><i/><i/><i/></span><span className="pc-spark"><Sparkles size={23}/></span><span className="pc-tick"><Check size={22}/></span></div><span className="pc-eyebrow">A LITTLE IDEA. A REAL PROJECT.</span><h2>{selected ? '正在打开项目' : items.length ? '选一个项目，开始对话。' : '第一个想法，就从这里开始。'}</h2><p>{selected ? '正在读取需求与交付记录。' : '发文字、传文件，AI 的回复和成果都会留在项目里。\n需要修改时，接着聊就可以。'}</p>{!selected && <button className="pc-primary" onClick={() => setCreate(true)}><Plus size={17}/>创建我的项目</button>}<div className="pc-welcome-steps"><span><MessageSquare size={17}/>描述需求</span><ChevronRight size={14}/><span><Clock3 size={17}/>等待制作</span><ChevronRight size={14}/><span><CheckCheck size={17}/>查看成果</span></div></section>}</div>
        </>}
        <footer className="pc-footer"><span>帧间 · 把想法变成作品</span><span>邀请制协作空间</span></footer>
      </main>
    </div>}
    {deleteTarget && <Modal title="删除项目" onClose={() => { if (!busy) { setDeleteTarget(null); setError('') } }}>
      <p style={{ overflowWrap: 'anywhere' }}>删除「<strong>{deleteTarget.title}</strong>」将永久清除本项目的聊天、附件和成果，无法恢复。</p>
      {error && <p className="pc-error" role="alert">{error}</p>}
      <div className="pc-form-foot"><button type="button" autoFocus className="pc-secondary" disabled={busy} onClick={() => { setDeleteTarget(null); setError('') }}>取消</button>
        <button type="button" className="pc-primary" disabled={busy} onClick={deleteProject}><Trash2 size={16}/>{busy ? '正在删除…' : '确认删除'}</button></div>
    </Modal>}
    {create && <Modal title="开启一个新项目" onClose={() => { if (!busy) setCreate(false) }}>{error && <p className="pc-error" role="alert">{error}</p>}<CreateProject onSetup={() => { setCreate(false); setTab('invitations') }} busy={busy} run={run} onCreated={p => { setCreate(false); setFilter(''); setOffset(0); choose(p.id) }}/></Modal>}
  </div>
}
