import { useEffect, useRef, useState } from 'react';
import QualificationPanel from './QualificationPanel';
import StageEditor, { type CrmStage } from './StageEditor';
import type { Client } from './types';

export interface Lead {
  id: string; title: string; name: string; first_name?: string; stage_id: string; stage_name: string; stage_semantics?: string; qualified?: boolean;
  phones: string[]; emails: string[]; source: string; created_at: string; updated_at: string; url: string; amount?: string; currency?: string;
}
export interface LeadList {
  items: Lead[]; stages: Array<{ id: string; name: string; semantics: string }>;
  next: number | null; total: number;
}
type Section<T> = { items: T[]; more: boolean; error?: string };
export interface LeadDetail {
  lead: Lead; description: string; stages?: CrmStage[]; stage_editing_enabled?: boolean; qualification_enabled?: boolean;
  comments: Section<{ id: string; text: string; created_at: string; author_id: string }>;
  tasks: Section<{ id: string; title: string; status: string; deadline: string; url: string }>;
}
const dateTime = (value: string) => {
  if (!value) return 'Не указано';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'Не указано' : date.toLocaleString('ru-RU', { timeZone: 'Europe/Moscow', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
};

export type EntityKind = 'lead' | 'deal';
export interface QueueDraft { kind: EntityKind; items: Lead[] }
interface DealDetail extends Omit<LeadDetail, 'lead'> { deal: Lead }
const words = { lead: { endpoint: 'leads', label: 'лид', plural: 'лиды', genitive: 'лида', empty: 'Лидов', heading: 'ЛИД' }, deal: { endpoint: 'deals', label: 'сделку', plural: 'сделки', genitive: 'сделки', empty: 'Сделок', heading: 'СДЕЛКА' } };
export function CrmCard({ client, id, kind = 'lead', onQueue, onStageChanged, onOpenDeal }: { client: Client; id: string; kind?: EntityKind; onQueue?: (draft: QueueDraft) => void; onStageChanged?: (record: Lead) => void; onOpenDeal?: (id: string) => void }) {
  const w = words[kind];
  const cardLabel = kind === 'lead' ? 'Карточка лида' : 'Карточка сделки';
  const [detail, setDetail] = useState<LeadDetail>();
  const [error, setError] = useState('');
  const [revision, retry] = useState(0);
  useEffect(() => {
    let alive = true;
    setDetail(undefined); setError('');
    client<LeadDetail | DealDetail>(`/${w.endpoint}/${id}`).then(value => { if (alive) setDetail({ ...value, lead: 'lead' in value ? value.lead : value.deal }); })
      .catch(e => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [client, id, revision, w.endpoint]);
  if (error) return <section className="card" aria-label={cardLabel}><p role="alert">{error}</p><button className="secondary" onClick={() => retry(v => v + 1)}>Повторить загрузку карточки</button></section>;
  if (!detail) return <section className="card" aria-label={cardLabel}><p role="status">Загружаем карточку…</p></section>;
  const { lead, tasks, comments } = detail;
  return <section className="card lead-detail" aria-label={cardLabel}>
    <div className="section-heading compact"><div><p className="eyebrow">{w.heading} #{lead.id}</p><h2>{kind === 'deal' ? lead.title : lead.name || lead.title}</h2></div><span className="badge lead-stage">{lead.stage_name}</span></div>
    {lead.name && <p className="muted">{kind === 'deal' ? lead.name : lead.title}</p>}
    <dl className="lead-facts"><div><dt>Телефоны</dt><dd>{lead.phones.length ? lead.phones.map((phone, i) => <span key={i}>{phone}</span>) : 'Не указаны'}</dd></div>
      <div><dt>Email</dt><dd>{lead.emails.length ? lead.emails.join(', ') : 'Не указан'}</dd></div>
      <div><dt>Источник</dt><dd>{lead.source || 'Не указан'}</dd></div><div><dt>Создан</dt><dd>{dateTime(lead.created_at)}</dd></div></dl>
    {kind === 'deal' && <p>Сумма: <strong>{lead.amount || '0'} {lead.currency || 'RUB'}</strong></p>}
    {onQueue && <div className="actions"><button onClick={() => onQueue({ kind, items: [lead] })}>В очередь обзвона</button></div>}
    <a className="lead-crm-link" href={lead.url} target="_blank" rel="noreferrer">Открыть {w.label} в Битрикс24 →</a>
    <StageEditor client={client} kind={kind} record={lead} stages={detail.stages || []} enabled={!!detail.stage_editing_enabled} qualificationEnabled={!!detail.qualification_enabled} onRefresh={() => retry(v => v + 1)} onApplied={record => { setDetail(value => value ? { ...value, lead: record } : value); onStageChanged?.(record); }}/>
    {kind === 'lead' && lead.qualified && <QualificationPanel key={lead.id} client={client} leadId={lead.id} onOpenDeal={onOpenDeal}/>}
    {detail.description && <div className="lead-description"><h3>Описание</h3><p>{detail.description}</p></div>}
    <section className="lead-section"><h3>Открытые задачи Битрикса</h3>
      {tasks.error ? <p role="alert">{tasks.error}</p> : tasks.items.length ? tasks.items.map(task => <article className="lead-task" key={task.id}><a href={task.url} target="_blank" rel="noreferrer">{task.title}</a><p className="muted">Срок: {dateTime(task.deadline)} · время Москвы</p></article>) : <p className="muted">Открытых задач с привязкой к этому клиенту не найдено.</p>}
      {tasks.more && <p className="notice">Показана первая страница задач. Остальные доступны в Битрикс24.</p>}
    </section>
    <section className="lead-section"><h3>Комментарии</h3>
      {comments.error ? <p role="alert">{comments.error}</p> : comments.items.length ? comments.items.map(comment => <article className="lead-comment" key={comment.id}><small className="muted">{dateTime(comment.created_at)} · автор #{comment.author_id || '—'}</small><p>{comment.text}</p></article>) : <p className="muted">Комментариев в таймлайне пока нет.</p>}
      {comments.more && <p className="notice">Показаны последние 50 комментариев. Полная история доступна в Битрикс24.</p>}
    </section>
    {(tasks.error || comments.error) && <button className="secondary" onClick={() => retry(v => v + 1)}>Повторить загрузку карточки</button>}
  </section>;
}

export default function Leads({ client, kind = 'lead', onQueue, queueBuilder = false, queueDisabled = false, focusId, onOpenDeal }: { client: Client; kind?: EntityKind; onQueue: (draft: QueueDraft) => void; queueBuilder?: boolean; queueDisabled?: boolean; focusId?: string; onOpenDeal?: (id: string) => void }) {
  const w = words[kind];
  const [checked, setChecked] = useState<string[]>([]);
  const [stage, setStage] = useState('');
  const [query, setQuery] = useState('');
  const search = query.trim();
  const [start, setStart] = useState(0);
  const [listRefresh, setListRefresh] = useState(0);
  const [revision, retry] = useState(0);
  const [selected, select] = useState('');
  useEffect(() => { if (focusId) select(focusId); }, [focusId]);
  const [loaded, setLoaded] = useState<{ key: string; value: LeadList }>();
  const [failure, setFailure] = useState<{ key: string; message: string }>();
  const key = JSON.stringify([kind, stage, search, start, revision, listRefresh]);
  const currentKey = useRef(key); currentKey.current = key;
  const data = loaded?.key === key ? loaded.value : undefined;
  const error = failure?.key === key ? failure.message : '';
  const stages = loaded?.value.stages || [];
  useEffect(() => {
    let alive = true;
    const params = new URLSearchParams({ start: String(start) });
    if (stage) params.set('stage', stage);
    if (search) params.set('q', search);
    const timer = setTimeout(() => {
      client<LeadList>(`/${w.endpoint}?${params}`).then(value => {
        if (alive && key === currentKey.current) setLoaded({ key, value });
      }).catch(e => { if (alive && key === currentKey.current) setFailure({ key, message: e.message }); });
    }, search ? 300 : 0);
    return () => { alive = false; clearTimeout(timer); };
  }, [client, key, stage, start, search, w.endpoint]);
  useEffect(() => { setChecked([]); }, [key]);
  function refresh() { select(''); retry(v => v + 1); }
  return <div className="leads-workplace">
    <div className="lead-toolbar">
      <label className="lead-search">Поиск по названию<input type="search" value={query} maxLength={200} placeholder={`Введите название ${w.genitive}…`} onChange={e => { setQuery(e.target.value); setStart(0); select(''); }}/></label>
      <label>Стадия {w.genitive}<select value={stage} onChange={e => { setStage(e.target.value); setStart(0); select(''); }}><option value="">Все рабочие стадии</option>{stages.filter(s => s.semantics === 'P').map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
      <button className="secondary" onClick={refresh}>Обновить {w.plural}</button>
    </div>
    <p className="muted">Назначенные вам {w.plural} в работе.{kind === 'deal' ? ' Воронка «Продажа».' : ''} Звонки и результаты — на странице «Обзвон».</p>
    {data && <>
      <div className="lead-selection">
        <label className="checkbox"><input type="checkbox" checked={data.items.length > 0 && data.items.every(lead => checked.includes(lead.id))} disabled={!data.items.length || queueDisabled} onChange={e => setChecked(e.target.checked ? data.items.map(lead => lead.id) : [])}/>Выбрать страницу</label>
        <span>Выбрано: {checked.length}</span>
        <button disabled={queueDisabled || !checked.length} onClick={() => onQueue({ kind, items: data.items.filter(item => checked.includes(item.id)) })}>{queueBuilder ? 'Собрать очередь' : 'Передать в обзвон'}</button>
      </div>
      <p className="muted">Найдено: {data.total} · на этой странице: {data.items.length}</p>
    </>}
    <div className="leads-layout">
      <section className="lead-list" aria-label={kind === 'lead' ? 'Список лидов' : 'Список сделок'}>
        {error ? <div className="error" role="alert"><span>{error}</span><button className="secondary" onClick={refresh}>Повторить загрузку {kind === 'lead' ? 'лидов' : 'сделок'}</button></div>
          : !data ? <p role="status">Загружаем {w.plural}…</p> : <>
          {!data.items.length && <div className="card empty small"><h3>{w.empty} не найдено</h3><p>По заданным условиям ничего не найдено. Измените поиск или стадию.</p></div>}
          {data.items.map(lead => <div className="lead-selectable" key={lead.id}>
            <input type="checkbox" aria-label={`Выбрать ${w.label} ${lead.id}`} checked={checked.includes(lead.id)} disabled={queueDisabled} onChange={e => setChecked(ids => e.target.checked ? [...ids, lead.id] : ids.filter(id => id !== lead.id))}/>
            <button className={`lead-row ${selected === lead.id ? 'selected' : ''}`} aria-pressed={selected === lead.id} onClick={() => select(lead.id)}>
              <span className="lead-row-heading"><b>{kind === 'deal' ? lead.title : lead.name || lead.title}</b><small>#{lead.id}</small></span><small>{kind === 'deal' ? lead.name : lead.title}</small><span className="lead-stage">{lead.stage_name}</span><small>{lead.phones[0] || 'Телефон не указан'}</small>
            </button>
          </div>)}
          <div className="lead-pagination"><button className="secondary" disabled={start === 0} onClick={() => { setStart(Math.max(0, start - 50)); select(''); }}>Назад</button><button className="secondary" disabled={data.next === null} onClick={() => { if (data.next !== null) { setStart(data.next); select(''); } }}>Далее</button></div>
        </>}
      </section>
      <div className="lead-work-area">
        {selected ? <CrmCard key={`${kind}/${selected}/${revision}`} client={client} id={selected} kind={kind} onOpenDeal={onOpenDeal} onQueue={queueBuilder ? undefined : onQueue} onStageChanged={() => { setStart(0); setListRefresh(v => v + 1); }}/>
          : <section className="card empty small"><h3>Выберите {kind === 'lead' ? 'лида' : 'сделку'}</h3><p>Здесь появятся контакты, задачи и история комментариев.</p></section>}
      </div>
    </div>
  </div>;
}
