import { ShoppingBag } from 'lucide-react'

import { rupees } from '@/components/genie/cards'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import type { Cart } from '@/types'

/** Live cart: updated by every cart event Genie's tool calls produce. */
export function CartPanel({ cart }: { cart: Cart | null }) {
  return (
    <Card size="sm">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-sm">
          <ShoppingBag className="size-4 text-primary" /> Your cart
        </CardTitle>
      </CardHeader>
      <CardContent className="grid gap-2 text-sm">
        {!cart || !cart.items.length ? (
          <p className="text-muted-foreground">Empty. Ask Genie for something.</p>
        ) : (
          <>
            <p className="font-medium">{cart.restaurant_name}</p>
            <ul className="grid gap-1">
              {cart.items.map((i) => (
                <li key={i.dish_id} className="flex justify-between gap-2">
                  <span>
                    {i.qty} × {i.name}
                  </span>
                  <span className="tabular-nums">{rupees(i.line_total)}</span>
                </li>
              ))}
            </ul>
            <div className="flex justify-between border-t pt-2 font-semibold">
              <span>Subtotal</span>
              <span>{rupees(cart.subtotal)}</span>
            </div>
            {cart.eta_minutes && (
              <p className="text-xs text-muted-foreground">About {cart.eta_minutes} min</p>
            )}
            {cart.warnings.map((w) => (
              <p key={w} className="text-xs text-amber-700">
                ⚠ {w}
              </p>
            ))}
          </>
        )}
        {cart && (
          <p className="text-xs text-muted-foreground">Delivering to {cart.delivery_address}</p>
        )}
      </CardContent>
    </Card>
  )
}
