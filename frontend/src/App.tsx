import { useCallback, useEffect, useMemo, useState } from 'react'
import type { FormEvent } from 'react'

type Message = {
  id: number
  role: 'customer' | 'assistant' | 'human'
  content: string
  created_at: string
}

type ConversationSummary = {
  id: number
  awb: string | null
  status: string
  reason: string
  language: string
  brand: string
  created_at: string
  last_message: string
}

type ConversationDetail = ConversationSummary & {
  human: boolean
  messages: Message[]
  timeline_events: Array<{
    id: number
    event_type: string
    details: Record<string, unknown>
    created_at: string
  }>
}

type Metrics = {
  contacted: number
  resolved: number
  rescued?: number
  rescued_pct: number
  median_time_to_resolve_sec: number | null
  cost_per_rescued_inr?: number | null
  definitions: Record<string, string>
}

type ChatData = {
  conversation_id: number
  status: string
  language: string
  messages: Message[]
}

const selectClass =
  "w-full appearance-none rounded-lg border border-slate-200 bg-white bg-[url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%2364748b' stroke-width='2.5' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E\")] bg-[length:12px] bg-[position:right_0.65rem_center] bg-no-repeat py-2 pl-2.5 pr-7 text-xs outline-none focus:border-emerald-600"

async function request<T>(path: string, token?: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  if (init?.body) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const response = await fetch(path, { ...init, headers })
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: string } | null
    throw new Error(body?.detail ?? `Request failed (${response.status})`)
  }
  return response.json() as Promise<T>
}

function timeLabel(value: string) {
  return new Date(value).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
}

function dateLabel(value: string) {
  return new Date(value).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}

function titleCase(value: string) {
  return value.replaceAll('_', ' ').replace(/\b\w/g, (letter) => letter.toUpperCase())
}

function ChatBubble({ message, customerRight = false }: { message: Message; customerRight?: boolean }) {
  const right = customerRight ? message.role === 'customer' : message.role !== 'customer'
  const color = message.role === 'human'
    ? 'bg-violet-100 text-violet-950'
    : message.role === 'assistant'
      ? 'bg-emerald-100 text-slate-800'
      : 'bg-white text-slate-800'
  return (
    <div className={`flex ${right ? 'justify-end' : 'justify-start'}`}>
      <div className={`max-w-[82%] rounded-2xl px-4 py-2.5 shadow-sm ${color} ${right ? 'rounded-br-sm' : 'rounded-bl-sm'}`}>
        <p className="whitespace-pre-wrap text-sm leading-6">{message.content}</p>
        <div className={`mt-1 flex items-center gap-2 text-[10px] ${right ? 'justify-end' : 'justify-start'} text-slate-500`}>
          <span>{message.role === 'human' ? 'Support agent' : message.role === 'assistant' ? 'Dellivery' : 'Customer'}</span>
          <span>{timeLabel(message.created_at)}</span>
        </div>
      </div>
    </div>
  )
}

function CustomerChat({ token }: { token: string }) {
  const [chat, setChat] = useState<ChatData | null>(null)
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)

  const refresh = useCallback(async () => {
    try {
      setChat(await request<ChatData>(`/api/chat/${encodeURIComponent(token)}`))
    } catch (reason) {
      console.error('Unable to load chat:', reason)
    }
  }, [token])

  useEffect(() => {
    void refresh()
    const timer = window.setInterval(() => {
      if (!document.hidden) void refresh()
    }, 3000)
    return () => window.clearInterval(timer)
  }, [refresh])

  async function send(event: FormEvent) {
    event.preventDefault()
    const content = text.trim()
    if (!content || sending) return
    setSending(true)
    try {
      await request(`/api/chat/${encodeURIComponent(token)}/messages`, undefined, {
        method: 'POST',
        body: JSON.stringify({ text: content }),
      })
      setText('')
      await refresh()
    } catch (reason) {
      console.error('Message could not be sent:', reason)
    } finally {
      setSending(false)
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-[#e8eee8] p-0 sm:p-6">
      <section className="flex h-screen w-full max-w-2xl flex-col overflow-hidden bg-[#efeae2] shadow-xl sm:h-[min(860px,92vh)] sm:rounded-2xl">
        <header className="flex items-center gap-3 bg-[#075e54] px-5 py-4 text-white">
          <div className="grid size-10 place-items-center rounded-full bg-white/15 text-lg font-semibold">D</div>
          <div className="min-w-0 flex-1">
            <h1 className="font-semibold">Dellivery Support</h1>
            <p className="text-xs text-emerald-100">{chat?.status === 'human' ? 'A support agent is here' : 'Delivery assistance'}</p>
          </div>
          <span className="rounded-full bg-white/15 px-3 py-1 text-xs">{chat?.language?.toUpperCase() ?? 'CHAT'}</span>
        </header>
        <div className="flex-1 space-y-3 overflow-y-auto bg-[radial-gradient(#d8d1c5_0.7px,transparent_0.7px)] [background-size:18px_18px] px-4 py-5 sm:px-7">
          {chat?.messages.map((message) => <ChatBubble key={message.id} message={message} customerRight />)}
        </div>
        <form onSubmit={send} className="flex items-center gap-2 bg-[#f7f5f0] p-3 sm:p-4">
          <input
            aria-label="Message"
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder="Type a message"
            className="min-w-0 flex-1 rounded-full border border-slate-200 bg-white px-5 py-3 text-sm outline-none focus:border-emerald-600 focus:ring-2 focus:ring-emerald-100"
          />
          <button type="submit" disabled={!text.trim() || sending} className="grid size-11 shrink-0 place-items-center rounded-full bg-[#128c7e] text-white transition hover:bg-[#0b7468] disabled:opacity-45" aria-label="Send message">
            <svg viewBox="0 0 24 24" className="size-5 fill-current" aria-hidden="true"><path d="M2.1 3.2 22 12 2.1 20.8 2 14l14-2L2 10z" /></svg>
          </button>
        </form>
      </section>
    </main>
  )
}

function Login({ onLogin }: { onLogin: (password: string) => Promise<void> }) {
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await onLogin(password)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to sign in')
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="grid min-h-screen place-items-center bg-slate-100 p-5">
      <form onSubmit={submit} className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
        <div className="mb-6 grid size-12 place-items-center rounded-xl bg-emerald-700 text-xl font-bold text-white">D</div>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-950">Ops Console</h1>
        <p className="mt-2 text-sm text-slate-500">Enter your operations password to continue.</p>
        <label className="mt-6 block text-sm font-medium text-slate-700" htmlFor="ops-password">Password</label>
        <input id="ops-password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} className="mt-2 w-full rounded-lg border border-slate-300 px-3 py-2.5 outline-none focus:border-emerald-600 focus:ring-2 focus:ring-emerald-100" />
        {error && <p role="alert" className="mt-3 text-sm text-red-600">{error}</p>}
        <button disabled={!password || busy} className="mt-5 w-full rounded-lg bg-emerald-700 px-4 py-2.5 font-medium text-white hover:bg-emerald-800 disabled:opacity-50">{busy ? 'Checking…' : 'Open console'}</button>
        <p className="mt-4 text-center text-xs text-slate-400">
          Demo password: <code className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-slate-600">helloworld</code>
        </p>
      </form>
    </main>
  )
}

function OpsConsole() {
  const [token, setToken] = useState(() => sessionStorage.getItem('opsToken') ?? '')
  const [metrics, setMetrics] = useState<Metrics | null>(null)
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [detail, setDetail] = useState<ConversationDetail | null>(null)
  const [filters, setFilters] = useState({ status: '', reason: '', language: '', brand: '' })
  const [reply, setReply] = useState('')
  const [loading, setLoading] = useState(false)
  const [demoBusy, setDemoBusy] = useState(false)
  const [demoUrl, setDemoUrl] = useState('')

  const filterQuery = useMemo(() => {
    const params = new URLSearchParams()
    Object.entries(filters).forEach(([key, value]) => { if (value) params.set(key, value) })
    return params.toString()
  }, [filters])

  const login = async (password: string) => {
    await request<Metrics>('/api/ops/metrics', password)
    sessionStorage.setItem('opsToken', password)
    setToken(password)
  }

  const loadList = useCallback(async () => {
    if (!token) return
    setLoading(true)
    try {
      const [list, nextMetrics] = await Promise.all([
        request<ConversationSummary[]>(`/api/ops/conversations${filterQuery ? `?${filterQuery}` : ''}`, token),
        request<Metrics>('/api/ops/metrics', token),
      ])
      setConversations(list)
      setMetrics(nextMetrics)
      setSelectedId((current) => current && list.some((item) => item.id === current) ? current : list[0]?.id ?? null)
    } catch (reason) {
      console.error('Unable to load operations data:', reason)
      const message = reason instanceof Error ? reason.message : ''
      if (message === 'Invalid ops credentials') {
        sessionStorage.removeItem('opsToken')
        setToken('')
      }
    } finally {
      setLoading(false)
    }
  }, [filterQuery, token])

  const loadDetail = useCallback(async () => {
    if (!token || selectedId === null) {
      setDetail(null)
      return
    }
    try {
      setDetail(await request<ConversationDetail>(`/api/ops/conversations/${selectedId}`, token))
    } catch (reason) {
      console.error('Unable to load conversation:', reason)
    }
  }, [selectedId, token])

  useEffect(() => {
    if (!token) return
    void loadList()
    const timer = window.setInterval(() => {
      if (!document.hidden) void loadList()
    }, 15000)
    return () => window.clearInterval(timer)
  }, [loadList, token])

  useEffect(() => {
    void loadDetail()
    if (!token || selectedId === null) return
    const timer = window.setInterval(() => {
      if (!document.hidden) void loadDetail()
    }, 15000)
    return () => window.clearInterval(timer)
  }, [loadDetail, selectedId, token])

  async function toggleHuman() {
    if (!detail) return
    const action = detail.human ? 'handback' : 'takeover'
    try {
      await request(`/api/ops/conversations/${detail.id}/${action}`, token, { method: 'POST' })
      await Promise.all([loadDetail(), loadList()])
    } catch (reason) {
      console.error('Could not change conversation ownership:', reason)
    }
  }

  async function sendReply(event: FormEvent) {
    event.preventDefault()
    if (!detail || !reply.trim()) return
    try {
      await request(`/api/ops/conversations/${detail.id}/reply`, token, {
        method: 'POST',
        body: JSON.stringify({ text: reply.trim() }),
      })
      setReply('')
      await loadDetail()
    } catch (reason) {
      console.error('Reply could not be sent:', reason)
    }
  }

  async function startDemo() {
    const newTab = window.open('about:blank', '_blank')
    if (newTab) newTab.opener = null
    setDemoBusy(true)
    try {
      const demo = await request<{ chat_url: string }>('/api/ops/demo/start', token, { method: 'POST' })
      const chatUrl = new URL(demo.chat_url, window.location.origin).toString()
      if (newTab) newTab.location.href = chatUrl
      else setDemoUrl(chatUrl)
      await loadList()
    } catch (reason) {
      newTab?.close()
      console.error('Could not start demo:', reason)
    } finally {
      setDemoBusy(false)
    }
  }

  if (!token) return <Login onLogin={login} />

  const costDef =
      metrics?.definitions.cost_per_rescued_inr ??
      'Projected Groq paid-tier LLM cost per rescued shipment (~₹0.04, averaging ~261 input and ~312 output tokens per call, 2–3 calls/rescue). Currently ₹0 on free tier. Excludes WhatsApp Business and courier redelivery fees.'

    const cards = metrics ? [
      { key: 'contacted', title: 'Contacted', value: metrics.contacted.toLocaleString(), def: metrics.definitions.contacted },
      { key: 'resolved', title: 'Resolved', value: metrics.resolved.toLocaleString(), def: metrics.definitions.resolved },
      { key: 'rescued_pct', title: 'Rescued', value: `${metrics.rescued_pct}%`, def: metrics.definitions.rescued_pct },
      { key: 'median_time_to_resolve_sec', title: 'Median time to resolve', value: metrics.median_time_to_resolve_sec === null ? '—' : `${Math.round(metrics.median_time_to_resolve_sec)}s`, def: metrics.definitions.median_time_to_resolve_sec },
      {
        key: 'cost_per_rescued_inr',
        title: 'Cost per rescue',
        value: metrics.cost_per_rescued_inr != null
          ? `₹${metrics.cost_per_rescued_inr.toFixed(2)}`
          : '—',
        def: costDef,
      },
    ] : []

  return (
    <main className="min-h-screen bg-slate-100 text-slate-900">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1500px] flex-wrap items-center justify-between gap-4 px-4 py-4 sm:px-7">
          <div className="flex items-center gap-3">
            <div className="grid size-10 place-items-center rounded-xl bg-emerald-700 font-bold text-white">D</div>
            <div><h1 className="text-lg font-semibold">Dellivery <span className="font-normal text-slate-500">/ Ops Console</span></h1><p className="text-xs text-slate-500">NDR rescue operations</p></div>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            {demoUrl && <a href={demoUrl} target="_blank" rel="noreferrer" className="text-sm font-medium text-emerald-700 underline">Open demo chat</a>}
            <button onClick={startDemo} disabled={demoBusy} className="rounded-lg bg-emerald-700 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-emerald-800 disabled:opacity-50">{demoBusy ? 'Starting…' : '＋ Start Demo Conversation'}</button>
          </div>
        </div>
      </header>
      <div className="mx-auto max-w-[1500px] px-4 py-5 sm:px-7 sm:py-7">
        <section className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-5">
          {cards.map((card) => (
            <article key={card.key} title={card.def} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
              <p className="text-xs font-medium text-slate-500 sm:text-sm">
                {card.title}
                <span className="ml-1 cursor-help text-slate-400" aria-label={card.def}>ⓘ</span>
              </p>
              <p className="mt-2 text-3xl font-bold tracking-tight text-slate-950 sm:text-4xl">{card.value}</p>
            </article>
          ))}
        </section>
        <section className="grid gap-4 xl:h-[calc(100vh-220px)] xl:min-h-[580px] xl:grid-cols-[minmax(330px,0.82fr)_minmax(0,1.8fr)]">
          <aside className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm max-xl:max-h-[480px]">
            <div className="border-b border-slate-100 p-4">
              <div className="flex items-center justify-between">
                <h2 className="font-semibold">Conversations</h2>
                <span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs text-slate-600">
                  {loading && conversations.length === 0 ? 'Loading…' : `${conversations.length} active`}
                </span>
              </div>
              <div className="mt-4 grid grid-cols-2 gap-2">
                <select aria-label="Filter by status" value={filters.status} onChange={(event) => setFilters({ ...filters, status: event.target.value })} className={selectClass}>
                  <option value="">Any status</option>
                  {['opened', 'collecting', 'confirming', 'written', 'human', 'closed', 'refused', 'opted_out'].map((value) => <option key={value} value={value}>{titleCase(value)}</option>)}
                </select>
                <select aria-label="Filter by failure reason" value={filters.reason} onChange={(event) => setFilters({ ...filters, reason: event.target.value })} className={selectClass}>
                  <option value="">Any reason</option>
                  {['unreachable', 'wrong_address', 'not_ordered', 'refused'].map((value) => <option key={value} value={value}>{titleCase(value)}</option>)}
                </select>
                <select
                  aria-label="Filter by language" value={filters.language} onChange={(event) => setFilters({ ...filters, language: event.target.value })} className={selectClass}
                >
                  <option value="">Any language</option>
                  {[
                    { value: 'en', label: 'English' },
                    { value: 'hinglish', label: 'Hinglish' },
                    { value: 'hi', label: 'Hindi' },
                    { value: 'ta', label: 'Tamil' },
                    { value: 'ta_latn', label: 'Tamil Latin' },
                  ].map(({ value, label }) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
                <input aria-label="Filter by brand" value={filters.brand} onChange={(event) => setFilters({ ...filters, brand: event.target.value })} placeholder="Brand" className="min-w-0 rounded-lg border border-slate-200 px-2.5 py-2 text-xs outline-none focus:border-emerald-600" />
              </div>
            </div>
            <div className="flex-1 overflow-y-auto">
              {conversations.length === 0 && !loading && <p className="p-6 text-center text-sm text-slate-500">No conversations match these filters.</p>}
              {conversations.map((item) => <button key={item.id} onClick={() => setSelectedId(item.id)} className={`block w-full border-b border-slate-100 px-4 py-4 text-left transition hover:bg-slate-50 ${selectedId === item.id ? 'bg-emerald-50/70' : ''}`}>
                <div className="flex items-start justify-between gap-3"><span className="truncate text-sm font-semibold">Shipment {item.awb ?? `#${item.id}`}</span><span className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold ${item.status === 'human' ? 'bg-violet-100 text-violet-700' : item.status === 'written' ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>{titleCase(item.status)}</span></div>
                <p className="mt-1 truncate text-sm text-slate-600">{item.last_message || 'No messages yet'}</p>
                <p className="mt-2 flex items-center gap-2 text-[11px] text-slate-400"><span>{titleCase(item.reason)}</span><span>·</span><span>{item.language.toUpperCase()}</span><span>·</span><span>{dateLabel(item.created_at)}</span></p>
              </button>)}
            </div>
          </aside>
          <section className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm max-xl:min-h-[520px]">
            {detail ? <>
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-4 py-4 sm:px-6">
                <div><div className="flex flex-wrap items-center gap-2"><h2 className="font-semibold">Shipment {detail.awb ?? `#${detail.id}`}</h2><span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs text-slate-600">{titleCase(detail.reason)}</span></div><p className="mt-1 text-xs text-slate-500">{detail.brand} · {detail.language.toUpperCase()} · Opened {dateLabel(detail.created_at)}</p></div>
                <button onClick={toggleHuman} className={`rounded-lg px-3.5 py-2 text-sm font-semibold ${detail.human ? 'border border-emerald-200 bg-emerald-50 text-emerald-800 hover:bg-emerald-100' : 'bg-slate-900 text-white hover:bg-slate-700'}`}>{detail.human ? 'Hand Back to Agent' : 'Take Over'}</button>
              </div>
              <div className="grid min-h-0 flex-1 lg:grid-cols-[minmax(0,1fr)_250px]">
                <div className="flex min-h-0 flex-1 flex-col border-b border-slate-100 lg:border-b-0 lg:border-r">
                  <div className="flex-1 space-y-4 overflow-y-auto bg-slate-50/70 px-4 py-5 sm:px-6">
                    {detail.messages.map((message) => <ChatBubble key={message.id} message={message} />)}
                    {detail.human && <div className="mx-auto w-fit rounded-full bg-violet-100 px-3 py-1 text-[11px] font-medium text-violet-700">Human agent has taken over — automated replies are paused</div>}
                  </div>
                  {detail.human && <form onSubmit={sendReply} className="flex gap-2 border-t border-slate-100 bg-white p-3 sm:p-4"><input value={reply} onChange={(event) => setReply(event.target.value)} placeholder="Reply to customer…" className="min-w-0 flex-1 rounded-lg border border-slate-200 px-3.5 py-2.5 text-sm outline-none focus:border-emerald-600" /><button disabled={!reply.trim()} className="rounded-lg bg-emerald-700 px-4 py-2.5 text-sm font-semibold text-white hover:bg-emerald-800 disabled:opacity-50">Send</button></form>}
                </div>
                <aside className="min-h-0 overflow-y-auto p-4 sm:p-5">
                  <h3 className="text-sm font-semibold">Shipment timeline</h3>
                  <p className="mt-1 text-xs text-slate-500">Events recorded for this shipment</p>
                  <div className="mt-5 space-y-0">
                    {detail.timeline_events.length === 0 && <p className="text-sm text-slate-400">No shipment events yet.</p>}
                    {detail.timeline_events.map((item) => <div key={item.id} className="relative border-l border-slate-200 pb-5 pl-4 last:pb-0"><span className="absolute -left-[5px] top-1 size-2.5 rounded-full border-2 border-emerald-600 bg-white" /><p className="text-xs font-medium text-slate-800">{titleCase(item.event_type)}</p><p className="mt-1 text-[11px] text-slate-400">{dateLabel(item.created_at)}</p></div>)}
                  </div>
                </aside>
              </div>
            </> : <div className="grid flex-1 place-items-center p-8 text-center"><div><div className="mx-auto grid size-12 place-items-center rounded-full bg-slate-100 text-xl text-slate-400">↗</div><h2 className="mt-4 font-semibold">Select a conversation</h2><p className="mt-1 text-sm text-slate-500">Choose a shipment from the live inbox to view its chat and timeline.</p></div></div>}
          </section>
        </section>
      </div>
    </main>
  )
}

function App() {
  const path = window.location.pathname
  if (path.startsWith('/chat/')) return <CustomerChat token={decodeURIComponent(path.slice('/chat/'.length))} />
  return <OpsConsole />
}

export default App