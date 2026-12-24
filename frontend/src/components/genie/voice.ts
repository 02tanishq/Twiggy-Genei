import { useRef, useState } from 'react'

/** Voice in and out with the browser's Web Speech API. No backend change: a spoken message is
 * sent to /api/chat like a typed one, so the same yes-check applies. Support varies a lot by
 * browser, so every failure becomes a plain message instead of a silent button. */

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const Recognition = (window as any).SpeechRecognition ?? (window as any).webkitSpeechRecognition

export const canListen = Boolean(Recognition)
export const canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window

const NO_MIC_API =
  "This browser can't do speech input (Firefox has none). Use Chrome or Edge, or Chrome on a phone, or just type."

const MIC_ERRORS: Record<string, string> = {
  'not-allowed': 'The microphone is blocked. Allow it from the icon in the address bar, then tap the mic again.',
  'service-not-allowed':
    'This browser blocks its speech service. Use Google Chrome or Edge, or just type.',
  network:
    "The browser couldn't reach its speech service. Chromium and Brave on Linux don't include one: use Google Chrome or Edge.",
  'no-speech': "I didn't hear anything. Tap the mic and speak.",
  'audio-capture': 'No microphone was found.',
  aborted: '',
}

/** Push to talk: one utterance in Indian English (which also catches romanised Hinglish). */
export function useMic(onText: (text: string) => void, onProblem: (message: string) => void) {
  const [listening, setListening] = useState(false)
  const current = useRef<{ stop: () => void } | null>(null)

  function start() {
    if (!Recognition) return onProblem(NO_MIC_API)
    if (listening) return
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
    rec.onerror = (e: { error: string }) => {
      setListening(false)
      const message = MIC_ERRORS[e.error] ?? `Voice input failed (${e.error}).`
      if (message) onProblem(message)
    }
    current.current = rec
    try {
      rec.start()
      setListening(true)
    } catch {
      onProblem('Voice input could not start. Try again in a moment.')
    }
  }

  return { listening, start, stop: () => current.current?.stop() }
}

/** The voices load asynchronously; wait briefly for them the first time. */
function voices(): Promise<SpeechSynthesisVoice[]> {
  const now = window.speechSynthesis.getVoices()
  if (now.length) return Promise.resolve(now)
  return new Promise((resolve) => {
    const done = () => resolve(window.speechSynthesis.getVoices())
    window.speechSynthesis.addEventListener('voiceschanged', done, { once: true })
    setTimeout(done, 1500)
  })
}

/** An empty string when replies can be read aloud here, otherwise why not. */
export async function speechProblem(): Promise<string> {
  if (!canSpeak) return "This browser can't read text aloud."
  if (!(await voices()).length) {
    return 'No speech voices are installed for this browser. On Linux, install speech-dispatcher and espeak-ng (or use Chrome on Windows, macOS or a phone).'
  }
  return ''
}

export async function speak(text: string) {
  if (!canSpeak || !text.trim()) return
  window.speechSynthesis.cancel()
  const utterance = new SpeechSynthesisUtterance(
    text.replace(/₹\s?([\d,]+)/g, '$1 rupees').replace(/[*_`#]/g, ''),
  )
  utterance.lang = 'en-IN'
  const all = await voices()
  const voice = all.find((v) => v.lang === 'en-IN') ?? all.find((v) => v.lang.startsWith('en'))
  if (voice) utterance.voice = voice
  window.speechSynthesis.speak(utterance)
}
