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

// In-app browsers (WhatsApp, Instagram, Gmail... on Android they are WebViews) block the mic.
const IN_APP = /; wv\)|FBAN|FBAV|Instagram|WhatsApp|Line\//.test(navigator.userAgent)

const MIC = {
  inApp: 'This in-app browser blocks the microphone. Open the page in Chrome (⋮ menu → Open in Chrome).',
  siteBlocked:
    'The microphone is blocked for this site, so Chrome will not ask again. Tap the icon left of the address (or ⋮ → Settings → Site settings → Microphone), allow it for this site, then tap the mic again.',
  denied:
    'Microphone permission was not given. Allow it when Chrome asks. If Chrome never asks, Chrome itself lacks it: Android Settings → Apps → Chrome → Permissions → Microphone → Allow.',
  speechService:
    "The microphone works, but the speech service was refused. On Android, Chrome uses the Google app's speech recognition: Settings → Apps → Google → Permissions → Microphone → Allow, then try again.",
  none: 'No microphone was found.',
}

const MIC_ERRORS: Record<string, string> = {
  'not-allowed': MIC.speechService, // the mic itself was already checked, see micProblem()
  'service-not-allowed':
    'This browser blocks its speech service. Use Google Chrome or Edge, or just type.',
  network:
    "The browser couldn't reach its speech service. Chromium and Brave on Linux don't include one: use Google Chrome or Edge.",
  'no-speech': "I didn't hear anything. Tap the mic and speak.",
  'audio-capture': MIC.none,
  aborted: '',
}

async function permission(): Promise<string> {
  try {
    return (await navigator.permissions.query({ name: 'microphone' as PermissionName })).state
  } catch {
    return 'unknown' // some browsers can't query the microphone permission
  }
}

/** Ask for the microphone explicitly before speech recognition: this is what makes Chrome show
 * its permission prompt, and it tells us exactly what is blocked when it fails. */
async function askForMic(): Promise<string> {
  if (!navigator.mediaDevices?.getUserMedia) return '' // older browsers: recognition asks itself
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    stream.getTracks().forEach((t) => t.stop()) // free the mic for the speech service
    return ''
  } catch (e) {
    const name = (e as DOMException).name
    if (name === 'NotAllowedError' || name === 'SecurityError') return MIC.denied
    if (name === 'NotFoundError') return MIC.none
    return ''
  }
}

type MicState = 'idle' | 'asking' | 'listening'

/** Push to talk: one utterance in Indian English (which also catches romanised Hinglish). */
export function useMic(onText: (text: string) => void, onProblem: (message: string) => void) {
  const [state, setState] = useState<MicState>('idle')
  const current = useRef<{ stop: () => void } | null>(null)

  async function start() {
    if (!Recognition) return onProblem(NO_MIC_API)
    if (IN_APP) return onProblem(MIC.inApp)
    if (state !== 'idle') return
    const status = await permission()
    if (status === 'denied') return onProblem(MIC.siteBlocked)
    const askedNow = status !== 'granted'
    if (askedNow) {
      setState('asking') // Chrome's prompt is up
      const problem = await askForMic()
      if (problem) {
        setState('idle')
        return onProblem(problem)
      }
    }
    if (canSpeak) window.speechSynthesis.cancel() // don't listen to ourselves
    const rec = new Recognition()
    rec.lang = 'en-IN'
    rec.interimResults = false
    rec.maxAlternatives = 1
    rec.onresult = (e: { results: { 0: { transcript: string } }[] }) => {
      const text = e.results[0]?.[0]?.transcript?.trim()
      if (text) onText(text)
    }
    rec.onend = () => setState('idle')
    rec.onerror = (e: { error: string }) => {
      setState('idle')
      // Right after the prompt, Chrome may refuse to start without a fresh tap.
      const message =
        e.error === 'not-allowed' && askedNow
          ? 'Microphone allowed. Tap the mic again and speak.'
          : (MIC_ERRORS[e.error] ?? `Voice input failed (${e.error}).`)
      if (message) onProblem(message)
    }
    current.current = rec
    try {
      rec.start()
      setState('listening')
    } catch {
      setState('idle')
      onProblem(askedNow ? 'Microphone allowed. Tap the mic again and speak.' : 'Voice input could not start. Try again in a moment.')
    }
  }

  return {
    listening: state === 'listening',
    asking: state === 'asking',
    start,
    stop: () => current.current?.stop(),
  }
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
