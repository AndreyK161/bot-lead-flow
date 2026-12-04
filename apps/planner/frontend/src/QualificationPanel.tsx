import { useEffect, useState } from 'react';
import type { Client } from './types';

export interface QualificationResult {
  state: 'not_qualified' | 'waiting' | 'ready'; message: string;
  deals: Array<{ id: string; title: string; url: string }>;
}
export default function QualificationPanel({ client, leadId, onOpenDeal }: { client: Client; leadId: string; onOpenDeal?: (id: string) => void }) {
  const [status, setStatus] = useState<QualificationResult>();
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(true);
  const [exhausted, setExhausted] = useState(false);
  const [revision, retry] = useState(0);
  useEffect(() => {
    let alive = true, attempts = 0;
    let timer: ReturnType<typeof setTimeout>;
    setStatus(undefined); setError(''); setChecking(true); setExhausted(false);
    async function check() {
      if (!alive) return;
      if (document.visibilityState === 'hidden') { timer = setTimeout(() => void check(), 3000); return; }
      attempts++;
      let again = true;
      try {
        const value = await client<QualificationResult>(`/leads/${leadId}/qualification`);
        if (!alive) return;
        setStatus(value); setError('');
        again = value.state === 'waiting';
      } catch (reason) { if (alive) setError((reason as Error).message); }
      finally { if (alive) setChecking(false); }
      if (alive && again) {
        if (attempts < 20) timer = setTimeout(() => void check(), 3000);
        else setExhausted(true);
      }
    }
    void check();
    return () => { alive = false; clearTimeout(timer); };
  }, [client, leadId, revision]);
  return <section className="qualification-panel" aria-label="Переход в сделку">
    <h3>Переход в сделку</h3>
    <p className="muted">Сделку создают роботы Битрикса. Приложение проверяет результат и не повторяет создание.</p>
    {checking && <p role="status">Проверяем связанную сделку…</p>}
    {status && <p role="status">{status.message}</p>}
    {error && <p className="error" role="alert">Не удалось проверить сделку. Переход лида повторять не нужно. {error}</p>}
    {status?.deals.map(deal => <article key={deal.id}><strong>{deal.title}</strong><div className="actions">{onOpenDeal && <button onClick={() => onOpenDeal(deal.id)}>Открыть в «Моих сделках»</button>}<a href={deal.url} target="_blank" rel="noreferrer">Открыть сделку в Битрикс24 →</a></div></article>)}
    {exhausted && <p className="notice">Сделка пока не появилась. Проверьте выполнение роботов в Битриксе или повторите проверку позже.</p>}
    {!checking && status?.state !== 'ready' && <button className="secondary" onClick={() => retry(v => v + 1)}>Проверить сделку</button>}
  </section>;
}
