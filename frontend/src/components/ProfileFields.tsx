import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ALLERGENS, CITIES, DIETS } from '@/types'

export type ProfileValues = {
  name: string
  city: string
  address_text: string
  diet: string
  allergens: string[]
  avoid: string // comma-separated, e.g. 'mushroom, fish'
  default_budget: string // '' = no budget
}

export const emptyProfile: ProfileValues = {
  name: '',
  city: 'Bengaluru',
  address_text: '',
  diet: 'veg',
  allergens: [],
  avoid: '',
  default_budget: '',
}

/** The API shape: empty budget means no budget, empty address keeps the default. */
export function toApi(v: ProfileValues) {
  return {
    name: v.name || null,
    city: v.city,
    address_text: v.address_text || undefined,
    diet: v.diet,
    allergens: v.allergens,
    avoid: v.avoid.split(',').map((s) => s.trim()).filter(Boolean),
    default_budget: v.default_budget ? Number(v.default_budget) : null,
  }
}

const selectClass =
  'h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50'

export function ProfileFields({
  value,
  onChange,
}: {
  value: ProfileValues
  onChange: (v: ProfileValues) => void
}) {
  const set = (patch: Partial<ProfileValues>) => onChange({ ...value, ...patch })
  const toggle = (allergen: string, on: boolean) =>
    set({
      allergens: on
        ? [...value.allergens, allergen]
        : value.allergens.filter((a) => a !== allergen),
    })

  return (
    <div className="grid gap-4">
      <div className="grid gap-1.5">
        <Label htmlFor="name">Name</Label>
        <Input id="name" value={value.name} onChange={(e) => set({ name: e.target.value })} />
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div className="grid gap-1.5">
          <Label htmlFor="city">City</Label>
          <select
            id="city"
            className={selectClass}
            value={value.city}
            onChange={(e) => set({ city: e.target.value })}
          >
            {CITIES.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="diet">Diet</Label>
          <select
            id="diet"
            className={selectClass}
            value={value.diet}
            onChange={(e) => set({ diet: e.target.value })}
          >
            {DIETS.map((d) => (
              <option key={d}>{d}</option>
            ))}
          </select>
        </div>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="address">Delivery address</Label>
        <Input
          id="address"
          placeholder="Defaults to the city centre"
          value={value.address_text}
          onChange={(e) => set({ address_text: e.target.value })}
        />
      </div>
      <div className="grid gap-2">
        <Label>Allergens (checked on every dish, guaranteed)</Label>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {ALLERGENS.map((a) => (
            <label key={a} className="flex items-center gap-2 text-sm">
              <Checkbox
                checked={value.allergens.includes(a)}
                onCheckedChange={(on) => toggle(a, on)}
              />
              {a.replace('_', ' ')}
            </label>
          ))}
        </div>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="avoid">Other foods to avoid (best effort)</Label>
        <Input
          id="avoid"
          placeholder="e.g. mushroom, fish, sesame"
          value={value.avoid}
          onChange={(e) => set({ avoid: e.target.value })}
        />
        <p className="text-xs text-muted-foreground">
          Dishes with these words in their name are hidden and can't be ordered. Menus don't list
          every ingredient, so this can't be guaranteed: for a serious allergy, check with the
          restaurant.
        </p>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="budget">Budget per order (₹, optional)</Label>
        <Input
          id="budget"
          type="number"
          min={0}
          placeholder="No budget"
          value={value.default_budget}
          onChange={(e) => set({ default_budget: e.target.value })}
        />
      </div>
    </div>
  )
}
