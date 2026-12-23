import { useState } from 'react'

import { api } from '@/api'
import { emptyProfile, ProfileFields, toApi } from '@/components/ProfileFields'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import type { Profile } from '@/types'

type AuthResponse = { token: string; user: Profile }

export function AuthPage({ onAuth }: { onAuth: (token: string, user: Profile) => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [profile, setProfile] = useState(emptyProfile)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setError('')
    setBusy(true)
    try {
      const res =
        mode === 'login'
          ? await api<AuthResponse>('/api/auth/login', 'POST', { email, password })
          : await api<AuthResponse>('/api/auth/signup', 'POST', {
              email,
              password,
              ...toApi(profile),
            })
      onAuth(res.token, res.user)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-dvh items-center justify-center bg-muted/40 p-4">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle className="text-xl">
            Twiggy <span className="text-primary">Genie</span>
          </CardTitle>
          <CardDescription>
            Order food by chatting. Your diet, allergens and budget are enforced on every order.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="mb-5 grid grid-cols-2 gap-1 rounded-lg bg-muted p-1">
            {(['login', 'signup'] as const).map((m) => (
              <Button
                key={m}
                type="button"
                variant={mode === m ? 'outline' : 'ghost'}
                onClick={() => setMode(m)}
              >
                {m === 'login' ? 'Log in' : 'Sign up'}
              </Button>
            ))}
          </div>
          <form onSubmit={submit} className="grid gap-4">
            <div className="grid gap-1.5">
              <Label htmlFor="email">Email</Label>
              <Input
                id="email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                required
                minLength={8}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
            {mode === 'signup' && <ProfileFields value={profile} onChange={setProfile} />}
            {error && <p className="text-sm text-destructive">{error}</p>}
            <Button type="submit" disabled={busy} className="h-9">
              {busy ? 'Please wait…' : mode === 'login' ? 'Log in' : 'Create account'}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}
