import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Mic, Square, Send, Loader2, Volume2, VolumeX, Repeat, Trash2, Bot } from 'lucide-react';
import { toast } from '../components/Toast';
import { PageContainer } from '../components/layout/PageContainer';
import { PageHeader } from '../components/layout/PageHeader';
import { Button, Card } from '../components/ui';
import { WaText } from '../components/WaText';
import { api } from '../lib/api';
import { useVoice, voiceErrorText } from '../lib/useVoice';

type Msg = { role: 'user' | 'ai'; text: string };

const pref = (k: string, d: boolean) => { try { const v = localStorage.getItem(k); return v === null ? d : v === '1'; } catch { return d; } };
const savePref = (k: string, v: boolean) => { try { localStorage.setItem(k, v ? '1' : '0'); } catch { /* abaikan */ } };

/** Percakapan suara dengan AI Agent NMS. Memakai /api/ai/ask yang sama dengan chat teks
 *  (read-only, izin ai_agent). Suara diproses di browser (Web Speech API). */
export function AiAssistant() {
  const { t, i18n } = useTranslation();
  const lang = i18n.language?.startsWith('en') ? 'en-US' : 'id-ID';
  const [chat, setChat] = useState<Msg[]>([]);
  const [asking, setAsking] = useState(false);
  const [text, setText] = useState('');
  const [readAloud, setReadAloud] = useState(() => pref('ai-voice-reply', true));
  const [handsFree, setHandsFree] = useState(() => pref('ai-voice-handsfree', false));
  const endRef = useRef<HTMLDivElement>(null);
  const askFn = useRef<(q: string) => void>(() => {});
  const handsFreeRef = useRef(handsFree);
  const startRef = useRef<() => void>(() => {});

  const transcribe = useCallback(async (blob: Blob) => (await api.aiTranscribe(blob, lang)).text, [lang]);
  const voice = useVoice(lang, useCallback((q: string) => askFn.current(q), []), transcribe);
  useEffect(() => { handsFreeRef.current = handsFree; }, [handsFree]);
  useEffect(() => { startRef.current = voice.start; });
  useEffect(() => { endRef.current?.scrollIntoView({ block: 'end' }); }, [chat, asking, voice.interim]);

  const ask = async (q: string, spoken: boolean) => {
    const question = q.trim();
    if (!question) return;
    setChat(c => [...c, { role: 'user', text: question }]); setText(''); setAsking(true);
    const next = () => { if (spoken && handsFreeRef.current) startRef.current(); };
    try {
      const r = await api.aiAsk(question);
      setChat(c => [...c, { role: 'ai', text: r.answer }]);
      if (readAloud) voice.speak(r.answer, next); else next();
    } catch (e) { toast.error((e as Error).message); } finally { setAsking(false); }
  };
  // latest-ref: callback suara selalu memanggil ask() versi render terbaru
  // eslint-disable-next-line react-hooks/refs
  askFn.current = q => { void ask(q, true); };

  const toggleRead = () => { const v = !readAloud; setReadAloud(v); savePref('ai-voice-reply', v); if (!v) voice.stopSpeaking(); };
  const toggleHands = () => { const v = !handsFree; setHandsFree(v); savePref('ai-voice-handsfree', v); };
  const mic = () => { if (voice.listening) voice.stop(); else { voice.stopSpeaking(); voice.start(); } };

  const state = voice.listening ? 'listening' : voice.transcribing ? 'transcribing' : asking ? 'thinking' : voice.speaking ? 'speaking' : 'idle';

  return (
    <PageContainer>
      <PageHeader icon={<Bot size={22} className="text-accent" />} title={t('pg_ai.voicePageTitle')}
        description={t('pg_ai.voicePageDesc')} />
      <Card>
        <div className="flex flex-col gap-4" style={{ minHeight: '60vh' }}>
          <div className="flex-1 space-y-2 overflow-y-auto" style={{ maxHeight: '50vh' }} aria-live="polite">
            {chat.length === 0 && <p className="text-sm text-tx3">{t('pg_ai.voiceEmpty')}</p>}
            {chat.map((m, i) => (
              <div key={i} className={m.role === 'user' ? 'text-right' : ''}>
                <span className={`inline-block max-w-[90%] whitespace-pre-wrap rounded-xl px-3 py-2 text-sm text-left ${m.role === 'user' ? 'bg-accent/15 text-tx1' : 'bg-glass text-tx1'}`}>
                  {m.role === 'ai' ? <WaText text={m.text} /> : m.text}
                </span>
              </div>
            ))}
            {voice.listening && voice.interim && (
              <div className="text-right"><span className="inline-block max-w-[90%] rounded-xl px-3 py-2 text-sm text-tx3 italic border border-dashed border-brd">{voice.interim}</span></div>
            )}
            {asking && <Loader2 size={16} className="animate-spin text-tx3" />}
            <div ref={endRef} />
          </div>

          <div className="flex flex-col items-center gap-2 border-t border-brd pt-4">
            {voice.supported ? (
              <button type="button" onClick={mic} disabled={asking || voice.transcribing}
                aria-label={voice.listening ? t('pg_ai.voiceStop') : t('pg_ai.voiceStart')}
                className={`flex h-16 w-16 items-center justify-center rounded-full border-2 transition-colors disabled:opacity-50 ${voice.listening ? 'border-danger bg-danger/15 text-danger' : 'border-accent bg-accent/10 text-accent hover:bg-accent/20'}`}>
                {voice.listening ? <Square size={24} /> : <Mic size={26} />}
              </button>
            ) : (
              <p className="text-xs text-warning text-center">{t('pg_ai.voiceUnsupported')}</p>
            )}
            <p className="text-xs text-tx3" aria-live="polite">
              {t(`pg_ai.voiceState_${state}`)}
              {voice.error && !voice.listening && <span className="ml-2 text-warning">{voiceErrorText(t, voice.error)}</span>}
            </p>
            <div className="flex flex-wrap justify-center gap-x-4 gap-y-1 text-xs text-tx2">
              <button type="button" onClick={toggleRead} aria-pressed={readAloud} className="inline-flex items-center gap-1 hover:text-tx1">
                {readAloud ? <Volume2 size={13} /> : <VolumeX size={13} />}{t('pg_ai.voiceReadAnswers')}
              </button>
              {voice.supported && (
                <button type="button" onClick={toggleHands} aria-pressed={handsFree} className="inline-flex items-center gap-1 hover:text-tx1" title={t('pg_ai.voiceHandsFreeHelp')}>
                  <Repeat size={13} className={handsFree ? 'text-accent' : ''} />{t('pg_ai.voiceHandsFree')}
                </button>
              )}
              {voice.canRecord && voice.hasBrowserStt && (
                <button type="button" onClick={() => voice.setEngine(voice.engine === 'server' ? 'browser' : 'server')}
                  className="inline-flex items-center gap-1 hover:text-tx1" title={t('pg_ai.voiceEngineHelp')}>
                  <Mic size={13} />{t(voice.engine === 'server' ? 'pg_ai.voiceEngineServer' : 'pg_ai.voiceEngineBrowser')}
                </button>
              )}
              {voice.speaking && (
                <button type="button" onClick={voice.stopSpeaking} className="inline-flex items-center gap-1 text-accent hover:underline">
                  <Square size={12} />{t('pg_ai.voiceStopReading')}
                </button>
              )}
              {chat.length > 0 && (
                <button type="button" onClick={() => { setChat([]); voice.stopSpeaking(); }} className="inline-flex items-center gap-1 hover:text-tx1">
                  <Trash2 size={13} />{t('pg_ai.voiceClear')}
                </button>
              )}
            </div>
            <div className="flex w-full gap-2">
              <input className="input-field" value={text} onChange={e => setText(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && ask(text, false)} placeholder={t('pg_ai.typeAQuestionReset')} />
              <Button onClick={() => ask(text, false)} loading={asking} icon={<Send size={15} />}>{t('pg_ai.send')}</Button>
            </div>
          </div>
        </div>
      </Card>
    </PageContainer>
  );
}
