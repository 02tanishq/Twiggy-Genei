import { LogOut, MessageSquarePlus, UserRound } from 'lucide-react'
import { useEffect, useState } from 'react'

import { api, getToken, setToken } from '@/api'
import { AuthPage } from '@/components/AuthPage'
import { ChatPage } from '@/components/genie/ChatPage'
import { ProfilePage } from '@/components/ProfilePage'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import type { Profile } from '@/types'

export default function App() {
  const [token, setTok] = useState(getToken())
  const [me, setMe] = useState<Profile | null>(null)
  const [view, setView] = useState<'chat' | 'profile'>('chat')
  const [threadKey, setThreadKey] = useState(0)

  const logout = () => {
    setToken(null)
    setTok(null)
    setMe(null)
  }

  useEffect(() => {
    if (token && !me) api<Profile>('/api/me').then(setMe).catch(logout)
  }, [token, me])

  if (!token) {
    return (
      <AuthPage
        onAuth={(t, user) => {
          setToken(t)
          setTok(t)
          setMe(user)
        }}
      />
    )
  }
  if (!me) return <div className="p-8 text-sm text-muted-foreground">Loading…</div>

  return (
    <div className="flex h-dvh flex-col">
      <header className="flex items-center gap-2 border-b px-4 py-2.5">
        <span className="font-semibold">
          Twiggy <span className="text-primary">Genie</span>
        </span>
        <Badge variant="secondary" className="hidden sm:inline-flex">
          {me.city} · {me.diet}
        </Badge>
        <div className="ml-auto flex gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="lg:hidden"
            onClick={() => {
              setView('chat')
              setThreadKey((k) => k + 1)
            }}
          >
            <MessageSquarePlus /> New chat
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setView(view === 'chat' ? 'profile' : 'chat')}>
            <UserRound /> {view === 'chat' ? 'Profile' : 'Chat'}
          </Button>
          <Button variant="ghost" size="sm" onClick={logout}>
            <LogOut /> Log out
          </Button>
        </div>
      </header>
      {view === 'chat' ? (
        <ChatPage key={me.id} me={me} threadKey={threadKey} />
      ) : (
        <ProfilePage me={me} onSaved={setMe} onBack={() => setView('chat')} />
      )}
    </div>
  )
}
