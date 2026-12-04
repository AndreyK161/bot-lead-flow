import { useCallback, useEffect, useRef, useState } from 'react';
import type { Client, DialerPayload } from './types';

export const callStatus: Record<string, string> = {
  pending: 'Ожидает звонка', starting: 'Запускаем звонок', calling: 'Идёт вызов', connected: 'Есть ответ · ждём итог звонка',
  awaiting_confirmation: 'Укажите результат разговора', answered: 'Клиент ответил', no_answer: 'Недозвон',
  busy: 'Занято', unavailable: 'Номер недоступен', voicemail: 'Автоответчик', skipped: 'Пропущен', postponed: 'Отложен', error: 'Ошибка запуска',
};
export function useLeadDialer(client: Client) {
  const [queue, setQueue] = useState<DialerPayload | null>();
  const [config, setConfig] = useState<{ available: boolean; message: string }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const version = useRef(0);
  const running = useRef(false);
  const polling = useRef(false);
  const alive = useRef(true);
  const load = useCallback(async () => {
    if (running.current || polling.current) return;
    const epoch = version.current;
    polling.current = true;
    try {
      const value = await client<DialerPayload | null>('/dialer/session');
      if (alive.current && epoch === version.current) { setQueue(value); setError(''); }
    } catch (e) { if (alive.current && epoch === version.current) setError((e as Error).message); }
    finally { polling.current = false; if (alive.current && epoch === version.current) setLoading(false); }
  }, [client]);
  useEffect(() => {
    alive.current = true;
    void load();
    client<{ available: boolean; message: string }>('/leads/dialer/config').then(value => {
      if (alive.current) setConfig(value);
    }).catch(e => { if (alive.current) setConfig({ available: false, message: (e as Error).message }); });
    const timer = setInterval(() => { if (document.visibilityState === 'visible') void load(); }, 4000);
    const focus = () => { void load(); };
    window.addEventListener('focus', focus);
    return () => { alive.current = false; version.current++; clearInterval(timer); window.removeEventListener('focus', focus); };
  }, [client, load]);
  async function act(path: string, data?: unknown) {
    if (running.current) return undefined;
    running.current = true; version.current++; setBusy(true); setError('');
    try {
      const value = await client<DialerPayload>(path, 'POST', data || {});
      if (alive.current) { setQueue(value); setLoading(false); }
      return value;
    } catch (e) {
      if (alive.current) setError((e as Error).message);
      return undefined;
    } finally { running.current = false; version.current++; if (alive.current) setBusy(false); }
  }
  const active = !!queue && ['active', 'paused'].includes(queue.session.status);
  async function create(ids: string[], auto: boolean, start = false, entity: 'lead' | 'deal' = 'lead') {
    if (active || busy || loading || !config?.available) return;
    const value = await act('/dialer/workplace/sessions', { entity_type: entity, entity_ids: ids.map(Number), auto_advance: auto });
    if (alive.current && value && start && value.current) return await act(`/dialer/sessions/${value.session.id}/start`);
    return value;
  }
  return { queue, active, config, busy, loading, error, load, act, create };
}
export type LeadDialerState = ReturnType<typeof useLeadDialer>;

export function LeadCallPanel({ dialer, onSelect }: { dialer: LeadDialerState; onSelect: (id: string) => void }) {
  const { queue, active, busy, loading, error, config, act, load } = dialer;
  const [note, setNote] = useState('');
  const [cancelConfirm, setCancelConfirm] = useState(false);
  const [autoPending, setAutoPending] = useState<boolean>();
  const current = queue?.current;
  const callKey = `${queue?.session.id}/${current?.id}/${current?.last_call_id}`;
  useEffect(() => { setNote(''); setCancelConfirm(false); }, [callKey]);
  if (!queue && !error) return <p className="muted">{loading ? 'Проверяем очередь звонков…' : config?.message}</p>;
  const entityLabel = queue?.session.entity_type === 'deal' ? 'Сделка' : 'Лид';
  async function result(value: string) {
    if (!queue || !current) return;
    const saved = await act(`/dialer/sessions/${queue.session.id}/result`, { item_id: current.id, result: value, comment: note });
    if (saved) setNote('');
  }
  const inCall = !!current && ['starting', 'calling', 'connected'].includes(current.status);
  return <section className="card lead-call-panel" aria-label="Панель обзвона">
    <div className="section-heading compact"><div><p className="eyebrow">{queue?.session.entity_type === 'deal' ? 'ОБЗВОН СДЕЛОК' : 'ОБЗВОН ЛИДОВ'}</p><h2>{active ? 'Текущая очередь' : queue?.session.status === 'cancelled' ? 'Очередь остановлена' : 'Очередь завершена'}</h2></div><button className="quiet" disabled={busy} onClick={() => void load()}>Обновить звонок</button></div>
    {config && <p className="muted">{config.message}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {queue && <>
      <div className="lead-call-metrics"><span>Всего: <b>{queue.summary.total}</b></span><span>Обработано: <b>{queue.summary.completed}</b></span><span>Ответили: <b>{queue.summary.answered}</b></span><span>Осталось: <b>{queue.summary.remaining}</b></span></div>
      {active && <>
        <label className="checkbox"><input type="checkbox" checked={autoPending ?? !!queue.session.auto_advance} disabled={busy} onChange={async e => { const enabled = e.target.checked; setAutoPending(enabled); await act(`/dialer/sessions/${queue.session.id}/auto`, { enabled }); setAutoPending(undefined); }}/>Автоматически звонить следующему после недозвона</label>
        {!queue.session.auto_advance && <p className="muted">Автопереход на паузе. Следующий звонок запускается вручную.</p>}
        {current && <div className="lead-current-call"><div className="section-heading compact"><div><button className="text-button" onClick={() => onSelect(current.entity_id)}>{current.client_name || `${entityLabel} #${current.entity_id}`}</button><p>+{current.phone}</p></div><strong className="lead-stage">{callStatus[current.status] || current.status}</strong></div>
          {inCall && <p className="notice">{current.status === 'starting' ? 'Отправляем запрос в МегаФон…' : 'Разговаривайте через ваш телефон МегаФона. Здесь отображается состояние звонка.'}</p>}
          {current.status === 'error' && <p className="error" role="alert">{current.last_result || 'Не удалось запустить звонок.'}</p>}
          {['pending', 'error'].includes(current.status) && <div className="actions"><button disabled={busy || !config?.available} onClick={() => void act(`/dialer/sessions/${queue.session.id}/start`)}>{current.status === 'error' ? 'Повторить звонок' : 'Позвонить следующему'}</button><button className="secondary" disabled={busy} onClick={() => void result('skipped')}>Пропустить</button><button className="secondary" disabled={busy} onClick={() => void result('postponed')}>Отложить</button></div>}
          {current.status === 'awaiting_confirmation' && <><label>Комментарий по звонку<textarea value={note} onChange={e => setNote(e.target.value)} maxLength={4000} placeholder="Что обсудили с клиентом? Дата и имя добавятся автоматически." disabled={busy}/></label><div className="actions"><button disabled={busy} onClick={() => void result('answered')}>Клиент ответил</button><button className="secondary" disabled={busy} onClick={() => void result('failed')}>Недозвон</button><button className="secondary" disabled={busy} onClick={() => void result('voicemail')}>Автоответчик</button></div><p className="muted">После подтверждённого разговора следующий звонок запускается вручную.</p></>}
        </div>}

      </>}
      {active && <div className="lead-queue-controls"><button className="secondary" disabled={busy} onClick={() => setCancelConfirm(true)}>Остановить очередь</button>{cancelConfirm && <div className="notice"><p>Остановить очередь? Текущий телефонный разговор это не завершит.</p><div className="actions"><button disabled={busy} onClick={() => void act(`/dialer/sessions/${queue.session.id}/cancel`)}>Да, остановить</button><button className="secondary" onClick={() => setCancelConfirm(false)}>Продолжить работу</button></div></div>}</div>}
      {<details className="lead-queue-history"><summary>Клиенты в очереди · {queue.items.length}</summary>{queue.items.map(item => <button className="lead-queue-row" key={item.id} onClick={() => onSelect(item.entity_id)}><span>{item.client_name || `${entityLabel} #${item.entity_id}`}</span><span>{callStatus[item.status] || item.status}</span></button>)}</details>}
      {!!queue.comments?.length && <details className="lead-queue-history"><summary>Комментарии по звонкам · {queue.comments.length}</summary>{queue.comments.map((comment, i) => <article key={i}><p>{comment.body}</p><small className="muted">{comment.status === 'sent' ? 'Записан в Битрикс24' : 'Сохранён · ожидает отправки в Битрикс24'}</small></article>)}</details>}
      {queue.comments?.some(comment => comment.status !== 'sent') && <p className="notice" role="status">Комментарий сохранён. Ожидаем подтверждения Битрикса; при ошибке отправка повторится автоматически.</p>}
    </>}
  </section>;
}
