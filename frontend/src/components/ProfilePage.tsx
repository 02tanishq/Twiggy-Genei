import { useState } from 'react'

import { api } from '@/api'
import { ProfileFields, type ProfileValues, toApi } from '@/components/ProfileFields'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import type { Profile } from '@/types'

export function ProfilePage({
  me,
  onSaved,
  onBack,
}: {
  me: Profile
  onSaved: (p: Profile) => void
  onBack: () => void
}) {
  const [value, setValue] = useState<ProfileValues>({
    name: me.name ?? '',
    city: me.city,
    address_text: me.address_text,
    diet: me.diet,
    allergens: me.allergens,
    avoid: me.avoid.join(', '),
    default_budget: me.default_budget?.toString() ?? '',
  })
  const [status, setStatus] = useState('')

  async function save(e: React.FormEvent) {
    e.preventDefault()
    setStatus('Saving…')
    try {
      onSaved(await api<Profile>('/api/me', 'PATCH', toApi(value)))
      setStatus('Saved. Genie uses the new profile from your next message.')
    } catch (err) {
      setStatus((err as Error).message)
    }
  }

  return (
    <div className="mx-auto w-full max-w-lg overflow-y-auto p-4">
      <Card>
        <CardHeader>
          <CardTitle>Your profile</CardTitle>
          <CardDescription>{me.email}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={save} className="grid gap-4">
            <ProfileFields value={value} onChange={setValue} />
            {status && <p className="text-sm text-muted-foreground">{status}</p>}
            <div className="flex gap-2">
              <Button type="submit">Save</Button>
              <Button type="button" variant="outline" onClick={onBack}>
                Back to chat
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}
