import {
  CloudRain,
  Clock,
  Mic,
  MessageSquarePlus,
  Repeat2,
  SendHorizontal,
  Snowflake,
  Sparkles,
  Sun,
  Volume2,
  VolumeX,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { api, streamChat } from '@/api'
import { CartPanel } from '@/components/genie/CartPanel'
import { OrderHistory, OrderPanel } from '@/components/genie/OrderPanel'
import { canListen, speak, speechProblem, useMic } from '@/components/genie/voice'
import { ConfirmCard, OptionCards, OrderCard, ToolTrace, rupees } from '@/components/genie/cards'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type {
  Cart,
  DishOption,
  Entry,
  Moment,
  Pending,
  Profile,
  ThreadSummary,
  Tracking,
  Usual,
} from '@/types'

type Assistant = Extract<Entry, { role: 'assistant' }>

const FEEL_ICON = { cold: Snowflake, hot: Sun, rainy: CloudRain, mild: Clock }

// Suggestions on a new chat: the first fits the time and weather (from /api/now; Genie gets the
// same in its prompt), else the hour alone.
function examplesNow(moment: Moment | null): string[] {
  const hour = Number(
    new Intl.DateTimeFormat('en-IN', { hour: 'numeric', hourCycle: 'h23', timeZone: 'Asia/Kolkata' }).format(new Date()),
  )
  const meal = moment?.example ??
    (hour >= 5 && hour < 11
      ? 'Idli or dosa for breakfast under ₹200'
      : hour >= 11 && hour < 15
        ? 'A light veg lunch under ₹300'
        : hour >= 15 && hour < 19
          ? 'A spicy evening snack under ₹150'
          : hour >= 19 && hour < 23
            ? 'Chicken biryani for two'
            : 'Something quick that arrives in 30 minutes')
  return [meal, 'Something spicy under ₹300 that arrives in 30 minutes', 'kuch meetha chahiye 200 tak', "Where's my order?"]
}

/** The id a card's buttons are bound to: the server refuses a click from a stale card. */
function cardId(p?: Pending): string | undefined {
  if (!p) return undefined
  if (p.kind === 'cancel_order') return p.order.order_id
  if (p.kind === 'clear_cart') return p.card_id
  if (p.kind === 'ack') return p.confirmation_id
  return p.preview.confirmation_id
}

const newThread = () => crypto.randomUUID().replaceAll('-', '').slice(0, 16)

export function ChatPage({ me, threadKey }: { me: Profile; threadKey: number }) {
  const storageKey = `twiggy_thread_${me.id}`
  const [thread, setThread] = useState(() => localStorage.getItem(storageKey) ?? newThread())
  const [entries, setEntries] = useState<Entry[]>([])
  const [cart, setCart] = useState<Cart | null>(null)
  const [pending, setPending] = useState<Pending | null>(null)
  const [orderId, setOrderId] = useState<string | null>(null)
  const [orderRefresh, setOrderRefresh] = useState(0)
  const [orders, setOrders] = useState<Tracking[]>([])
  const [threads, setThreads] = useState<ThreadSummary[]>([])
  const [usual, setUsual] = useState<Usual | null>(null)
  const [moment, setMoment] = useState<Moment | null>(null)
  const [request, setRequest] = useState<string[]>([]) // constraints said in this chat
  const [speakOn, setSpeakOn] = useState(() => localStorage.getItem('twiggy_speak') === '1')
  const [voiceNote, setVoiceNote] = useState('')
  const mic = useMic((text) => send(text), setVoiceNote)
  const [busy, setBusy] = useState(false)
  const [input, setInput] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)

  const loadThreads = () =>
    api<ThreadSummary[]>('/api/chat/threads').then(setThreads).catch(() => {})

  function startNewChat() {
    if (busy) return
    setThread(newThread())
    setEntries([])
    setPending(null)
    setRequest([])
  }

  function openThread(id: string) {
    if (!busy && id !== thread) setThread(id)
  }

  // "New chat" in the header (small screens) bumps threadKey; a remount keeps the chat.
  const appliedKey = useRef(threadKey)
  useEffect(() => {
    if (threadKey !== appliedKey.current) {
      appliedKey.current = threadKey
      startNewChat()
    }
  }, [threadKey])

  useEffect(() => {
    loadThreads()
  }, [])

  // Order history and "your usual" (G2): on load and whenever an order is placed or cancelled.
  useEffect(() => {
    api<Tracking[]>('/api/orders').then(setOrders).catch(() => {})
    api<{ usual: Usual | null }>('/api/memory')
      .then((m) => setUsual(m.usual))
      .catch(() => {})
  }, [orderRefresh])

  // Time and weather for the new-chat screen, refreshed with each new chat.
  useEffect(() => {
    api<Moment>('/api/now').then(setMoment).catch(() => setMoment(null))
  }, [thread])

  useEffect(() => {
    localStorage.setItem(storageKey, thread)
    api<{ messages: { role: 'user' | 'assistant'; text: string }[]; pending: Pending | null }>(
      `/api/chat/history?thread_id=${thread}`,
    )
      .then((h) => {
        const restored: Entry[] = h.messages.map((m) =>
          m.role === 'user'
            ? { role: 'user', text: m.text }
            : { role: 'assistant', text: m.text, tools: [] },
        )
        if (h.pending) restored.push({ role: 'assistant', text: '', tools: [], pending: h.pending })
        setEntries(restored)
        setPending(h.pending)
      })
      .catch(() => {})
    api<Cart>('/api/cart').then(setCart).catch(() => {})
    api<{ order_id: string }>('/api/orders/latest')
      .then((o) => setOrderId(o.order_id))
      .catch(() => {}) // 404: no orders yet
  }, [thread, storageKey])

  // Scroll only the message list, never the page: scrollIntoView also moved the whole page on
  // phones (input bar left mid-screen). Braces matter too: an effect must not return a value.
  useEffect(() => {
    const list = scrollRef.current
    if (list) list.scrollTo({ top: list.scrollHeight, behavior: 'smooth' })
  }, [entries])

  // The chat page never scrolls as a whole; if the on-screen keyboard left it shifted, put it back.
  useEffect(() => {
    const viewport = window.visualViewport
    if (!viewport) return
    const reset = () => {
      if (window.scrollY !== 0) window.scrollTo(0, 0)
    }
    viewport.addEventListener('resize', reset)
    return () => viewport.removeEventListener('resize', reset)
  }, [])

  function updateLast(change: (a: Assistant) => Assistant) {
    setEntries((es) => {
      const last = es[es.length - 1]
      if (last?.role !== 'assistant') return es
      return [...es.slice(0, -1), change(last)]
    })
  }

  async function send(text: string, action?: 'confirm' | 'cancel', shown?: string, expects?: string) {
    if (busy || (!text.trim() && !action)) return
    setBusy(true)
    setPending(null)
    setInput('')
    setEntries((es) => [
      ...es,
      { role: 'user', text: shown ?? text },
      { role: 'assistant', text: '', tools: [] },
    ])
    let spoken = '' // what the speaker reads out: the reply, then any question on a card
    try {
      await streamChat({ message: text, thread_id: thread, action, expects }, (event, data) => {
        if (event === 'token') spoken += data.text
        if (event === 'confirm' && data.question) spoken += ` ${data.question}`
        if (event === 'token') updateLast((a) => ({ ...a, text: a.text + data.text }))
        else if (event === 'tool_call') updateLast((a) => ({ ...a, tools: [...a.tools, data] }))
        else if (event === 'tool_result') {
          updateLast((a) => ({
            ...a,
            tools: a.tools.map((t) => (t.id === data.id ? { ...t, ...data } : t)),
          }))
          if (data.ok && ['track_order', 'cancel_order'].includes(data.name)) {
            setOrderId(data.result.order_id)
            setOrderRefresh((n) => n + 1)
          }
        }
        else if (event === 'cart') setCart(data)
        else if (event === 'options') updateLast((a) => ({ ...a, options: data }))
        else if (event === 'confirm') {
          updateLast((a) => ({ ...a, pending: data }))
          setPending(data)
        } else if (event === 'order') {
          updateLast((a) => ({ ...a, order: data }))
          setOrderId(data.order_id)
          setOrderRefresh((n) => n + 1)
        }
        else if (event === 'error') updateLast((a) => ({ ...a, error: data.message }))
        else if (event === 'constraints') setRequest(data.labels)
      })
    } catch {
      // The connection dropped mid-answer. The server state is safe: reload the cart and any
      // confirmation card that was already waiting, so the user can carry on.
      updateLast((a) => ({ ...a, error: 'Connection lost. Your cart and orders are safe.' }))
      api<{ pending: Pending | null }>(`/api/chat/history?thread_id=${thread}`)
        .then((h) => {
          if (!h.pending) return
          updateLast((a) => ({ ...a, pending: h.pending ?? undefined }))
          setPending(h.pending)
        })
        .catch(() => {})
      api<Cart>('/api/cart').then(setCart).catch(() => {})
    } finally {
      setBusy(false)
      if (speakOn) speak(spoken)
      loadThreads()
      inputRef.current?.focus()
    }
  }

  const pick = (o: DishOption) =>
    // Language-neutral on purpose: the conversation's language (English or Hinglish) stays.
    send(`${o.name} (${o.dish_id}), ${o.restaurant_name}`, undefined, o.name)

  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[240px_minmax(0,1fr)_320px]">
      <aside className="hidden min-h-0 flex-col border-r bg-muted/30 lg:flex">
        <div className="p-3">
          <Button variant="outline" className="w-full" onClick={startNewChat} disabled={busy}>
            <MessageSquarePlus /> New chat
          </Button>
        </div>
        <p className="px-4 pb-1 text-xs font-medium text-muted-foreground">Your chats</p>
        <nav className="grid min-h-0 flex-1 content-start gap-0.5 overflow-y-auto px-2 pb-3">
          {threads.map((t) => (
            <button
              key={t.thread_id}
              title={t.title}
              onClick={() => openThread(t.thread_id)}
              className={`grid rounded-md px-2 py-1.5 text-left text-sm hover:bg-muted ${
                t.thread_id === thread ? 'bg-muted font-medium' : ''
              }`}
            >
              <span className="truncate">{t.title}</span>
              <span className="text-[11px] font-normal text-muted-foreground">
                {new Date(t.updated_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}
              </span>
            </button>
          ))}
          {!threads.length && <p className="px-2 text-xs text-muted-foreground">No chats yet.</p>}
        </nav>
      </aside>
      <div className="flex min-h-0 min-w-0 flex-col">
        <div ref={scrollRef} className="flex-1 overflow-y-auto overscroll-contain px-4 py-6">
          {/* What the user asked for in this chat. Sticky inside the list, so showing or clearing
              it never moves the input bar. */}
          {request.length > 0 && (
            <div
              className="sticky -top-6 z-10 -mx-4 -mt-6 mb-4 flex flex-wrap gap-1 border-b bg-background px-4 py-2 text-[11px]"
              aria-label="This request"
            >
              <span className="text-muted-foreground">This request:</span>
              {request.map((label) => (
                <span key={label} className="rounded-full bg-muted px-2 py-0.5">
                  {label.replace(' (said in this chat)', '')}
                </span>
              ))}
            </div>
          )}
          <div className="mx-auto grid w-full max-w-2xl grid-cols-1 gap-4">
            {!entries.length && (
              <div className="grid gap-3 py-10 text-center">
                <Sparkles className="mx-auto size-8 text-primary" />
                <p className="text-lg font-medium">Hi {me.name ?? 'there'}, what are you craving?</p>
                <p className="text-sm text-muted-foreground">
                  {me.diet} · {me.allergens.length ? `no ${me.allergens.join(', ')}` : 'no allergens'}
                  {me.avoid.length ? ` · avoiding ${me.avoid.join(', ')}` : ''}
                  {me.default_budget ? ` · budget ${rupees(me.default_budget)}` : ''} · {me.city}
                </p>
                <p className="flex h-5 items-center justify-center gap-1.5 text-sm text-muted-foreground">
                  {moment && <MomentLine moment={moment} />}
                </p>
                {usual?.restaurant_open && (
                  <div>
                    <Button
                      onClick={() =>
                        send(
                          `Order my usual: ${usual.qty} x ${usual.name} (${usual.dish_id}) from ${usual.restaurant_name}`,
                          undefined,
                          usual.kind === 'usual' ? 'My usual, please' : 'Same as last time, please',
                        )
                      }
                    >
                      <Repeat2 />
                      {usual.kind === 'usual' ? 'Your usual' : 'Order again'}: {usual.qty} ×{' '}
                      {usual.name} from {usual.restaurant_name}
                    </Button>
                  </div>
                )}
                <div className="flex flex-wrap justify-center gap-2 pt-2">
                  {examplesNow(moment).map((e) => (
                    <Button key={e} variant="outline" size="sm" onClick={() => send(e)}>
                      {e}
                    </Button>
                  ))}
                </div>
              </div>
            )}
            {entries.map((e, i) =>
              e.role === 'user' ? (
                <div key={i} className="ml-auto max-w-[80%] rounded-2xl rounded-br-sm bg-primary px-3.5 py-2 text-sm text-primary-foreground">
                  {e.text}
                </div>
              ) : (
                <div key={i} className="grid min-w-0 max-w-[95%] grid-cols-1 gap-2">
                  <ToolTrace steps={e.tools} />
                  {e.text && <div className="text-sm leading-relaxed whitespace-pre-wrap">{e.text}</div>}
                  {busy && i === entries.length - 1 && !e.text && !e.tools.length && (
                    <div className="text-sm text-muted-foreground">Genie is thinking…</div>
                  )}
                  {e.options && (
                    <OptionCards options={e.options.options} disabled={busy} onPick={pick} />
                  )}
                  {e.pending && (
                    <ConfirmCard
                      pending={e.pending}
                      active={!busy && pending === e.pending}
                      onConfirm={() =>
                        send(
                          '',
                          'confirm',
                          e.pending?.kind === 'cancel_order'
                            ? 'Yes, cancel it'
                            : e.pending?.kind === 'clear_cart'
                              ? 'Clear everything'
                              : 'Confirm',
                          cardId(e.pending),
                        )
                      }
                      onCancel={() =>
                        send(
                          '',
                          'cancel',
                          e.pending?.kind === 'cancel_order'
                            ? 'Keep my order'
                            : e.pending?.kind === 'clear_cart'
                              ? 'Keep my cart'
                              : 'Cancel',
                          cardId(e.pending),
                        )
                      }
                      onEdit={() => {
                        setInput('')
                        inputRef.current?.focus()
                      }}
                    />
                  )}
                  {e.order && <OrderCard order={e.order} />}
                  {e.error && <p className="text-sm text-destructive">{e.error}</p>}
                </div>
              ),
            )}
          </div>
        </div>
        <form
          className="border-t bg-background p-3"
          onSubmit={(e) => {
            e.preventDefault()
            send(input)
          }}
        >
          <div className="mx-auto flex max-w-2xl gap-2">
            <Input
              ref={inputRef}
              className="h-10"
              placeholder={pending ? 'Say yes to order, or tell me what to change…' : 'Ask Genie…'}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              disabled={busy}
            />
            {/* Always shown: where the browser can't do it, a tap says why instead of nothing. */}
            <Button
              type="button"
              variant={mic.listening ? 'destructive' : 'outline'}
              size="icon-lg"
              className={`size-10 ${mic.listening ? 'animate-pulse' : ''} ${canListen ? '' : 'opacity-50'}`}
              title={mic.listening ? 'Listening… tap to stop' : 'Speak (yes / haan works too)'}
              aria-label="Speak your message"
              disabled={busy}
              onClick={() => {
                setVoiceNote('')
                if (mic.listening) mic.stop()
                else mic.start()
              }}
            >
              <Mic />
            </Button>
            <Button
              type="button"
              variant="outline"
              size="icon-lg"
              className="size-10"
              title={speakOn ? 'Reading replies aloud: tap to stop' : 'Read replies aloud'}
              aria-label="Read replies aloud"
              aria-pressed={speakOn}
              onClick={async () => {
                setVoiceNote('')
                if (speakOn) {
                  setSpeakOn(false)
                  localStorage.setItem('twiggy_speak', '0')
                  window.speechSynthesis?.cancel()
                  return
                }
                const problem = await speechProblem()
                if (problem) return setVoiceNote(problem)
                setSpeakOn(true)
                localStorage.setItem('twiggy_speak', '1')
                speak('Okay, I will read my replies aloud.')
              }}
            >
              {speakOn ? <Volume2 /> : <VolumeX />}
            </Button>
            <Button type="submit" size="icon-lg" className="size-10" disabled={busy || !input.trim()}>
              <SendHorizontal />
            </Button>
          </div>
          {/* One status line whose space is always kept, so nothing under the input box can
              make the bar jump (it used to appear and vanish with the cart). */}
          <p className="mx-auto mt-2 min-h-4 max-w-2xl text-xs leading-4 text-muted-foreground" role="status">
            {mic.asking ? (
              'Allow the microphone when your browser asks…'
            ) : mic.listening ? (
              'Listening… speak now (Indian English or Hinglish).'
            ) : voiceNote ? (
              voiceNote
            ) : cart && cart.items.length > 0 ? (
              <span className="lg:hidden">
                Cart: {cart.item_count} item(s) · {rupees(cart.subtotal)} · {cart.restaurant_name}
              </span>
            ) : null}
          </p>
        </form>
      </div>
      <aside className="hidden overflow-y-auto border-l bg-muted/30 p-4 lg:grid lg:content-start lg:gap-4">
        <CartPanel cart={cart} />
        {orderId && <OrderPanel orderId={orderId} refreshKey={orderRefresh} />}
        <OrderHistory orders={orders} selected={orderId} onSelect={setOrderId} />
      </aside>
    </div>
  )
}

function MomentLine({ moment }: { moment: Moment }) {
  const Icon = FEEL_ICON[moment.feel]
  return (
    <>
      <Icon className="size-4 shrink-0" aria-hidden />
      <span className="truncate">{moment.headline}</span>
    </>
  )
}
