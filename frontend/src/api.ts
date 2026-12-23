const TOKEN_KEY = 'twiggy_token'

export const getToken = () => localStorage.getItem(TOKEN_KEY)
export const setToken = (token: string | null) =>
  token ? localStorage.setItem(TOKEN_KEY, token) : localStorage.removeItem(TOKEN_KEY)

function headers(json: boolean): Record<string, string> {
  const h: Record<string, string> = json ? { 'Content-Type': 'application/json' } : {}
  const token = getToken()
  if (token) h.Authorization = `Bearer ${token}`
  return h
}

function errorMessage(body: { detail?: unknown; message?: string }, status: number): string {
  if (typeof body.detail === 'string') return body.detail
  if (Array.isArray(body.detail)) return body.detail.map((d) => d.msg).join('; ')
  return body.message ?? `Request failed (${status})`
}

export async function api<T>(path: string, method = 'GET', json?: unknown): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: headers(json !== undefined),
    body: json === undefined ? undefined : JSON.stringify(json),
  })
  if (!r.ok) throw new Error(errorMessage(await r.json().catch(() => ({})), r.status))
  return r.json()
}

/** POST /api/chat and call onEvent for each server-sent event as it arrives. */
export async function streamChat(
  body: { message: string; thread_id: string; action?: 'confirm' | 'cancel' },
  onEvent: (event: string, data: any) => void,
) {
  const r = await fetch('/api/chat', {
    method: 'POST',
    headers: headers(true),
    body: JSON.stringify(body),
  })
  if (!r.ok || !r.body) throw new Error(errorMessage(await r.json().catch(() => ({})), r.status))
  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += value.replace(/\r\n/g, '\n')
    let end
    while ((end = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, end)
      buffer = buffer.slice(end + 2)
      let event = 'message'
      const data: string[] = []
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) data.push(line.slice(5).trimStart())
      }
      if (data.length) onEvent(event, JSON.parse(data.join('\n')))
    }
  }
}
