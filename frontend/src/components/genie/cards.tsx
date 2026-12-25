import { CheckCircle2, ChevronRight, Loader2, ShieldCheck, Wrench, XCircle } from 'lucide-react'
import { DONE, useOrderTracking } from '@/components/genie/useOrderTracking'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from '@/components/ui/card'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import type { DishOption, LineItem, Order, Pending, ToolStep } from '@/types'

export const rupees = (n: number) => `₹${n.toLocaleString('en-IN')}`

function VegMark({ type }: { type: string }) {
  const color = type === 'veg' ? 'border-green-600 bg-green-600' : type === 'egg' ? 'border-amber-500 bg-amber-500' : 'border-red-600 bg-red-600'
  return (
    <span className={`inline-flex size-3.5 items-center justify-center rounded-[3px] border ${color.split(' ')[0]}`}>
      <span className={`size-1.5 rounded-full ${color.split(' ')[1]}`} />
    </span>
  )
}

/** G1: every tool call Genie made, expandable to its arguments and result. */
export function ToolTrace({ steps }: { steps: ToolStep[] }) {
  if (!steps.length) return null
  return (
    <div className="grid min-w-0 grid-cols-1 gap-1">
      {steps.map((s) => (
        <Collapsible key={s.id} className="min-w-0 rounded-md border bg-muted/40 text-xs">
          <CollapsibleTrigger className="group flex w-full min-w-0 items-center gap-2 px-2 py-1.5 text-left">
            <ChevronRight className="size-3 transition-transform group-data-[panel-open]:rotate-90" />
            {s.ok === undefined ? (
              <Loader2 className="size-3.5 animate-spin text-muted-foreground" />
            ) : s.ok ? (
              <CheckCircle2 className="size-3.5 text-green-600" />
            ) : (
              <XCircle className="size-3.5 text-destructive" />
            )}
            <span className="font-mono font-medium">{s.name}</span>
            {s.by === 'app' && (
              <Badge variant="secondary" className="h-4 shrink-0 gap-1 px-1.5 text-[10px]">
                <ShieldCheck className="size-3" /> by app, after your yes
              </Badge>
            )}
            <span className="min-w-0 truncate text-muted-foreground">{s.summary}</span>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <pre className="max-h-64 overflow-auto border-t px-2 py-1.5 font-mono text-[11px] leading-relaxed whitespace-pre-wrap">
              {'args: ' + JSON.stringify(s.args, null, 1)}
              {s.result !== undefined && '\nresult: ' + JSON.stringify(s.result, null, 1)}
            </pre>
          </CollapsibleContent>
        </Collapsible>
      ))}
      <p className="flex items-center gap-1 text-[11px] text-muted-foreground">
        <Wrench className="size-3" /> {steps.length} tool call(s) over MCP
      </p>
    </div>
  )
}

export function OptionCards({
  options,
  disabled,
  onPick,
}: {
  options: DishOption[]
  disabled: boolean
  onPick: (o: DishOption) => void
}) {
  return (
    <div className="grid gap-2 sm:grid-cols-3">
      {options.map((o) => (
        <Card key={o.dish_id} size="sm" className="gap-2">
          <CardHeader>
            <CardTitle className="flex items-start gap-1.5 text-sm leading-snug">
              <span className="mt-0.5">
                <VegMark type={o.veg_type} />
              </span>
              {o.name}
            </CardTitle>
          </CardHeader>
          <CardContent className="grid gap-1 text-xs text-muted-foreground">
            <span>{o.restaurant_name}</span>
            <span>
              {rupees(o.price)} · {o.eta_minutes} min · ★ {o.rating}
              {o.spice_level > 0 && ' · ' + '🌶'.repeat(o.spice_level)}
            </span>
          </CardContent>
          <CardFooter>
            <Button size="sm" className="w-full" disabled={disabled} onClick={() => onPick(o)}>
              Choose
            </Button>
          </CardFooter>
        </Card>
      ))}
    </div>
  )
}

function Items({ items }: { items: LineItem[] }) {
  return (
    <ul className="grid gap-1 text-sm">
      {items.map((i) => (
        <li key={i.dish_id} className="flex justify-between gap-3">
          <span>
            {i.qty} × {i.name}
          </span>
          <span className="tabular-nums">{rupees(i.line_total)}</span>
        </li>
      ))}
    </ul>
  )
}

/** The human-in-the-loop card: nothing is ordered until Confirm (or a typed yes). */
export function ConfirmCard({
  pending,
  active,
  onConfirm,
  onCancel,
  onEdit,
}: {
  pending: Pending
  active: boolean
  onConfirm: () => void
  onCancel: () => void
  onEdit: () => void
}) {
  if (pending.kind === 'cancel_order') {
    return (
      <Card size="sm" className="border-destructive/40">
        <CardContent className="grid gap-2">
          <p className="text-sm font-medium">{pending.question}</p>
          <p className="text-xs text-muted-foreground">Cancelling can't be undone.</p>
        </CardContent>
        {active && (
          <CardFooter className="gap-2">
            <Button size="sm" variant="destructive" onClick={onConfirm}>
              Yes, cancel it
            </Button>
            <Button size="sm" variant="outline" onClick={onCancel}>
              Keep my order
            </Button>
          </CardFooter>
        )}
      </Card>
    )
  }
  if (pending.kind === 'clear_cart') {
    return (
      <Card size="sm" className="border-destructive/40">
        <CardContent className="text-sm font-medium">{pending.question}</CardContent>
        {active && (
          <CardFooter className="gap-2">
            <Button size="sm" variant="destructive" onClick={onConfirm}>
              Clear everything
            </Button>
            <Button size="sm" variant="outline" onClick={onCancel}>
              Keep my cart
            </Button>
          </CardFooter>
        )}
      </Card>
    )
  }
  if (pending.kind === 'ack') {
    return (
      <Card size="sm" className="border-amber-300 bg-amber-50/60">
        <CardContent className="text-sm font-medium">{pending.question}</CardContent>
        {active && (
          <CardFooter className="gap-2">
            <Button size="sm" onClick={onConfirm}>
              Yes, place it
            </Button>
            <Button size="sm" variant="outline" onClick={onCancel}>
              No
            </Button>
          </CardFooter>
        )}
      </Card>
    )
  }
  const p = pending.preview
  return (
    <Card size="sm" className="border-primary/40">
      <CardHeader>
        <CardTitle className="text-sm">Confirm your order · {p.restaurant_name}</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-2">
        <Items items={p.items} />
        <div className="flex justify-between border-t pt-2 text-sm font-semibold">
          <span>Total</span>
          <span>{rupees(p.total)}</span>
        </div>
        <p className="text-xs text-muted-foreground">
          Arrives in about {p.eta_minutes} min · {p.delivery_address}
        </p>
        {pending.question && <p className="text-sm font-medium">{pending.question}</p>}
        {p.warnings.map((w) => (
          <p key={w} className="text-xs text-amber-700">
            ⚠ {w}
          </p>
        ))}
      </CardContent>
      {active ? (
        <CardFooter className="gap-2">
          <Button size="sm" onClick={onConfirm}>
            Confirm order
          </Button>
          <Button size="sm" variant="outline" onClick={onEdit}>
            Edit
          </Button>
          <Button size="sm" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        </CardFooter>
      ) : (
        <CardFooter className="text-xs text-muted-foreground">Answered</CardFooter>
      )}
    </Card>
  )
}

const STEPS = ['PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED']

/** G3: the tracking card in the chat, updated live by the order's event stream. */
export function OrderCard({ order }: { order: Order }) {
  const live = useOrderTracking(order.order_id)
  const status = live?.status ?? order.status
  const step = STEPS.indexOf(status)
  const cancelled = status === 'CANCELLED'
  return (
    <Card size="sm" className={cancelled ? 'border-destructive/40' : 'border-green-300 bg-green-50/60'}>
      <CardContent className="grid gap-2 text-sm">
        <div className="flex items-center justify-between gap-2">
          <span className="font-medium">{order.restaurant_name}</span>
          <Badge variant={cancelled ? 'destructive' : 'default'}>{status.replaceAll('_', ' ')}</Badge>
        </div>
        {!cancelled && (
          <div className="grid grid-cols-5 gap-1" aria-label={`Order status: ${status}`}>
            {STEPS.map((s, i) => (
              <div key={s} className="grid gap-1">
                <div className={`h-1.5 rounded-full ${i <= step ? 'bg-primary' : 'bg-muted-foreground/20'}`} />
                <span className="truncate text-[10px] text-muted-foreground">
                  {s.replaceAll('_', ' ').toLowerCase()}
                </span>
              </div>
            ))}
          </div>
        )}
        <span className="text-xs text-muted-foreground">
          {rupees(order.total)} · order {order.order_id.slice(0, 8)}
          {!DONE.includes(status) &&
            ` · ${live ? live.eta_remaining_minutes : order.eta_minutes} min left`}
        </span>
      </CardContent>
    </Card>
  )
}
