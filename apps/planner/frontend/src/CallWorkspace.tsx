import { useEffect, useState } from 'react';
import type { Client } from './types';
import Leads, { CrmCard, type EntityKind, type QueueDraft } from './Leads';
import { LeadCallPanel, useLeadDialer } from './LeadDialer';

export default function CallWorkspace({ client, visible, draft, onDraftChange, onOpenDeal }: { client: Client; visible: boolean; draft?: QueueDraft; onDraftChange: (draft: QueueDraft | undefined) => void; onOpenDeal?: (id: string) => void }) {
  const dialer = useLeadDialer(client);
  const [kind, setKind] = useState<EntityKind>('lead');
  const [auto, setAuto] = useState(false);
  const [selected, select] = useState('');
  useEffect(() => { if (draft) { setKind(draft.kind); select(''); } }, [draft]);
  const disabled = dialer.busy || dialer.loading || dialer.active || !dialer.config?.available;
  async function build(value: QueueDraft) {
    const saved = await dialer.create(value.items.map(item => item.id), auto, false, value.kind);
    if (saved) { onDraftChange(undefined); select(''); }
  }
  const queueKind = dialer.queue?.session.entity_type || kind;
  const currentId = selected || dialer.queue?.current?.entity_id;
  return <div className="call-workspace">
    <p className="muted">Здесь формируется очередь, запускаются звонки и сохраняются результаты. Создание очереди не запускает звонок.</p>
    {dialer.config && !dialer.config.available && <p className="notice">Звонки недоступны: {dialer.config.message}</p>}
    <LeadCallPanel dialer={dialer} onSelect={select}/>
    {visible && currentId && <CrmCard key={`${queueKind}/${currentId}/${dialer.queue?.summary.completed}/${dialer.queue?.comments?.filter(c => c.status === 'sent').length}`} client={client} id={currentId} kind={queueKind} onOpenDeal={onOpenDeal}/>}
    {visible && !dialer.active && <>
      <section className="card call-builder"><h2>Сформировать очередь</h2>
        <label>Кого обзваниваем<select value={kind} onChange={e => { setKind(e.target.value as EntityKind); onDraftChange(undefined); }}><option value="lead">Лиды</option><option value="deal">Сделки · Продажа</option></select></label>
        <label className="checkbox"><input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} disabled={dialer.busy}/>Автопереход после недозвона</label>
        {draft && <div className="notice"><h3>Выбранные {draft.kind === 'lead' ? 'лиды' : 'сделки'} · {draft.items.length}</h3><p>{draft.items.map(item => item.title).join(' · ')}</p><div className="actions"><button disabled={disabled} onClick={() => void build(draft)}>Создать очередь из выбранных</button><button className="secondary" onClick={() => onDraftChange(undefined)}>Очистить выбор</button></div></div>}
      </section>
      <Leads key={kind} client={client} kind={kind} queueBuilder queueDisabled={disabled} onOpenDeal={onOpenDeal} onQueue={value => void build(value)}/>
    </>}
    {dialer.active && draft && <p className="notice">Выбор из списка сохранён. Чтобы создать новую очередь, сначала завершите текущую.</p>}
  </div>;
}
