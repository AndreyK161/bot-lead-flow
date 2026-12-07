import { useEffect, useRef, useState } from 'react';
import type { Client } from './types';
import type { Lead, EntityKind } from './Leads';

export interface CrmStage { id: string; name: string; semantics: string; qualifies_lead?: boolean }
export default function StageEditor({ client, kind, record, stages, enabled, qualificationEnabled = false, onApplied, onRefresh }: {
  client: Client; kind: EntityKind; record: Lead; stages: CrmStage[]; enabled: boolean; qualificationEnabled?: boolean;
  onApplied: (record: Lead) => void; onRefresh: () => void;
}) {
  const [target, setTarget] = useState(record.stage_id);
  const [name, setName] = useState(record.first_name || '');
  const [phone, setPhone] = useState(record.phones[0] || '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState('');
  const running = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { setTarget(record.stage_id); }, [record.stage_id]);
  const qualityStages = kind === 'lead' ? stages.filter(stage => stage.qualifies_lead || stage.name.replace(/\s+/g, ' ').trim().toLocaleLowerCase('ru') === 'качественный лид') : [];
  const qualityStage = qualityStages.length === 1 ? qualityStages[0] : undefined;
  const handoffEnabled = !!qualityStage && (enabled || qualificationEnabled);
  const selectedStage = stages.find(stage => stage.id === target);
  const qualifying = kind === 'lead' && selectedStage?.id === qualityStage?.id && !!qualityStage;
  const validQualification = !!name.trim() && /^\+?[0-9() .-]+$/.test(phone.trim()) && phone.replace(/\D/g, '').length >= 7 && phone.replace(/\D/g, '').length <= 15;
  async function save() {
    if ((!enabled && !(qualifying && handoffEnabled)) || running.current || target === record.stage_id || error || (qualifying && !validQualification)) return;
    running.current = true; setBusy(true); setError(''); setSaved('');
    try {
      const value = await client<{ record: Lead; changed: boolean }>(`/${kind === 'lead' ? 'leads' : 'deals'}/${record.id}/stage`, 'POST', {
        stage_id: target, expected_stage_id: record.stage_id, expected_updated_at: record.updated_at,
        ...(qualifying ? { qualification: { name: name.trim(), phone: phone.trim() } } : {}),
      });
      if (alive.current) { onApplied(value.record); setSaved(kind === 'lead' && value.record.qualified ? (value.changed ? 'Квалификация подтверждена. Проверяем результат роботов Битрикса.' : 'Лид уже квалифицирован. Проверяем связанную сделку.') : value.changed ? 'Стадия сохранена и подтверждена Битриксом.' : 'В Битриксе уже установлена эта стадия.'); }
    } catch (reason) { if (alive.current) setError((reason as Error).message); }
    finally { running.current = false; if (alive.current) setBusy(false); }
  }
  if (!enabled && !handoffEnabled) return <p className="notice">Изменение стадий в приложении пока не включено. Можно перейти в карточку Битрикс24.</p>;
  const finalStage = selectedStage?.semantics;
  return <section className="crm-stage-editor" aria-label="Изменение стадии">
    <h3>{enabled ? 'Изменить стадию' : 'Передача в продажу'}</h3>
    {handoffEnabled && !record.qualified && target !== qualityStage?.id && <div className="actions"><button disabled={busy || !!error} onClick={() => { setTarget(qualityStage!.id); setSaved(''); }}>Передать в продажу</button></div>}
    {!enabled && <p className="muted">Сейчас включена только передача в «Качественный лид». Остальные стадии показаны в списке, но их изменение выключено в настройках приложения.</p>}
    <label>Новая стадия<select value={target} disabled={busy || !!error} onChange={e => { setTarget(e.target.value); setSaved(''); }}>
      {!stages.some(stage => stage.id === record.stage_id) && <option value={record.stage_id}>{record.stage_name}</option>}
      {stages.map(stage => <option value={stage.id} key={stage.id} disabled={(!enabled && stage.id !== record.stage_id && stage.id !== qualityStage?.id) || (kind === 'lead' && !!record.qualified && stage.id !== record.stage_id && qualityStages.some(quality => quality.id === stage.id))}>{stage.name}</option>)}
    </select></label>
    {qualifying && <p className="notice">После перехода в «Качественный лид» сделку создадут роботы Битрикса. Здесь появится ссылка, когда она будет найдена.</p>}
    {qualifying && <fieldset disabled={busy || !!error}>
      <legend>Данные для квалификации</legend>
      <label>Имя клиента<input value={name} onChange={e => setName(e.target.value)} maxLength={255} autoComplete="off" required /></label>
      <label>Телефон клиента<input type="tel" value={phone} onChange={e => setPhone(e.target.value)} maxLength={80} autoComplete="off" required /></label>
      <p className="muted">Ответственный менеджер в сделке будет назначен автоматически из ответственного за лид. Остальные телефоны сохранятся.</p>
      {!validQualification && <p className="notice">Укажите имя и телефон клиента (от 7 до 15 цифр).</p>}
    </fieldset>}
    <p className="muted">Переход может запустить настроенных в Битриксе роботов.</p>
    {target !== record.stage_id && ['S', 'F'].includes(finalStage || '') && <p className="notice">Эта стадия завершает обработку клиента. Проверьте выбор перед сохранением.</p>}
    <div className="actions"><button disabled={busy || !!error || (qualifying && !validQualification) || target === record.stage_id || !stages.some(stage => stage.id === target)} onClick={() => void save()}>{busy ? 'Сохраняем стадию…' : qualifying ? 'Подтвердить передачу в продажу' : 'Сохранить стадию'}</button><button className="secondary" disabled={busy} onClick={onRefresh}>Обновить карточку</button></div>
    {error && <p className="error" role="alert">{error}</p>}
    {saved && <p className="notice" role="status">{saved}</p>}
  </section>;
}
