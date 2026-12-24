import { useEffect, useRef, useState } from 'react'

import { streamGet } from '@/api'
import type { Tracking } from '@/types'

export const DONE = ['DELIVERED', 'CANCELLED']

/** Live order status (G3) from GET /api/orders/{id}/stream. The server pushes a `status` event
 * when anything changes and ends the stream once the order is delivered or cancelled; if the
 * connection drops earlier (a redeploy, a flaky network), this reconnects. */
export function useOrderTracking(orderId: string | null, refreshKey = 0): Tracking | null {
  const [tracking, setTracking] = useState<Tracking | null>(null)
  const last = useRef<string | null>(null)

  useEffect(() => {
    if (!orderId) return
    const ctrl = new AbortController()
    let retry: ReturnType<typeof setTimeout> | undefined
    let attempts = 0
    let stop = false // the server said no (not your order, logged out): don't keep asking
    const open = () =>
      streamGet(
        `/api/orders/${orderId}/stream`,
        (event, data) => {
          if (event === 'error') stop = true
          if (event !== 'status') return
          attempts = 0
          last.current = data.status
          setTracking(data)
        },
        ctrl.signal,
      )
        .catch((e) => {
          if (!(e instanceof TypeError)) stop = true // an HTTP error, not a dropped connection
        })
        .finally(() => {
          if (ctrl.signal.aborted || stop || DONE.includes(last.current ?? '')) return
          if (attempts >= 10) return // give up quietly; the order card keeps its last status
          retry = setTimeout(open, Math.min(3000 * 2 ** attempts, 30000))
          attempts += 1
        })
    last.current = null
    open()
    return () => {
      ctrl.abort()
      clearTimeout(retry)
    }
  }, [orderId, refreshKey])

  return tracking
}
