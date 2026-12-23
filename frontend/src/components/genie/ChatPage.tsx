import { SendHorizontal, Sparkles } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { api, streamChat } from '@/api'
import { CartPanel } from '@/components/genie/CartPanel'
import { ConfirmCard, OptionCards, OrderCard, ToolTrace, rupees } from '@/components/genie/cards'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { Cart, DishOption, Entry, Pending, Profile } from '@/types'

type Assistant = Extract<Entry, { role: 'assistant' }>

const EXAMPLES = [
  'Something spicy under ₹300 that arrives in 30 minutes',
  'Chicken biryani for two',
  'A dessert under ₹150',
  "Where's my order?",
]

const newThread = () => crypto.randomUUID().replaceAll('-', '').slice(0, 16)

export function ChatPage({ me, threadKey }: { me: Profile; threadKey: number }) {
  const storageKey = `twiggy_thread_${me.id}`
  const [thread, setThread] = useState(() => localStorage.getItem(storageKey) ?? newThread())
  const [entries, setEntries] = useState<Entry[]>([])
  const [cart, setCart] = useState<Cart | null>(null)
  const [pending, setPending] = useState<Pending | null>(null)
  const [busy, setBusy] = useState(false)
  const [input, setInput] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  // "New chat" in the header bumps threadKey (a remount, e.g. back from Profile, keeps the chat).
  const appliedKey = useRef(threadKey)
  useEffect(() => {
    if (threadKey !== appliedKey.current) {
      appliedKey.current = threadKey
      setThread(newThread())
      setEntries([])
      setPending(null)
    }
  }, [threadKey])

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
  }, [thread, storageKey])

  useEffect(() => bottomRef.current?.scrollIntoView({ behavior: 'smooth' }), [entries])

  function updateLast(change: (a: Assistant) => Assistant) {
    setEntries((es) => {
      const last = es[es.length - 1]
      if (last?.role !== 'assistant') return es
      return [...es.slice(0, -1), change(last)]
    })
  }

  async function send(text: string, action?: 'confirm' | 'cancel', shown?: string) {
    if (busy || (!text.trim() && !action)) return
    setBusy(true)
    setPending(null)
    setInput('')
    setEntries((es) => [
      ...es,
      { role: 'user', text: shown ?? text },
      { role: 'assistant', text: '', tools: [] },
    ])
    try {
      await streamChat({ message: text, thread_id: thread, action }, (event, data) => {
        if (event === 'token') updateLast((a) => ({ ...a, text: a.text + data.text }))
        else if (event === 'tool_call') updateLast((a) => ({ ...a, tools: [...a.tools, data] }))
        else if (event === 'tool_result')
          updateLast((a) => ({
            ...a,
            tools: a.tools.map((t) => (t.id === data.id ? { ...t, ...data } : t)),
          }))
        else if (event === 'cart') setCart(data)
        else if (event === 'options') updateLast((a) => ({ ...a, options: data }))
        else if (event === 'confirm') {
          updateLast((a) => ({ ...a, pending: data }))
          setPending(data)
        } else if (event === 'order') updateLast((a) => ({ ...a, order: data }))
        else if (event === 'error') updateLast((a) => ({ ...a, error: data.message }))
      })
    } catch (err) {
      updateLast((a) => ({ ...a, error: (err as Error).message }))
    } finally {
      setBusy(false)
      inputRef.current?.focus()
    }
  }

  const pick = (o: DishOption) =>
    send(`I'll take ${o.name} (${o.dish_id}) from ${o.restaurant_name}`, undefined, `${o.name}, please`)

  return (
    <div className="grid min-h-0 flex-1 lg:grid-cols-[1fr_320px]">
      <div className="flex min-h-0 flex-col">
        <div className="flex-1 overflow-y-auto px-4 py-6">
          <div className="mx-auto grid max-w-2xl gap-4">
            {!entries.length && (
              <div className="grid gap-3 py-10 text-center">
                <Sparkles className="mx-auto size-8 text-primary" />
                <p className="text-lg font-medium">Hi {me.name ?? 'there'}, what are you craving?</p>
                <p className="text-sm text-muted-foreground">
                  {me.diet} · {me.allergens.length ? `no ${me.allergens.join(', ')}` : 'no allergens'}
                  {me.default_budget ? ` · budget ${rupees(me.default_budget)}` : ''} · {me.city}
                </p>
                <div className="flex flex-wrap justify-center gap-2 pt-2">
                  {EXAMPLES.map((e) => (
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
                <div key={i} className="grid max-w-[95%] gap-2">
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
                      onConfirm={() => send('', 'confirm', 'Confirm')}
                      onCancel={() => send('', 'cancel', 'Cancel')}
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
            <div ref={bottomRef} />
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
            <Button type="submit" size="icon-lg" className="size-10" disabled={busy || !input.trim()}>
              <SendHorizontal />
            </Button>
          </div>
          {cart && cart.items.length > 0 && (
            <p className="mx-auto mt-2 max-w-2xl text-xs text-muted-foreground lg:hidden">
              Cart: {cart.item_count} item(s) · {rupees(cart.subtotal)} · {cart.restaurant_name}
            </p>
          )}
        </form>
      </div>
      <aside className="hidden overflow-y-auto border-l bg-muted/30 p-4 lg:block">
        <CartPanel cart={cart} />
      </aside>
    </div>
  )
}
