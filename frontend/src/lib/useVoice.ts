import { useCallback, useEffect, useRef, useState } from 'react';

/* Asisten suara berbasis Web Speech API bawaan browser (tanpa dependensi/backend baru).
   STT = SpeechRecognition (Chrome/Edge/Safari; butuh HTTPS atau localhost),
   TTS = speechSynthesis. Bila tidak didukung, `supported` false dan UI menyembunyikan tombol. */

interface RecognitionLike {
  lang: string; interimResults: boolean; continuous: boolean; maxAlternatives: number;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void; stop(): void; abort(): void;
}
type RecCtor = new () => RecognitionLike;

const getCtor = (): RecCtor | null => {
  const w = window as unknown as { SpeechRecognition?: RecCtor; webkitSpeechRecognition?: RecCtor };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
};

/** Hapus format WhatsApp (*tebal*, emoji, tautan) agar enak didengar. */
export function toSpeakable(text: string): string {
  return text
    .replace(/https?:\/\/\S+/g, '')
    .replace(/[*_`~]/g, '')
    .replace(/\p{Extended_Pictographic}/gu, '')
    .replace(/\s*\n\s*/g, '. ')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

export function useVoice(lang: string, onFinal: (text: string) => void) {
  const Ctor = typeof window !== 'undefined' ? getCtor() : null;
  const canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window;
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState('');
  const [speaking, setSpeaking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const recRef = useRef<RecognitionLike | null>(null);
  const stopTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const finalRef = useRef(onFinal);
  useEffect(() => { finalRef.current = onFinal; }, [onFinal]);

  const stopSpeaking = useCallback(() => {
    if (canSpeak) window.speechSynthesis.cancel();
    setSpeaking(false);
  }, [canSpeak]);

  const start = useCallback(() => {
    if (!Ctor || recRef.current) return;
    stopSpeaking(); setError(null); setInterim('');
    const rec = new Ctor();
    rec.lang = lang; rec.interimResults = true; rec.continuous = false; rec.maxAlternatives = 1;
    let finalText = '';
    let liveText = '';
    let finished = false;
    // Selesaikan sekali saja: pakai hasil final, atau teks sementara bila berhenti sebelum final.
    const finish = () => {
      if (finished) return;
      finished = true;
      if (stopTimer.current) { clearTimeout(stopTimer.current); stopTimer.current = null; }
      setListening(false); setInterim(''); recRef.current = null;
      const text = (finalText || liveText).trim();
      if (text) finalRef.current(text);
    };
    rec.onresult = e => {
      let live = ''; let fin = '';
      for (let i = 0; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) fin += r[0].transcript; else live += r[0].transcript;
      }
      finalText = fin; liveText = live || fin;
      setInterim(live || fin);
    };
    rec.onerror = e => { if (e.error !== 'aborted') setError(e.error); };
    rec.onend = finish;
    (rec as RecognitionLike & { finish?: () => void }).finish = finish;
    recRef.current = rec; setListening(true);
    try { rec.start(); } catch { recRef.current = null; setListening(false); setError('start-failed'); }
  }, [Ctor, lang, stopSpeaking]);

  const stop = useCallback(() => {
    const rec = recRef.current as (RecognitionLike & { finish?: () => void }) | null;
    if (!rec) { setListening(false); return; }
    try { rec.stop(); } catch { /* abaikan */ }
    // Sebagian browser/WebView tidak memanggil onend setelah stop(): paksa selesai.
    if (stopTimer.current) clearTimeout(stopTimer.current);
    stopTimer.current = setTimeout(() => { try { rec.abort(); } catch { /* abaikan */ } rec.finish?.(); }, 1500);
  }, []);

  const speak = useCallback((text: string, onEnd?: () => void) => {
    if (!canSpeak) { onEnd?.(); return; }
    const clean = toSpeakable(text);
    if (!clean) { onEnd?.(); return; }
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(clean.slice(0, 1200));
    u.lang = lang;
    const v = window.speechSynthesis.getVoices().find(x => x.lang.toLowerCase().startsWith(lang.slice(0, 2).toLowerCase()));
    if (v) u.voice = v;
    u.onstart = () => setSpeaking(true);
    u.onend = () => { setSpeaking(false); onEnd?.(); };
    u.onerror = () => { setSpeaking(false); onEnd?.(); };
    window.speechSynthesis.speak(u);
  }, [canSpeak, lang]);

  useEffect(() => () => { recRef.current?.abort(); if (canSpeak) window.speechSynthesis.cancel(); }, [canSpeak]);

  return { supported: !!Ctor, canSpeak, listening, interim, speaking, error, start, stop, speak, stopSpeaking };
}

/** Kunci i18n pg_ai untuk kode error SpeechRecognition. */
export function voiceErrorKey(code: string): string {
  switch (code) {
    case 'not-allowed': return 'pg_ai.voiceDenied';
    case 'service-not-allowed': return 'pg_ai.voiceErrService';
    case 'network': return 'pg_ai.voiceErrNetwork';
    case 'no-speech': return 'pg_ai.voiceErrNoSpeech';
    case 'audio-capture': return 'pg_ai.voiceErrAudio';
    default: return 'pg_ai.voiceError';
  }
}
