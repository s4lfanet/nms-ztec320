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
  const finalRef = useRef(onFinal);
  useEffect(() => { finalRef.current = onFinal; }, [onFinal]);

  const stopSpeaking = useCallback(() => {
    if (canSpeak) window.speechSynthesis.cancel();
    setSpeaking(false);
  }, [canSpeak]);

  const start = useCallback(() => {
    if (!Ctor) return;
    stopSpeaking(); setError(null); setInterim('');
    const rec = new Ctor();
    rec.lang = lang; rec.interimResults = true; rec.continuous = false; rec.maxAlternatives = 1;
    let finalText = '';
    rec.onresult = e => {
      let live = '';
      for (let i = 0; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) finalText += r[0].transcript; else live += r[0].transcript;
      }
      setInterim(live || finalText);
    };
    rec.onerror = e => { setError(e.error); };
    rec.onend = () => {
      setListening(false); setInterim(''); recRef.current = null;
      const text = finalText.trim();
      if (text) finalRef.current(text);
    };
    recRef.current = rec; setListening(true);
    try { rec.start(); } catch { setListening(false); }
  }, [Ctor, lang, stopSpeaking]);

  const stop = useCallback(() => { recRef.current?.stop(); }, []);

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
