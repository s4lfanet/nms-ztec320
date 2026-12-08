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

type Engine = 'browser' | 'server';
const ENGINE_KEY = 'ai-voice-engine';
const canRecordAudio = () => typeof navigator !== 'undefined' && !!navigator.mediaDevices?.getUserMedia && typeof MediaRecorder !== 'undefined';
const pickMime = () => ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'].find(m => MediaRecorder.isTypeSupported?.(m)) || '';

/** Ubah rekaman (webm/mp4) jadi WAV 16 kHz mono agar diterima semua penyedia transkripsi (Gemini/OpenAI/Groq). */
export async function blobToWav16k(blob: Blob): Promise<Blob> {
  const ctx = new AudioContext();
  try {
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    const rate = 16000;
    const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * rate)), rate);
    const src = off.createBufferSource(); src.buffer = decoded; src.connect(off.destination); src.start();
    const pcm = (await off.startRendering()).getChannelData(0);
    const out = new DataView(new ArrayBuffer(44 + pcm.length * 2));
    const w = (o: number, str: string) => { for (let i = 0; i < str.length; i++) out.setUint8(o + i, str.charCodeAt(i)); };
    w(0, 'RIFF'); out.setUint32(4, 36 + pcm.length * 2, true); w(8, 'WAVE'); w(12, 'fmt ');
    out.setUint32(16, 16, true); out.setUint16(20, 1, true); out.setUint16(22, 1, true);
    out.setUint32(24, rate, true); out.setUint32(28, rate * 2, true); out.setUint16(32, 2, true); out.setUint16(34, 16, true);
    w(36, 'data'); out.setUint32(40, pcm.length * 2, true);
    for (let i = 0; i < pcm.length; i++) out.setInt16(44 + i * 2, Math.max(-1, Math.min(1, pcm[i])) * 0x7fff, true);
    return new Blob([out], { type: 'audio/wav' });
  } finally { void ctx.close(); }
}

/** onFinal = teks hasil; transcribe = (opsional) kirim rekaman ke server → teks (cadangan untuk PWA/WebView). */
export function useVoice(lang: string, onFinal: (text: string) => void, transcribe?: (blob: Blob) => Promise<string>) {
  const Ctor = typeof window !== 'undefined' ? getCtor() : null;
  const canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window;
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState('');
  const [speaking, setSpeaking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [transcribing, setTranscribing] = useState(false);
  const canRecord = !!transcribe && canRecordAudio();
  const [engine, setEngineState] = useState<Engine>(() => {
    let saved: string | null = null;
    try { saved = localStorage.getItem(ENGINE_KEY); } catch { /* abaikan */ }
    if (saved === 'server' && canRecordAudio() && transcribe) return 'server';
    return Ctor ? 'browser' : 'server';
  });
  const setEngine = useCallback((e: Engine) => { setEngineState(e); try { localStorage.setItem(ENGINE_KEY, e); } catch { /* abaikan */ } }, []);
  const mediaRef = useRef<{ stop: () => void; cancel: () => void } | null>(null);
  const transcribeRef = useRef(transcribe);
  useEffect(() => { transcribeRef.current = transcribe; }, [transcribe]);
  const recRef = useRef<RecognitionLike | null>(null);
  const stopTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const finalRef = useRef(onFinal);
  useEffect(() => { finalRef.current = onFinal; }, [onFinal]);

  const stopSpeaking = useCallback(() => {
    if (canSpeak) window.speechSynthesis.cancel();
    setSpeaking(false);
  }, [canSpeak]);

  const startBrowser = useCallback(() => {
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
    rec.onerror = e => {
      if (e.error === 'aborted') return;
      // Browser/PWA yang menolak pengenalan suara bawaan → pindah otomatis ke transkripsi server.
      if (['service-not-allowed', 'network', 'language-not-supported'].includes(e.error) && canRecordAudio() && transcribeRef.current) {
        setEngine('server'); setError(e.error === 'network' ? 'fallback-server' : e.error); return;
      }
      if (e.error === 'not-allowed') { void diagnoseMicDenied().then(setError); return; }
      setError(e.error);
    };
    rec.onend = finish;
    (rec as RecognitionLike & { finish?: () => void }).finish = finish;
    recRef.current = rec; setListening(true);
    try { rec.start(); } catch { recRef.current = null; setListening(false); setError('start-failed'); }
  }, [Ctor, lang, stopSpeaking, setEngine]);

  const stopBrowser = useCallback(() => {
    const rec = recRef.current as (RecognitionLike & { finish?: () => void }) | null;
    if (!rec) { setListening(false); return; }
    try { rec.stop(); } catch { /* abaikan */ }
    // Sebagian browser/WebView tidak memanggil onend setelah stop(): paksa selesai.
    if (stopTimer.current) clearTimeout(stopTimer.current);
    stopTimer.current = setTimeout(() => { try { rec.abort(); } catch { /* abaikan */ } rec.finish?.(); }, 1500);
  }, []);

  const startServer = useCallback(async () => {
    if (!canRecordAudio() || mediaRef.current) return;
    stopSpeaking(); setError(null); setInterim('');
    let stream: MediaStream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (e) { setError((e as DOMException).name === 'NotFoundError' ? 'audio-capture' : await diagnoseMicDenied()); return; }
    const mime = pickMime();
    const rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    const chunks: Blob[] = [];
    let cancelled = false; let heardVoice = false; let silentSince = 0; let raf = 0;
    const ctx = new AudioContext(); const an = ctx.createAnalyser(); an.fftSize = 512;
    ctx.createMediaStreamSource(stream).connect(an);
    const buf = new Uint8Array(an.fftSize);
    const maxTimer = setTimeout(() => { if (rec.state !== 'inactive') rec.stop(); }, 30000);
    const tick = () => {
      an.getByteTimeDomainData(buf);
      let sum = 0; for (const v of buf) sum += (v - 128) * (v - 128);
      const level = Math.sqrt(sum / buf.length);
      const now = performance.now();
      if (level > 6) { heardVoice = true; silentSince = 0; }
      else if (heardVoice) { if (!silentSince) silentSince = now; else if (now - silentSince > 1600 && rec.state !== 'inactive') { rec.stop(); return; } }
      raf = requestAnimationFrame(tick);
    };
    const cleanup = () => { clearTimeout(maxTimer); cancelAnimationFrame(raf); stream.getTracks().forEach(t => t.stop()); void ctx.close(); mediaRef.current = null; };
    rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
    rec.onstop = async () => {
      cleanup(); setListening(false);
      if (cancelled || !heardVoice) { if (!cancelled) setError('no-speech'); return; }
      setTranscribing(true);
      try {
        const raw = new Blob(chunks, { type: rec.mimeType || mime || 'audio/webm' });
        let sendBlob = raw;
        try { sendBlob = await blobToWav16k(raw); } catch { /* kirim format asli bila gagal didekode */ }
        const text = (await transcribeRef.current!(sendBlob)).trim();
        if (text) finalRef.current(text); else setError('no-speech');
      } catch (e) { setError(`server:${(e as Error).message}`); } finally { setTranscribing(false); }
    };
    mediaRef.current = { stop: () => { if (rec.state !== 'inactive') rec.stop(); }, cancel: () => { cancelled = true; if (rec.state !== 'inactive') rec.stop(); else cleanup(); } };
    setListening(true); rec.start(); raf = requestAnimationFrame(tick);
  }, [stopSpeaking]);

  const start = useCallback(() => { if (engine === 'server' && canRecord) void startServer(); else startBrowser(); }, [engine, canRecord, startServer, startBrowser]);
  const stop = useCallback(() => { if (mediaRef.current) mediaRef.current.stop(); else stopBrowser(); }, [stopBrowser]);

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

  useEffect(() => () => { recRef.current?.abort(); mediaRef.current?.cancel(); if (canSpeak) window.speechSynthesis.cancel(); }, [canSpeak]);

  return { supported: engine === 'server' ? canRecord : !!Ctor, canRecord, engine, setEngine, transcribing, hasBrowserStt: !!Ctor, canSpeak, listening, interim, speaking, error, start, stop, speak, stopSpeaking };
}

/** Bedakan penyebab izin mikrofon ditolak: kebijakan server (header) vs pengaturan situs di browser. */
export async function diagnoseMicDenied(): Promise<string> {
  try {
    const pp = (document as unknown as { permissionsPolicy?: { allowsFeature(f: string): boolean }; featurePolicy?: { allowsFeature(f: string): boolean } });
    const pol = pp.permissionsPolicy || pp.featurePolicy;
    if (pol && !pol.allowsFeature('microphone')) return 'mic-policy';
  } catch { /* abaikan */ }
  try {
    const st = await navigator.permissions.query({ name: 'microphone' as PermissionName });
    if (st.state === 'denied') return 'mic-site-denied';
  } catch { /* abaikan */ }
  if (typeof window !== 'undefined' && !window.isSecureContext) return 'mic-insecure';
  return 'not-allowed';
}

/** Kunci i18n pg_ai untuk kode error SpeechRecognition. */
export function voiceErrorKey(code: string): string {
  switch (code) {
    case 'not-allowed': return 'pg_ai.voiceDenied';
    case 'mic-policy': return 'pg_ai.voiceMicPolicy';
    case 'mic-site-denied': return 'pg_ai.voiceMicSiteDenied';
    case 'mic-insecure': return 'pg_ai.voiceMicInsecure';
    case 'service-not-allowed': return 'pg_ai.voiceErrService';
    case 'network': return 'pg_ai.voiceErrNetwork';
    case 'no-speech': return 'pg_ai.voiceErrNoSpeech';
    case 'audio-capture': return 'pg_ai.voiceErrAudio';
    case 'fallback-server': return 'pg_ai.voiceFallbackServer';
    default: return 'pg_ai.voiceError';
  }
}

/** Teks error siap tampil: pesan server apa adanya, selain itu lewat i18n. */
export function voiceErrorText(t: (k: string) => string, code: string): string {
  return code.startsWith('server:') ? code.slice(7) : t(voiceErrorKey(code));
}
