import { Bike } from 'lucide-react'
import { useEffect, useState } from 'react'

import { api } from '@/api'
import { rupees } from '@/components/genie/cards'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import type { Tracking } from '@/types'

const DONE = ['DELIVERED', 'CANCELLED']
const label = (s: string) => s.replaceAll('_', ' ').toLowerCase()
const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** The latest order with its timeline (G3). Status is computed from timestamps on the server,
 * so a poll every 15 s is cheap; it stops once the order is delivered or cancelled. */
export function OrderPanel({ orderId, refreshKey }: { orderId: string; refreshKey: number }) {
  const [t, setT] = useState<Tracking | null>(null)

  useEffect(() => {
    let stop = false
    let timer: ReturnType<typeof setTimeout>
    const load = () =>
      api<Tracking>(`/api/orders/${orderId}`)
        .then((next) => {
          if (stop) return
          setT(next)
          if (!DONE.includes(next.status)) timer = setTimeout(load, 15000)
        })
        .catch(() => {})
    load()
    return () => {
      stop = true
      clearTimeout(timer)
    }
  }, [orderId, refreshKey])

  if (!t) return null
  return (
    <Card size="sm">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-sm">
          <Bike className="size-4 text-primary" /> Your order
          <Badge className="ml-auto">{label(t.status)}</Badge>
        </CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3 text-sm">
        <div>
          <p className="font-medium">{t.restaurant_name}</p>
          <p className="text-xs text-muted-foreground">
            {t.items.map((i) => `${i.qty} × ${i.name}`).join(', ')} · {rupees(t.total)}
          </p>
          {!DONE.includes(t.status) && (
            <p className="mt-1 text-xs font-medium">About {t.eta_remaining_minutes} min left</p>
          )}
        </div>
        <ol className="grid gap-1.5">
          {t.timeline.map((step) => (
            <li key={step.status} className="flex items-center gap-2 text-xs">
              <span
                className={`size-2 rounded-full ${
                  step.status === 'CANCELLED'
                    ? 'bg-destructive'
                    : step.reached
                      ? 'bg-primary'
                      : 'bg-muted-foreground/30'
                }`}
              />
              <span className={step.reached ? '' : 'text-muted-foreground'}>{label(step.status)}</span>
              <span className="ml-auto tabular-nums text-muted-foreground">{clock(step.at)}</span>
            </li>
          ))}
        </ol>
        <p className="text-[11px] text-muted-foreground">
          {t.cancellable ? 'You can still cancel: ask Genie.' : `Order ${t.order_id.slice(0, 8)}`}
        </p>
      </CardContent>
    </Card>
  )
}

/** Every order the user has placed, newest first; click one to see it in the panel above. */
export function OrderHistory({
  orders,
  selected,
  onSelect,
}: {
  orders: Tracking[]
  selected: string | null
  onSelect: (orderId: string) => void
}) {
  if (!orders.length) return null
  return (
    <Card size="sm">
      <CardHeader>
        <CardTitle className="text-sm">Past orders</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-1">
        {orders.map((o) => (
          <button
            key={o.order_id}
            onClick={() => onSelect(o.order_id)}
            className={`grid rounded-md px-2 py-1.5 text-left text-xs hover:bg-muted ${
              o.order_id === selected ? 'bg-muted' : ''
            }`}
          >
            <span className="flex justify-between gap-2 font-medium">
              <span className="truncate">{o.restaurant_name}</span>
              <span className="tabular-nums">{rupees(o.total)}</span>
            </span>
            <span className="truncate text-muted-foreground">
              {o.items.map((i) => `${i.qty} × ${i.name}`).join(', ')}
            </span>
            <span className="text-muted-foreground">
              {label(o.status)} · {new Date(o.placed_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}
            </span>
          </button>
        ))}
      </CardContent>
    </Card>
  )
}
