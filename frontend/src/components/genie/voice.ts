import { useRef, useState } from 'react'

/** Voice in and out with the browser's Web Speech API (Chrome, Edge, Safari). No backend change:
 * a spoken message is sent to /api/chat like a typed one, so the same yes-check applies. */

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const Recognition = (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition

export const canListen = Boolean(Recognition)
export const canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window

/** Push to talk: one utterance (Indian English, which also catches romanised Hinglish). */
export function useMic(onText: (text: string) => void) {
  const [listening, setListening] = useState(false)
  const current = useRef<{ stop: () => void } | null>(null)

  function start() {
    if (!Recognition || listening) return
    if (canSpeak) window.speechSynthesis.cancel() // don't listen to ourselves
    const rec = new Recognition()
    rec.lang = 'en-IN'
    rec.interimResults = false
    rec.maxAlternatives = 1
    rec.onresult = (e: { results: { 0: { transcript: string } }[] }) => {
      const text = e.results[0]?.[0]?.transcript?.trim()
      if (text) onText(text)
    }
    rec.onend = () => setListening(false)
    rec.onerror = () => setListening(false)
    current.current = rec
    rec.start()
    setListening(true)
  }

  return { listening, start, stop: () => current.current?.stop() }
}

export function speak(text: string) {
  if (!canSpeak || !text.trim()) return
  window.speechSynthesis.cancel()
  const utterance = new SpeechSynthesisUtterance(
    text.replace(/₹\s?([\d,]+)/g, '$1 rupees').replace(/[*_`#]/g, ''),
  )
  utterance.lang = 'en-IN'
  const voice = window.speechSynthesis.getVoices().find((v) => v.lang === 'en-IN')
  if (voice) utterance.voice = voice
  window.speechSynthesis.speak(utterance)
}
