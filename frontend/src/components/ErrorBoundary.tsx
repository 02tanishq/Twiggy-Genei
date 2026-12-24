import { Component, type ReactNode } from 'react'

import { Button } from '@/components/ui/button'

/** A render error shows this instead of a blank white page. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="mx-auto grid max-w-md gap-3 p-8 text-center">
        <p className="text-lg font-medium">Something went wrong on this page.</p>
        <p className="text-sm text-muted-foreground">
          Your orders and chats are safe on the server. Reloading usually fixes it.
        </p>
        <pre className="overflow-auto rounded-md bg-muted p-2 text-left text-xs">
          {this.state.error.message}
        </pre>
        <Button onClick={() => window.location.reload()}>Reload</Button>
      </div>
    )
  }
}
