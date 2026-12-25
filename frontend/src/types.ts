export type Profile = {
  id: string
  email: string
  name: string | null
  city: string
  address_text: string
  diet: string
  allergens: string[]
  avoid: string[]
  default_budget: number | null
}

export type LineItem = {
  dish_id: string
  name: string
  qty: number
  unit_price: number
  line_total: number
}

export type Cart = {
  restaurant_id: string | null
  restaurant_name: string | null
  restaurant_open: boolean | null
  items: LineItem[]
  item_count: number
  subtotal: number
  eta_minutes: number | null
  delivery_address: string
  warnings: string[]
}

export type Preview = {
  confirmation_id: string
  restaurant_name: string
  items: LineItem[]
  total: number
  eta_minutes: number
  delivery_address: string
  required_acks: string[]
  warnings: string[]
}

// What the graph is waiting for (an interrupt): the preview, or one extra ack question.
// `question` on a confirm card: asked again after a soft reply ("sounds good").
export type Pending =
  | { kind: 'confirm'; preview: Preview; question?: string }
  | { kind: 'ack'; ack: string; question: string; confirmation_id?: string }
  | {
      kind: 'cancel_order'
      question: string
      order: { order_id: string; restaurant_name: string; items: LineItem[]; total: number }
    }
  | { kind: 'clear_cart'; question: string; card_id: string }

export type DishOption = {
  dish_id: string
  name: string
  price: number
  veg_type: string
  spice_level: number
  rating: number
  restaurant_name: string
  eta_minutes: number
}

export type Order = {
  order_id: string
  status: string
  restaurant_name: string
  total: number
  eta_minutes: number
  eta_remaining_minutes?: number
}

export type ToolStep = {
  id: string
  name: string
  args: Record<string, unknown>
  by?: string // "app" when graph code (not the LLM) made the call
  ok?: boolean
  summary?: string
  result?: unknown
}

export type Entry =
  | { role: 'user'; text: string }
  | {
      role: 'assistant'
      text: string
      tools: ToolStep[]
      options?: { intro: string | null; options: DishOption[] }
      pending?: Pending
      order?: Order
      error?: string
    }

export const CITIES = ['Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune']
export const DIETS = ['veg', 'eggetarian', 'jain', 'nonveg']
export const ALLERGENS = ['dairy', 'egg', 'gluten', 'peanut', 'shellfish', 'soy', 'tree_nut']

export type Tracking = {
  order_id: string
  status: string
  restaurant_name: string
  items: LineItem[]
  total: number
  eta_minutes: number
  eta_remaining_minutes: number
  placed_at: string
  cancellable: boolean
  timeline: { status: string; at: string; reached: boolean }[]
}

export type Usual = {
  kind: 'usual' | 'last'
  dish_id: string
  name: string
  qty: number
  restaurant_name: string
  restaurant_open: boolean
  times: number
}

/** Now in the user's city (GET /api/now): meal, season and live weather. */
export type Moment = {
  meal: string
  season: string
  city: string
  temp_c: number | null
  sky: string | null
  feel: 'cold' | 'hot' | 'rainy' | 'mild'
  headline: string
  example: string
}

export type ThreadSummary = { thread_id: string; title: string; updated_at: string }
