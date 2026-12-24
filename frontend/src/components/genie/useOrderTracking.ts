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
    const open = () =>
      streamGet(
        `/api/orders/${orderId}/stream`,
        (event, data) => {
          if (event !== 'status') return
          last.current = data.status
          setTracking(data)
        },
        ctrl.signal,
      )
        .catch(() => {})
        .finally(() => {
          if (!ctrl.signal.aborted && !DONE.includes(last.current ?? '')) {
            retry = setTimeout(open, 3000)
          }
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
