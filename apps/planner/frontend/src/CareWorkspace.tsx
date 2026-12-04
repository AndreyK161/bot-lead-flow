import { useEffect, useRef, useState, type FormEvent } from 'react';
import type { Client, Employee } from './types';
import type { CareTab, CareClient, CareList, CareDetail, CareReferral, CareConfig, CareStat, CareStaff, CareCalculation, CareDistribution, CareVariant, CareStats } from './outreachTypes';

const resultNames: Record<string, string> = { reached: 'Дозвонился', missed: 'Недозвон', not_called: 'Не звонил' };
const recommendationNames: Record<string, string> = { not_discussed: 'Не обсуждали', discussed: 'Обсудили', promised: 'Обещал контакт', given: 'Передал контакт' };
const dayLabel = (day?: string | null) => day ? new Date(day + 'T12:00:00+03:00').toLocaleDateString('ru-RU', { timeZone: 'Europe/Moscow' }) : '—';
const daysBefore = (today: string, count: number) => {
  const cursor = new Date(today + 'T12:00:00Z');
  return Array.from({ length: count }, (_, i) => { const day = new Date(cursor); day.setUTCDate(day.getUTCDate() - count + i); return day.toISOString().slice(0, 10); });
};
const errorText = (error: unknown) => error instanceof Error ? error.message : 'Не удалось выполнить действие.';
const validPhone = (value: string) => /^\+?[0-9() .-]+$/.test(value.trim()) && value.replace(/\D/g, '').length >= 10 && value.replace(/\D/g, '').length <= 15;

function ClientCard({ client, id, user, today, visible, onUpdated, onClose, onDirty }: { client: Client; id: string; user: Employee; today: string; visible: boolean; onUpdated: () => void; onClose: () => void; onDirty: (dirty: boolean) => void }) {
  const [detail, setDetail] = useState<CareDetail>();
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [claimed, setClaimed] = useState(false);
  const [revision, refresh] = useState(0);
  const [date, setDate] = useState('');
  const [result, setResult] = useState('reached');
  const [previous, setPrevious] = useState(false);
  const [previousDate, setPreviousDate] = useState('');
  const [recommendations, setRecommendations] = useState('not_discussed');
  const [comment, setComment] = useState('');
  const [referrals, setReferrals] = useState<Array<{ key: string; name: string; phone: string }>>([]);
  const [reason, setReason] = useState('');
  const [key, setKey] = useState(() => crypto.randomUUID());
  const saving = useRef(false);
  const alive = useRef(true);
  const cardElement = useRef<HTMLElement>(null);
  const editing = useRef(false);
  useEffect(() => { if (!editing.current) setDate(today); }, [today]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    let alive = true; setLoadError('');
    client<CareDetail>(`/outreach/clients/${encodeURIComponent(id)}`).then(value => {
      if (!alive) return; setDetail(value); setDate(current => current || value.today);
      setClaimed(value.client.claimed_by === user.id && value.client.claimed_until > Date.now() / 1000);
    }).catch(error => { if (alive) setLoadError(errorText(error)); });
    return () => { alive = false; };
  }, [client, id, user.id, revision]);
  // Renew only while this card is actively in view. Drafts survive navigation.
  useEffect(() => {
    if (!claimed || !visible) return;
    let alive = true;
    const renew = () => client(`/outreach/clients/${encodeURIComponent(id)}/claim`, 'POST', {}).catch(error => {
      if (alive) { setClaimed(false); setError(errorText(error)); }
    });
    const timer = setInterval(() => void renew(), 240000);
    const focus = () => void renew();
    window.addEventListener('focus', focus);
    return () => { alive = false; clearInterval(timer); window.removeEventListener('focus', focus); };
  }, [client, id, claimed, visible]);
  useEffect(() => {
    if (detail && visible) cardElement.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, [detail?.client.id]);
  const changed = () => { editing.current = true; onDirty(true); setNotice(''); };
  async function begin() {
    if (saving.current) return; saving.current = true; setBusy(true); setError('');
    try { await client(`/outreach/clients/${encodeURIComponent(id)}/claim`, 'POST', {}); if (alive.current) { setClaimed(true); setNotice('Карточка закреплена за вами на время работы.'); onUpdated(); } }
    catch (error) { if (alive.current) setError(errorText(error)); }
    finally { saving.current = false; if (alive.current) setBusy(false); }
  }
  async function save(event: FormEvent) {
    event.preventDefault(); if (!claimed || saving.current || !date || referrals.some(row => !validPhone(row.phone))) return;
    if (result === 'not_called' && !window.confirm('Сохранить «Не звонил» и запретить дальнейшие звонки этому клиенту?')) return;
    saving.current = true; setBusy(true); setError(''); setNotice('');
    try {
      await client(`/outreach/clients/${encodeURIComponent(id)}/calls`, 'POST', { request_key: key, call_date: date, result, previous_contact: previous, previous_date: previousDate || null, recommendations, comment, referrals: referrals.map(({ name, phone }) => ({ name, phone })) });
      if (alive.current) { setClaimed(false); setComment(''); setPrevious(false); setPreviousDate(''); setReferrals([]); setRecommendations('not_discussed'); setKey(crypto.randomUUID()); setNotice('Результат сохранён. Следующий контакт рассчитан автоматически.'); editing.current = false; setDate(today); onDirty(false); onUpdated(); refresh(value => value + 1); }
    } catch (error) { if (alive.current) { const message = errorText(error); setError(message); if (message.includes('Закрепление карточки истекло')) setClaimed(false); } }
    finally { saving.current = false; if (alive.current) setBusy(false); }
  }
  async function restriction(blocked: boolean) {
    if (saving.current || blocked && !reason.trim()) return;
    if (!window.confirm(blocked ? 'Запретить дальнейшие звонки клиенту?' : 'Снять запрет звонков?')) return;
    saving.current = true; setBusy(true); setError('');
    try { await client(`/outreach/clients/${encodeURIComponent(id)}/restriction`, 'PATCH', { blocked, reason: reason.trim() }); if (alive.current) { setClaimed(false); setReason(''); onUpdated(); refresh(value => value + 1); setNotice(blocked ? 'Запрет звонков сохранён.' : 'Запрет звонков снят.'); } }
    catch (error) { if (alive.current) setError(errorText(error)); }
    finally { saving.current = false; if (alive.current) setBusy(false); }
  }
  return <section ref={cardElement} className="card care-detail" aria-label="Карточка сопровождения">
    <div className="section-heading compact"><div><p className="eyebrow">СОПРОВОЖДЕНИЕ · #{id}</p><h2>{detail?.client.name || 'Карточка клиента'}</h2></div><div className="actions"><button className="secondary" disabled={busy} onClick={() => { setError(''); refresh(value => value + 1); }}>Обновить карточку</button><button className="secondary" disabled={busy} onClick={onClose}>Закрыть карточку</button></div></div>
    {loadError && <p className="error" role="alert">{loadError} <button className="secondary" onClick={() => refresh(value => value + 1)}>Повторить загрузку</button></p>}
    {!detail && !loadError && <p role="status">Загружаем карточку…</p>}
    {detail && <>
      <dl className="care-facts"><div><dt>Телефон</dt><dd>{detail.client.phone || 'Не указан'}</dd></div><div><dt>Продажник</dt><dd>{detail.client.sales_owner || (detail.client.sales_owner_raw ? 'Требует уточнения' : 'Общая очередь')}</dd></div><div><dt>Стадия</dt><dd>{detail.client.stage}</dd></div><div><dt>Регион</dt><dd>{detail.client.region || 'Не указан'}</dd></div><div><dt>Следующий контакт</dt><dd>{detail.client.task.label} · {dayLabel(detail.client.task.next_date)}</dd></div></dl>
      <a href={detail.client.crm_url} target="_blank" rel="noreferrer">Открыть сделку в Битриксе →</a>
      {!!detail.client.do_not_contact && <p className="notice"><strong>Не звонить.</strong> {detail.client.restriction_reason}</p>}
      {!detail.client.do_not_contact && !claimed && <div className="actions"><button disabled={busy} onClick={() => void begin()}>Начать работу с клиентом</button><span className="muted">Карточка временно закрепится за вами.</span></div>}
      {!detail.client.do_not_contact && <form onSubmit={event => void save(event)} className="care-call-form">
        <h3>Результат общения</h3>
        <fieldset disabled={busy || !claimed}>
          <div className="care-form-grid"><label>Дата общения<input type="date" value={date} max={today} required onChange={event => { setDate(event.target.value); changed(); }}/></label><label>Результат<select value={result} onChange={event => { setResult(event.target.value); changed(); }}>{Object.entries(resultNames).map(([key, text]) => <option value={key} key={key}>{text}</option>)}</select></label></div>
          <label className="checkbox"><input type="checkbox" checked={previous} required={result === 'not_called'} onChange={event => { setPrevious(event.target.checked); if (!event.target.checked) setPreviousDate(''); changed(); }}/>Ранее общались с клиентом по этой теме</label>
          {previous && <label>Дата предыдущего общения, если известна<input type="date" value={previousDate} max={date} onChange={event => { setPreviousDate(event.target.value); changed(); }}/></label>}
          {result === 'not_called' && <p className="notice">Этот результат прекращает дальнейшие задачи для клиента. Снять запрет сможет руководитель.</p>}
          <label>Рекомендации и агентские контакты<select value={recommendations} onChange={event => { setRecommendations(event.target.value); changed(); }}>{Object.entries(recommendationNames).map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select></label>
          <label>Комментарий и договорённости<textarea value={comment} maxLength={5000} onChange={event => { setComment(event.target.value); changed(); }}/></label>
          {referrals.map((row, index) => <div className="care-referral-row" key={row.key}><label>Имя контакта {index + 1}<input value={row.name} maxLength={160} onChange={event => { setReferrals(rows => rows.map(item => item.key === row.key ? { ...item, name: event.target.value } : item)); changed(); }}/></label><label>Телефон контакта {index + 1}<input type="tel" required maxLength={80} value={row.phone} onChange={event => { setReferrals(rows => rows.map(item => item.key === row.key ? { ...item, phone: event.target.value } : item)); changed(); }}/></label><button className="secondary" type="button" onClick={() => { setReferrals(rows => rows.filter(item => item.key !== row.key)); changed(); }}>Удалить контакт {index + 1}</button></div>)}
          <div className="actions"><button className="secondary" type="button" disabled={referrals.length >= 20} onClick={() => { setReferrals(rows => [...rows, { key: crypto.randomUUID(), name: '', phone: '' }]); changed(); }}>Добавить агентский контакт</button><button type="submit" disabled={referrals.some(row => !validPhone(row.phone))}>{busy ? 'Сохраняем…' : 'Сохранить результат общения'}</button></div>
        </fieldset>
      </form>}
      <details className="care-restriction"><summary>Ограничения связи</summary>{detail.client.do_not_contact ? user.role === 'supervisor' ? <button className="secondary" disabled={busy} onClick={() => void restriction(false)}>Снять запрет звонков</button> : <p className="muted">Снять запрет может руководитель.</p> : <><label>Причина запрета<input value={reason} maxLength={500} onChange={event => setReason(event.target.value)}/></label><button className="secondary" disabled={busy || !reason.trim()} onClick={() => void restriction(true)}>Запретить звонки</button></>}</details>
      <h3>История общения</h3>{detail.calls.length === 200 && <p className="muted">Показаны последние 200 записей.</p>}{!detail.calls.length && <p className="muted">Звонков пока нет. История из прежней таблицы ещё не загружена.</p>}
      <div className="care-history">{detail.calls.map(call => <article key={call.id}><div className="row"><strong>{resultNames[call.result]}</strong><span>{dayLabel(call.call_date)} · {call.employee_name}</span></div><p className="muted">Стадия: {call.stage_at_call} · Рекомендации: {recommendationNames[call.recommendations]}</p>{!!call.previous_contact && <p className="muted">Общались ранее{call.previous_date ? `: ${dayLabel(call.previous_date)}` : ''}</p>}{call.comment && <p className="care-comment">{call.comment}</p>}</article>)}</div>
      <h3>Агентские контакты клиента</h3>{detail.referrals.map(row => <p key={row.id}>{row.name || 'Без имени'} · {row.phone} · {dayLabel(row.given_date)} · {row.employee_name}</p>)}{!detail.referrals.length && <p className="muted">Пока нет.</p>}
    </>}
    {notice && <p className="notice" role="status">{notice}</p>}{error && <p className="error" role="alert">{error}</p>}
  </section>;
}

function CareBars({ title, values, labels }: { title: string; values: Record<string, number>; labels?: Record<string, string> }) {
  const rows = Object.entries(values).sort((a, b) => b[1] - a[1]);
  const shown = rows.slice(0, 8);
  if (rows.length > 8) shown.push(['Остальные', rows.slice(8).reduce((sum, row) => sum + row[1], 0)]);
  const max = Math.max(1, ...shown.map(row => row[1]));
  return <section className="card"><h3>{title}</h3>{shown.length ? shown.map(([name, count]) => <div className="care-bar" key={name}><span>{labels?.[name] || name}</span><meter min={0} max={max} value={count} aria-label={`${labels?.[name] || name}: ${count}`}/><strong>{count}</strong></div>) : <p className="muted">Данных пока нет.</p>}</section>;
}

function Variants({ variants, selected, onSelect, disabled = false }: { variants: CareVariant[]; selected: number; onSelect: (index: number) => void; disabled?: boolean }) {
  return <div className="care-variants">{variants.map((variant, index) => <section key={index} className={`card care-variant ${selected === index ? 'selected' : ''}`}><label className="checkbox"><input type="radio" name="care-variant" checked={selected === index} disabled={disabled} onChange={() => onSelect(index)}/>Вариант {index + 1} · разница {variant.spread}</label>{variant.assignments.map(row => <div className="care-assignment" key={row.employee_id}><strong>{row.name} · {row.count} лидов</strong><span>{row.dates.map(dayLabel).join(', ') || 'Нет дат'}</span></div>)}</section>)}</div>;
}

function Distribution({ client, config }: { client: Client; config: CareConfig }) {
  const [participants, setParticipants] = useState<Array<{ id: number; name: string; bitrix_id: number }>>([]);
  const [selected, setSelected] = useState<number[]>([]);
  const [stages, setStages] = useState(['IN_PROCESS']);
  const [period, setPeriod] = useState(3);
  const [dates, setDates] = useState(() => daysBefore(config.today, 3));
  const [replacement, setReplacement] = useState('');
  const [calculation, setCalculation] = useState<CareCalculation>();
  const [variant, setVariant] = useState(0);
  const [history, setHistory] = useState<CareDistribution[]>([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [revision, refresh] = useState(0);
  const saving = useRef(false);
  const calculationDay = useRef(config.today);
  useEffect(() => {
    if (calculationDay.current !== config.today) { setDates(daysBefore(config.today, period)); setCalculation(undefined); setNotice('Наступил новый рабочий день. Распределение нужно рассчитать заново.'); calculationDay.current = config.today; }
  }, [config.today, period]);
  useEffect(() => { let alive = true; setError(''); Promise.all([client<{ items: typeof participants }>('/outreach/participants'), client<{ items: CareDistribution[] }>('/outreach/distributions')]).then(([people, runs]) => { if (alive) { setParticipants(people.items); setHistory(runs.items); } }).catch(error => { if (alive) setError(errorText(error)); }); return () => { alive = false; }; }, [client, revision]);
  const invalidate = () => { setCalculation(undefined); setNotice(''); };
  async function action(kind: 'calculate' | 'replace' | 'confirm') {
    if (saving.current) return;
    if (kind === 'confirm' && !window.confirm('Подтвердить выбранное распределение на сегодня? Сохранённое распределение нельзя изменить.')) return;
    saving.current = true; setBusy(true); setError(''); setNotice('');
    try {
      if (kind === 'confirm') { await client(`/outreach/distributions/${calculation!.id}/confirm`, 'POST', { variant_index: variant }); setNotice('Распределение сохранено. Ответственные в Битриксе и планы дня не изменялись.'); setCalculation(undefined); refresh(value => value + 1); }
      else {
        const result = await client<CareCalculation>(kind === 'replace' ? `/outreach/distributions/${calculation!.id}/replace-date` : '/outreach/distributions/calculate', 'POST', kind === 'replace' ? { day: replacement } : { period, dates, stage_ids: stages, employee_ids: selected });
        setCalculation(result); setDates(result.dates); setVariant(0);
      }
    } catch (error) { setError(errorText(error)); }
    finally { saving.current = false; setBusy(false); }
  }
  return <>
    <section className="card"><h2>Распределение старых лидов</h2><p className="muted">Дата создания передаётся одному менеджеру целиком. Расчёт выбирает до шести оптимальных вариантов.</p>
      {config.can_confirm ? <fieldset disabled={busy}>
        <label>Период<select value={period} onChange={event => { const count = Number(event.target.value); setPeriod(count); setDates(daysBefore(config.today, count)); invalidate(); }}>{config.periods.map(count => <option value={count} key={count}>{count} дней</option>)}</select></label>
        <details><summary>Проверить и изменить даты</summary><div className="care-date-grid">{dates.map((day, index) => <label key={index}>Дата {index + 1}<input type="date" value={day} max={daysBefore(config.today, 1)[0]} onChange={event => { setDates(rows => rows.map((value, i) => i === index ? event.target.value : value)); invalidate(); }}/></label>)}</div></details>
        <div className="care-checks">{config.stages.map(stage => <label className="checkbox" key={stage.id}><input type="checkbox" checked={stages.includes(stage.id)} onChange={event => { setStages(rows => event.target.checked ? [...rows, stage.id] : rows.filter(id => id !== stage.id)); invalidate(); }}/>{stage.name}</label>)}</div>
        <h3>Участники · от 1 до 4</h3><div className="care-checks">{participants.map(person => <label className="checkbox" key={person.id}><input type="checkbox" checked={selected.includes(person.id)} disabled={!selected.includes(person.id) && selected.length >= 4} onChange={event => { setSelected(rows => event.target.checked ? [...rows, person.id] : rows.filter(id => id !== person.id)); invalidate(); }}/>{person.name}</label>)}</div>
        {!participants.length && <p className="notice">Руководителю нужно включить участников во вкладке «Настройки» и проверить их ID Битрикса в разделе сотрудников.</p>}
        <button disabled={!selected.length || !stages.length || dates.some(day => !day) || new Set(dates).size !== dates.length} onClick={() => void action('calculate')}>{busy ? 'Проверяем Битрикс и считаем…' : 'Рассчитать распределение'}</button>
      </fieldset> : <p className="notice">Рассчитывать и подтверждать распределение может руководитель или сотрудник с отдельным правом.</p>}
    </section>
    {calculation && <section className="care-calculation"><div className="section-heading"><h2>Найдено {calculation.total} лидов</h2><span className="muted">{calculation.has_more ? 'Показаны 6 оптимальных вариантов' : `${calculation.variants.length} вариантов`}</span></div><p className="muted">{Object.entries(calculation.counts).map(([day, count]) => `${dayLabel(day)}: ${count}`).join(' · ')}</p>
      {Object.values(calculation.counts).some(count => count === 0) && <div className="card"><label>Заменить первую пустую дату<input type="date" value={replacement} max={daysBefore(config.today, 1)[0]} onChange={event => setReplacement(event.target.value)}/></label><button className="secondary" disabled={busy || !replacement || dates.includes(replacement)} onClick={() => void action('replace')}>Заменить и пересчитать</button></div>}
      <Variants variants={calculation.variants} selected={variant} onSelect={setVariant} disabled={busy}/>
      {!!calculation.variants.length && <button disabled={busy} onClick={() => void action('confirm')}>Подтвердить распределение</button>}
      <p className="notice">Подтверждение сохраняет распределение в истории. Оно не меняет ответственных в CRM и не создаёт задачи в плане дня.</p>
    </section>}
    {error && <p className="error" role="alert">{error} <button className="secondary" disabled={busy} onClick={() => refresh(value => value + 1)}>Обновить участников и историю</button></p>}{notice && <p className="notice" role="status">{notice}</p>}
    <section className="card"><h2>История распределений</h2>{!history.length && <p className="muted">Подтверждённых распределений пока нет.</p>}{history.map(run => <details className="care-history-run" key={run.id}><summary>{dayLabel(run.workday)} · {run.payload.variant.assignments.reduce((sum, item) => sum + item.count, 0)} лидов</summary>{run.payload.variant.assignments.map(row => <p key={row.employee_id}><strong>{row.name}: {row.count}</strong> · {row.dates.map(dayLabel).join(', ')}</p>)}</details>)}</section>
  </>;
}

function StaffRow({ client, row, onSaved }: { client: Client; row: CareStaff; onSaved: () => void }) {
  const [values, setValues] = useState({ sales_owner: row.sales_owner, report_group: row.report_group, distribution_enabled: !!row.distribution_enabled, can_confirm: !!row.can_confirm });
  const [busy, setBusy] = useState(false); const [error, setError] = useState(''); const [notice, setNotice] = useState(''); const saving = useRef(false);
  async function save(event: FormEvent) { event.preventDefault(); if (saving.current) return; saving.current = true; setBusy(true); setError(''); setNotice(''); try { await client(`/outreach/staff/${row.id}`, 'PATCH', values); setNotice('Настройки сохранены.'); onSaved(); } catch (error) { setError(errorText(error)); } finally { saving.current = false; setBusy(false); } }
  async function access(enabled: boolean) {
    if (saving.current || !window.confirm(enabled ? `Разрешить ${row.name} входить в сайт через Telegram с правами менеджера?` : `Закрыть ${row.name} вход в сайт через Telegram?`)) return;
    saving.current = true; setBusy(true); setError(''); setNotice('');
    try { await client(`/outreach/staff/${row.id}/access`, 'POST', { enabled }); setNotice(enabled ? 'Вход через Telegram открыт. Менеджер может войти своей учётной записью.' : 'Вход через Telegram закрыт.'); }
    catch (error) { setError(errorText(error)); }
    finally { saving.current = false; setBusy(false); }
  }
  return <form className="card care-staff" onSubmit={event => void save(event)}><h3>{row.name}</h3><p className="muted">Битрикс: {row.bitrix_id || 'не привязан'} · Telegram: {row.telegram_id || 'не привязан'} · {row.active ? 'Активен' : 'Отключён'}</p><fieldset disabled={busy || !row.active}><label>Имя в поле «Продажник», если требуется<input value={values.sales_owner} maxLength={160} onChange={event => setValues(value => ({ ...value, sales_owner: event.target.value }))}/></label><label>Группа статистики<select value={values.report_group} onChange={event => setValues(value => ({ ...value, report_group: event.target.value as 'main' | 'separate' }))}><option value="main">Основная</option><option value="separate">Отдельная</option></select></label><label className="checkbox"><input type="checkbox" checked={values.distribution_enabled} disabled={!row.bitrix_id || row.role !== 'manager'} onChange={event => setValues(value => ({ ...value, distribution_enabled: event.target.checked }))}/>Участвует в распределении</label><label className="checkbox"><input type="checkbox" checked={values.can_confirm} onChange={event => setValues(value => ({ ...value, can_confirm: event.target.checked }))}/>Может подтверждать распределение</label><button>Сохранить настройки {row.name}</button></fieldset>{row.role === 'manager' && <div className="actions"><button className="secondary" type="button" disabled={busy || !row.active || !row.telegram_id || !row.bitrix_id} onClick={() => void access(true)}>Открыть вход через Telegram</button><button className="quiet" type="button" disabled={busy || !row.telegram_id || !row.bitrix_id} onClick={() => void access(false)}>Закрыть вход через Telegram</button></div>}{error && <p className="error" role="alert">{error}</p>}{notice && <p className="notice" role="status">{notice}</p>}</form>;
}

export default function CareWorkspace({ client, user, today, visible, onPeople }: { client: Client; user: Employee; today: string; visible: boolean; onPeople: () => void }) {
  const [tab, setTab] = useState<CareTab>('all'); const [started, setStarted] = useState(false);
  const [config, setConfig] = useState<CareConfig>(); const [configRevision, refreshConfig] = useState(0);
  const [listing, setListing] = useState<CareList>(); const [referrals, setReferrals] = useState<{ items: CareReferral[]; total: number; next: number | null }>();
  const [stats, setStats] = useState<CareStats>(); const [staff, setStaff] = useState<CareStaff[]>([]);
  const [query, setQuery] = useState(''); const [search, setSearch] = useState(''); const [owner, setOwner] = useState(''); const [stage, setStage] = useState(''); const [mine, setMine] = useState(false); const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState(''); const [dirty, setDirty] = useState(false);
  const [start, setStart] = useState(() => daysBefore(today, 30)[0]); const [end, setEnd] = useState(today); const [group, setGroup] = useState('main');
  const [revision, refresh] = useState(0); const [loading, setLoading] = useState(false); const [error, setError] = useState(''); const [configError, setConfigError] = useState('');
  const [exporting, setExporting] = useState(false);
  const [syncPending, setSyncPending] = useState(false); const [syncError, setSyncError] = useState('');
  const savingSync = useRef(false);
  const supervisor = user.role === 'supervisor';
  const clientView = ['all', 'planned', 'queue'].includes(tab);
  useEffect(() => { if (visible) setStarted(true); }, [visible]);
  useEffect(() => { const timer = setTimeout(() => { setSearch(query.trim()); setOffset(0); }, 300); return () => clearTimeout(timer); }, [query]);
  useEffect(() => { if (!started) return; let alive = true; setConfigError(''); client<CareConfig>('/outreach/config').then(value => { if (alive) setConfig(value); }).catch(error => { if (alive) setConfigError(errorText(error)); }); return () => { alive = false; }; }, [client, started, configRevision, today]);
  useEffect(() => {
    if (!started || !visible) return;
    let alive = true; setLoading(true); setError('');
    const params = new URLSearchParams({ q: search, offset: String(offset) });
    let promise: Promise<unknown>;
    if (clientView) { params.set('view', tab); params.set('owner', owner); params.set('stage', stage); params.set('mine', String(mine)); setListing(undefined); promise = client<CareList>(`/outreach/clients?${params}`).then(value => { if (alive) { setListing(value); if (value.sync?.status === 'running') setSyncPending(true); } }); }
    else if (tab === 'referrals') { setReferrals(undefined); promise = client<typeof referrals>(`/outreach/referrals?${params}`).then(value => { if (alive) setReferrals(value); }); }
    else if (tab === 'stats') { setStats(undefined); promise = start && end && start <= end ? client<typeof stats>(`/outreach/stats?${new URLSearchParams({ start, end })}`).then(value => { if (alive) setStats(value); }) : Promise.resolve(); }
    else if (tab === 'settings') promise = client<{ items: CareStaff[] }>('/outreach/staff').then(value => { if (alive) setStaff(value.items); });
    else promise = Promise.resolve();
    promise.catch(error => { if (alive) setError(errorText(error)); }).finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [client, started, visible, tab, clientView, search, offset, owner, stage, mine, start, end, revision, today]);
  useEffect(() => {
    if (!syncPending || !visible) return; let alive = true;
    const timer = setInterval(() => { void client<CareList>('/outreach/clients?view=all').then(value => {
      if (!alive) return;
      if (value.sync && value.sync.status !== 'running') { setSyncPending(false); refresh(value => value + 1); if (value.sync.status !== 'done') setSyncError(value.sync.message || 'Синхронизация не завершена.'); }
    }).catch(error => { if (alive) { setSyncPending(false); setSyncError(errorText(error)); } }); }, 3000);
    return () => { alive = false; clearInterval(timer); };
  }, [client, syncPending, visible]);
  useEffect(() => { if (!dirty) return; const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); }; window.addEventListener('beforeunload', warn); return () => window.removeEventListener('beforeunload', warn); }, [dirty]);
  function open(id: string) { if (selected === id) return; if (selected !== id && dirty && !window.confirm('Открыть другого клиента и отменить несохранённый результат?')) return; if (selected && selected !== id) void client(`/outreach/clients/${encodeURIComponent(selected)}/claim`, 'DELETE').catch(() => undefined); setSelected(id); setDirty(false); }
  function close() { if (dirty && !window.confirm('Закрыть карточку без сохранения результата?')) return; void client(`/outreach/clients/${encodeURIComponent(selected)}/claim`, 'DELETE').catch(() => undefined); setSelected(''); setDirty(false); document.querySelector('.care-client.selected')?.scrollIntoView({ block: 'center' }); }
  async function exportCsv() {
    if (exporting) return; setExporting(true); setError('');
    try {
      const params = new URLSearchParams({ view: tab, q: search, owner, stage, mine: String(mine) });
      const data = await client<{ rows: string[][] }>(`/outreach/export?${params}`);
      const escaped = (value: string) => { const safe = /^[\s]*[=+\-@]/.test(value) ? "'" + value : value; return '"' + safe.replaceAll('"', '""') + '"'; };
      const csv = '\ufeff' + data.rows.map(row => row.map(escaped).join(';')).join('\r\n');
      const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
      const link = document.createElement('a'); link.href = url; link.download = `Сопровождение-${today}.csv`; document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { setError(errorText(error)); }
    finally { setExporting(false); }
  }
  async function sync() { if (savingSync.current) return; savingSync.current = true; setSyncPending(true); setSyncError(''); try { await client('/outreach/sync', 'POST', {}); } catch (error) { setSyncPending(false); setSyncError(errorText(error)); } finally { savingSync.current = false; } }
  const tabs: [CareTab, string][] = [['all', 'Все клиенты'], ['planned', 'Плановый обзвон'], ['queue', 'Общая очередь'], ['referrals', 'Агентские контакты'], ['stats', 'Статистика'], ['distribution', 'Распределение'], ...(supervisor ? [['settings', 'Настройки'] as [CareTab, string]] : [])];
  const filteredStats = stats?.items.filter(row => group === 'all' || row.report_group === group) || [];
  const totals = filteredStats.reduce((sum, row) => ({ calls: sum.calls + row.calls, reached: sum.reached + row.reached, missed: sum.missed + row.missed, referrals: sum.referrals + row.referrals }), { calls: 0, reached: 0, missed: 0, referrals: 0 });
  const summary = stats?.summary?.[group];
  const breakdown = stats?.breakdown?.[group];
  if (!started) return null;
  return <div className="care-workspace">
    <section className="hero care-hero"><p className="eyebrow">КЛИЕНТ ОСТАЁТСЯ С НАМИ</p><h2>Сопровождение без потерянных договорённостей.</h2><p>История общения, следующий контакт и рекомендации — в одной карточке.</p></section>
    <nav className="care-tabs" aria-label="Разделы сопровождения">{tabs.map(([key, name]) => <button key={key} className={tab === key ? 'active' : 'secondary'} aria-current={tab === key ? 'page' : undefined} onClick={() => { setTab(key); setOffset(0); }}>{name}</button>)}</nav>
    {configError && <p className="error" role="alert">{configError} <button className="secondary" onClick={() => refreshConfig(value => value + 1)}>Повторить загрузку настроек</button></p>}
    {clientView && <>
      <div className="care-toolbar"><label>Поиск по клиентам<input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Имя, телефон, ID, регион" maxLength={200}/></label><label>Продажник<select value={owner} onChange={event => { setOwner(event.target.value); setOffset(0); }}><option value="">Все продажники</option>{(listing?.owners || (owner ? [owner] : [])).map(name => <option key={name}>{name}</option>)}</select></label><label>Стадия<select value={stage} onChange={event => { setStage(event.target.value); setOffset(0); }}><option value="">Все стадии</option>{(listing?.stages || (stage ? [stage] : [])).map(name => <option key={name}>{name}</option>)}</select></label><button className="secondary" disabled={loading} onClick={() => refresh(value => value + 1)}>Обновить клиентов</button></div>
      <div className="actions"><button className="secondary" disabled={exporting || loading} onClick={() => void exportCsv()}>{exporting ? 'Готовим выгрузку…' : 'Скачать CSV'}</button><label className="checkbox"><input type="checkbox" checked={mine} onChange={event => { setMine(event.target.checked); setOffset(0); }}/>Только мои клиенты</label>{supervisor && <button className="secondary" disabled={syncPending} onClick={() => void sync()}>{syncPending ? 'Синхронизация выполняется…' : 'Синхронизировать с Битриксом'}</button>}</div>
      <p className="muted">{tab === 'planned' ? 'Для закреплённых клиентов: 30 дней после разговора и 2 дня после недозвона.' : tab === 'queue' ? 'Клиенты без продажника. Перед записью результата закрепите карточку за собой.' : 'Клиенты из воронки «Сопровождение». Можно просматривать клиентов других продажников.'}</p>
      {syncError && <p className="error" role="alert">{syncError}</p>}{listing?.sync && <p className="muted">Последняя синхронизация: {listing.sync.status === 'done' ? `загружено ${listing.sync.records}` : listing.sync.status === 'running' ? 'выполняется' : listing.sync.message || 'не завершена'}</p>}
      {listing && <><div className="section-heading compact"><h2>{tabs.find(([key]) => key === tab)?.[1]}</h2><span className="muted">Найдено: {listing.total}</span></div><div className="care-client-grid">{listing.items.map(row => <button className={`card care-client ${selected === row.id ? 'selected' : ''}`} key={row.id} onClick={() => open(row.id)}><div className="row"><strong>{row.name}</strong><span className={`badge ${row.task.kind === 'stopped' ? 'rejected' : 'draft'}`}>{row.task.label}</span></div><span className="care-client-phone">{row.phone || 'Телефон не указан'}</span><span>{row.stage}</span><small>{row.sales_owner || 'Общая очередь'}{row.region ? ` · ${row.region}` : ''}</small><small>Следующий контакт: {dayLabel(row.task.next_date)}{row.claimed ? ` · В работе: ${row.claimed_name}` : ''}</small></button>)}</div>{!listing.items.length && <div className="card empty"><h3>Клиентов не найдено</h3><p>{!listing.sync ? 'Сначала загрузите клиентов из Битрикса. История из прежней таблицы ещё не переносилась.' : 'Проверьте фильтры или обновите данные из CRM.'}</p></div>}<div className="actions"><button className="secondary" disabled={!offset || loading} onClick={() => setOffset(value => Math.max(0, value - 50))}>Предыдущая страница</button><span className="muted">Страница {Math.floor(offset / 50) + 1}</span><button className="secondary" disabled={listing.next === null || loading} onClick={() => setOffset(listing.next!)}>Следующая страница</button></div></>}
    </>}
    {selected && <div style={{ display: clientView ? 'block' : 'none' }}><ClientCard key={selected} client={client} id={selected} user={user} today={today} visible={visible && clientView} onDirty={setDirty} onUpdated={() => refresh(value => value + 1)} onClose={close}/></div>}
    {tab === 'referrals' && <section className="card"><h2>Агентские контакты</h2><p className="muted">Рекомендации клиентов, сохранённые после общения. Создание лидов в Битриксе пока не выполняется.</p><label>Поиск агентских контактов<input type="search" value={query} maxLength={200} onChange={event => setQuery(event.target.value)}/></label><div className="care-table-wrap"><table><thead><tr><th>Контакт</th><th>Кто рекомендовал</th><th>Менеджер</th><th>Дата</th><th>Статус</th></tr></thead><tbody>{referrals?.items.map(row => <tr key={row.id}><td><strong>{row.name || 'Без имени'}</strong><br/>{row.phone}</td><td><button className="quiet" onClick={() => { open(row.client_id); setTab('all'); }}>{row.client_name}</button></td><td>{row.employee_name}</td><td>{dayLabel(row.given_date)}</td><td>{row.status === 'new' ? 'Новый' : row.status}</td></tr>)}</tbody></table></div>{referrals && !referrals.items.length && <p className="muted">Контактов пока нет.</p>}<div className="actions"><button className="secondary" disabled={!offset || loading} onClick={() => setOffset(value => Math.max(0, value - 50))}>Назад</button><span className="muted">Всего: {referrals?.total || 0}</span><button className="secondary" disabled={referrals?.next == null || loading} onClick={() => setOffset(referrals!.next!)}>Далее</button></div></section>}
    {tab === 'stats' && <><div className="care-toolbar"><label>Начало периода<input type="date" value={start} onChange={event => setStart(event.target.value)}/></label><label>Конец периода<input type="date" value={end} onChange={event => setEnd(event.target.value)}/></label><label>Группа<select value={group} onChange={event => setGroup(event.target.value)}><option value="all">Все группы</option><option value="main">Основная</option><option value="separate">Отдельная</option></select></label></div>{start > end && <p className="error">Начало периода позже окончания.</p>}<div className="care-metrics">{[['Всего звонков', summary?.calls ?? totals.calls], ['Дозвонились', summary?.reached ?? totals.reached], ['Агентские контакты', summary?.referrals ?? totals.referrals], ['Просрочено на сегодня', summary?.overdue ?? 0]].map(([name, value]) => <section className="card" key={name}><span className="muted">{name}</span><strong>{value}</strong></section>)}</div><section className="card"><h2>{supervisor ? 'Результаты команды' : 'Мои результаты'}</h2><div className="care-table-wrap"><table><thead><tr><th>Менеджер</th><th>Группа</th><th>Дозвонился</th><th>Недозвон</th><th>Не звонил</th><th>Обсудили рекомендации</th><th>Контакты</th></tr></thead><tbody>{filteredStats.map(row => <tr key={`${row.employee_id}/${row.report_group}`}><td>{row.name}</td><td>{row.report_group === 'main' ? 'Основная' : 'Отдельная'}</td><td>{row.reached}</td><td>{row.missed}</td><td>{row.not_called}</td><td>{row.recommendations_discussed}</td><td>{row.referrals}</td></tr>)}</tbody></table></div>{!filteredStats.length && !loading && <p className="muted">За выбранный период записей нет.</p>}<p className="muted">{summary ? `${summary.unique_clients} уникальных клиентов · ` : ''}Записи «Не звонил» не входят в фактические звонки. Основная сводка не включает отдельную группу.</p></section>{breakdown && <div className="care-stats-panels">{[['stages', 'Стадии на дату звонка'], ['regions', 'Регионы клиентов'], ['recommendations', 'Обсуждение рекомендаций'], ['overdue', 'Просроченные по продажникам']].map(([key, title]) => <CareBars key={key} title={title} values={breakdown[key] || {}} labels={key === 'recommendations' ? recommendationNames : undefined}/>)}</div>}</>}
    {tab === 'distribution' && config && <Distribution client={client} config={config}/>}
    {tab === 'settings' && supervisor && <><section className="card"><h2>Сотрудники и доступ</h2><p>Используются общие учётные записи нашего приложения. Здесь настраиваются группы отчётности и участие в распределении.</p><button className="secondary" onClick={onPeople}>Добавить или изменить сотрудника</button></section><div className="care-staff-grid">{staff.map(row => <StaffRow key={row.id} client={client} row={row} onSaved={() => refreshConfig(value => value + 1)}/>)}</div></>}
    {loading && <p role="status">Загружаем данные сопровождения…</p>}{error && <p className="error" role="alert">{error} <button className="secondary" onClick={() => refresh(value => value + 1)}>Повторить загрузку</button></p>}
  </div>;
}
