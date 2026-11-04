import type { Actor, SignalMessage } from './types'

let csrf = ''
export const setActor = (actor: Actor) => { csrf = actor.csrf }

export class ApiError extends Error {
  constructor(message: string, public status: number) { super(message); this.name = 'ApiError' }
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (csrf) headers.set('X-CSRF-Token', csrf)
  if (options.body && typeof options.body === 'string') headers.set('Content-Type', 'application/json')
  let response: Response
  try { response = await fetch('/api/v1' + path, { ...options, headers, credentials: 'same-origin' }) }
  catch { throw new ApiError('网站连接暂时中断，请稍后重试', 0) }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new ApiError(data.message || (response.status === 422 ? '参数格式不正确，请检查输入' : '请求失败，请稍后重试'), response.status)
  }
  return response.json()
}

export class Signals {
  socket: WebSocket | null = null
  listeners = new Set<(event: SignalMessage) => void>()
  stopped = false
  timer = 0
  ping = 0
  connect() {
    this.socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/v1/browser/ws`)
    this.socket.onmessage = e => {
      const message = JSON.parse(e.data) as SignalMessage
      this.listeners.forEach(fn => fn(message))
    }
    this.socket.onopen = () => {
      window.clearInterval(this.ping)
      this.ping = window.setInterval(() => this.send({ type: 'ping' }), 20000)
    }
    this.socket.onclose = () => {
      window.clearInterval(this.ping)
      if (!this.stopped) this.timer = window.setTimeout(() => this.connect(), 2000)
    }
  }
  async ready() {
    const start = Date.now()
    while (this.socket?.readyState !== WebSocket.OPEN) {
      if (Date.now() - start > 12000 || this.stopped) throw new Error('状态连接暂时不可用，请重试')
      await new Promise(resolve => setTimeout(resolve, 100))
    }
  }
  send(message: SignalMessage) {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(message))
  }
  stop() { this.stopped = true; clearTimeout(this.timer); clearInterval(this.ping); this.socket?.close() }
}
