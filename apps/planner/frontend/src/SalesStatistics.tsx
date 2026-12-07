import { useEffect, useRef, useState, type FormEvent } from 'react';
import type { Client, Employee } from './types';

export interface SalesStats {
  available: boolean; message?: string; period: { start: string; end: string }; employee?: { id: number; name: string };
  generated_at?: string; timezone?: string;
  calls?: null | { configured: boolean; total: number; outbound: number; answered: number; missed: number; incoming: number; incoming_answered: number; incoming_missed: number; long_calls: number; duration_seconds: number; average_seconds: number; unique_numbers: number };
  leads?: null | { processed: number; stages: Record<string, number>; stage_labels_live: boolean };
  contracts?: null | { count: number; revenue: Record<string, string>; missing_amount: number; sources: Array<{ name: string; count: number; revenue: Record<string, string>; missing_amount: number }> };
  workload?: { leads: null | { total: number; unprocessed: number; stages: Record<string, number> }; deals: null | { total: number; category_id: string; stages: Record<string, number> }; tasks: null | { due_today: number; overdue: number; items: Array<{ id: string; title: string; deadline: string; url: string }> } };
  daily?: Array<{ day: string; outbound: number | null; answered: number | null; processed: number | null }>;
  errors?: Record<string, string>;
}

type Preset = 'today' | 'yesterday' | 'week' | 'seven' | 'month';
export function statsPeriod(preset: Preset, today: string) {
  const at = new Date(today+'T12:00:00Z');
  const iso = (value: Date) => value.toISOString().slice(0,10);
  const before = (count: number) => { const value = new Date(at); value.setUTCDate(value.getUTCDate()-count); return iso(value); };
  if (preset === 'yesterday') return { start: before(1), end: before(1) };
  return { start: preset === 'seven' ? before(6) : preset === 'week' ? before((at.getUTCDay()+6)%7) : preset === 'month' ? today.slice(0,8)+'01' : today, end: today };
}
const dateLabel = (day: string) => new Date(day+'T12:00:00Z').toLocaleDateString('ru-RU',{timeZone:'Europe/Moscow',day:'numeric',month:'short',year:'numeric'});
const duration = (seconds: number) => `${Math.floor(seconds/3600)} ч ${Math.floor(seconds%3600/60)} мин ${seconds%60} с`;
const money = (value: string, currency: string) => { const [whole, cents] = value.split('.'); return `${whole.replace(/\B(?=(\d{3})+(?!\d))/g,' ')}${cents ? ','+cents : ''} ${currency === 'RUB' || currency === 'RUR' ? '₽' : currency}`; };
const sources: Record<string,string> = { calls:'Телефония', leads:'Обработанные лиды', contracts:'Договоры', live_leads:'Текущие лиды', live_deals:'Текущие сделки', tasks:'Задачи Битрикса' };

function Metric({ label, value, note }: { label: string; value: string | number | null | undefined; note?: string }) {
  return <article className="card sales-metric"><span>{label}</span><strong>{value ?? '—'}</strong>{note && <small>{note}</small>}</article>;
}
function Stages({ title, stages }: { title: string; stages: Record<string,number> | null | undefined }) {
  const rows = Object.entries(stages || {}).sort((a,b)=>b[1]-a[1]); const max = Math.max(1,...rows.map(row=>row[1]));
  return <section className="card sales-stages"><h3>{title}</h3>{stages == null ? <p className="muted">Источник недоступен.</p> : rows.length ? rows.map(([name,count])=><div className="sales-bar" key={name}><span>{name}</span><meter min={0} max={max} value={count} aria-label={`${name}: ${count}`}/><strong>{count}</strong></div>) : <p className="muted">Нет записей.</p>}</section>;
}
function Activity({ rows }: { rows: NonNullable<SalesStats['daily']> }) {
  const [metric,setMetric] = useState<'outbound' | 'answered' | 'processed'>('outbound');
  const name = {outbound:'Исходящие звонки',answered:'Успешные исходящие',processed:'Обработанные лиды'}[metric];
  const max=Math.max(1,...rows.map(row=>row[metric] || 0));
  const width=Math.max(500,rows.length*22); const step=(width-40)/Math.max(rows.length,1);
  return <section className="card sales-activity"><div className="section-heading compact"><div><h3>Активность по дням</h3><p className="muted">Даты по Москве. Наведи на столбец, чтобы увидеть значение.</p></div><label>Показатель графика<select value={metric} onChange={event=>setMetric(event.target.value as typeof metric)}><option value="outbound">Исходящие звонки</option><option value="answered">Успешные исходящие</option><option value="processed">Обработанные лиды</option></select></label></div>
    <div className="sales-chart-scroll"><svg viewBox={`0 0 ${width} 210`} style={{minWidth:width>1000?width:undefined}} role="img" aria-label={`${name} по дням`}><line x1={20} y1={175} x2={width-20} y2={175} stroke="var(--line)"/>{rows.map((row,index)=>{const value=row[metric];const x=20+index*step;const height=value===null?0:(value/max)*140;return <g key={row.day}><title>{dateLabel(row.day)}: {value===null?'нет данных':value}</title>{value!==null && <rect x={x+step*.15} y={175-Math.max(height,2)} width={Math.max(1,step*.7)} height={Math.max(height,2)} rx={2} fill="var(--accent)" opacity={value?1:.22}/>}<text x={x+step*.5} y={197} textAnchor="middle" fill="var(--muted)" fontSize={11}>{rows.length<=14 || index%Math.ceil(rows.length/10)===0 ? row.day.slice(8)+'.'+row.day.slice(5,7):''}</text></g>;})}</svg></div>
    <details><summary>Таблица по дням</summary><div className="sales-table-scroll"><table><thead><tr><th>Дата</th><th>Исходящие</th><th>Успешные исходящие</th><th>Обработано лидов</th></tr></thead><tbody>{rows.map(row=><tr key={row.day}><td>{dateLabel(row.day)}</td><td>{row.outbound ?? '—'}</td><td>{row.answered ?? '—'}</td><td>{row.processed ?? '—'}</td></tr>)}</tbody></table></div></details>
  </section>;
}

export default function SalesStatistics({ client,user,today }: { client: Client; user: Employee; today: string }) {
  const supervisor=user.role==='supervisor';
  const [employees,setEmployees]=useState<Employee[]>([]);const [employeeId,setEmployeeId]=useState('');
  const [staffError,setStaffError]=useState('');const [staffVersion,setStaffVersion]=useState(0);
  const initial=statsPeriod('today',today);const [start,setStart]=useState(initial.start);const [end,setEnd]=useState(initial.end);
  const [period,setPeriod]=useState(initial);const [preset,setPreset]=useState<Preset | null>('today');
  const activePreset=useRef<Preset | null>('today');
  const [data,setData]=useState<SalesStats>();const [loading,setLoading]=useState(false);const [error,setError]=useState('');const [formError,setFormError]=useState('');
  const [revision,setRevision]=useState(0);const request=useRef(0);
  useEffect(()=>{if(!supervisor)return;let alive=true;setStaffError('');client<Employee[]>('/employees').then(value=>{if(alive)setEmployees(value.filter(person=>person.active && person.bitrix_id));}).catch(reason=>{if(alive)setStaffError(reason.message);});return()=>{alive=false;};},[client,supervisor,staffVersion]);
  useEffect(()=>{if(activePreset.current){const value=statsPeriod(activePreset.current,today);setStart(value.start);setEnd(value.end);setPeriod(value);}},[today]);
  useEffect(()=>{
    const version=++request.current;let alive=true;setData(undefined);setError('');setLoading(false);
    if(supervisor && !employeeId)return;
    setLoading(true);const params=new URLSearchParams({start:period.start,end:period.end});
    if(supervisor)params.set('employee_id',employeeId);if(revision)params.set('refresh','true');
    client<SalesStats>(`/sales/statistics?${params}`).then(value=>{if(alive && version===request.current){if(value.period.start!==period.start || value.period.end!==period.end)throw new Error('Получена статистика другого периода. Повторите обновление.');setData(value);}}).catch(reason=>{if(alive && version===request.current)setError(reason.message);}).finally(()=>{if(alive && version===request.current)setLoading(false);});
    return()=>{alive=false;};
  },[client,supervisor,employeeId,period.start,period.end,revision]);
  function choose(value: Preset){const selected=statsPeriod(value,today);activePreset.current=value;setPreset(value);setStart(selected.start);setEnd(selected.end);setPeriod(selected);setFormError('');}
  function apply(event: FormEvent){event.preventDefault();const from=Date.parse(start+'T12:00:00Z'),to=Date.parse(end+'T12:00:00Z');if(!start || !end || !Number.isFinite(from) || !Number.isFinite(to) || from>to || (to-from)/86400000>366 || end>today){setFormError('Выберите период не больше 367 дней, без будущих дат.');return;}activePreset.current=null;setPreset(null);setPeriod({start,end});setFormError('');setRevision(value=>value+1);}
  const calls=data?.calls;const phone=calls?.configured ? calls : null;const leads=data?.leads;const contracts=data?.contracts;const workload=data?.workload;
  const rate=phone?.outbound ? `${(phone.answered/phone.outbound*100).toFixed(1).replace('.',',')}%` : phone?'0%':null;
  return <div className="sales-statistics">
    <section className="card sales-heading"><div><p className="eyebrow">РЕЗУЛЬТАТЫ ПРОДАЖНИКА</p><h2>{data?.employee?.name || (supervisor?'Выберите менеджера':user.name)}</h2><p className="muted">Звонки, обработка лидов, договоры и текущие приоритеты.</p></div><button className="secondary" disabled={loading || supervisor && !employeeId} onClick={()=>setRevision(value=>value+1)}>Обновить данные</button></section>
    {supervisor && <section className="card"><label>Менеджер статистики<select value={employeeId} onChange={event=>setEmployeeId(event.target.value)}><option value="">Выберите сотрудника</option>{employees.map(person=><option key={person.id} value={person.id}>{person.name}</option>)}</select></label>{staffError && <p className="error" role="alert">{staffError} <button className="secondary" onClick={()=>setStaffVersion(value=>value+1)}>Загрузить сотрудников</button></p>}{!staffError && !employees.length && <p className="muted">Нужен активный сотрудник с ID Битрикса в разделе «Сотрудники».</p>}</section>}
    <section className="card sales-period"><h3>Период результатов · Москва</h3><div className="sales-presets">{([['today','Сегодня'],['yesterday','Вчера'],['seven','7 дней'],['week','Эта неделя'],['month','Этот месяц']] as [Preset,string][]).map(([key,title])=><button className={preset===key?'active':'secondary'} key={key} onClick={()=>choose(key)}>{title}</button>)}</div><form className="sales-period-fields" onSubmit={apply}><label>Статистика с<input type="date" value={start} max={today} required onChange={event=>{setStart(event.target.value);activePreset.current=null;setPreset(null);}}/></label><label>Статистика по<input type="date" value={end} max={today} required onChange={event=>{setEnd(event.target.value);activePreset.current=null;setPreset(null);}}/></label><button>Показать</button></form>{formError && <p className="error" role="alert">{formError}</p>}</section>
    {loading && <section className="card empty" role="status"><div className="spinner"/><p>Собираем личную статистику…</p></section>}
    {error && <p className="error" role="alert">{error} <button className="secondary" onClick={()=>setRevision(value=>value+1)}>Повторить загрузку статистики</button></p>}
    {data && (!data.available ? <p className="notice">{data.message || 'Источники статистики временно недоступны.'}</p> : <>
      <div className="section-heading"><h2>Результаты за период</h2><span className="muted">{dateLabel(data.period.start)} — {dateLabel(data.period.end)}</span></div>
      {Object.entries(data.errors || {}).map(([key,message])=><p className="notice" role="status" key={key}>{sources[key] || key}: {message}</p>)}
      {calls && !calls.configured && <p className="notice">Телефония не привязана к этому менеджеру. Показатели звонков появятся после настройки рабочего номера.</p>}
      <div className="sales-metrics"><Metric label="Обработано лидов" value={leads?.processed} note="Первый выход из необработанного состояния"/><Metric label="Исходящие звонки" value={phone?.outbound} note="Попытки, зафиксированные телефонией"/><Metric label="Успешные исходящие" value={phone?.answered}/><Metric label="Доля дозвона" value={rate}/><Metric label="Недозвоны исходящие" value={phone?.missed}/><Metric label="Время исходящих разговоров" value={phone?duration(phone.duration_seconds):null}/><Metric label="Средний разговор" value={phone?duration(phone.average_seconds):null}/><Metric label="Разговоры от 3 минут" value={phone?.long_calls}/><Metric label="Входящие звонки" value={phone?.incoming}/><Metric label="Пропущено входящих" value={phone?.incoming_missed}/><Metric label="Уникальных исходящих номеров" value={phone?.unique_numbers}/><Metric label="Договоров за период" value={contracts?.count}/></div>
      <section className="card"><h3>Суммы договоров</h3>{contracts ? <>{Object.entries(contracts.revenue).length ? <div className="sales-money">{Object.entries(contracts.revenue).map(([currency,value])=><strong key={currency}>{money(value,currency)}</strong>)}</div> : <p className="muted">Сумм за выбранный период нет.</p>}{contracts.missing_amount>0 && <p className="notice">У {contracts.missing_amount} договоров не заполнена корректная сумма или валюта. Они учтены в количестве.</p>}<p className="muted">Суммы договоров из CRM. Фактические оплаты учитываются отдельно.</p></> : <p className="muted">Источник договоров недоступен.</p>}</section>
      {!!data.daily?.length && <Activity rows={data.daily}/>}
      <Stages title="Где сейчас обработанные лиды" stages={leads?.stages}/>
      {contracts && <section className="card"><h3>Договоры по источникам</h3><div className="sales-table-scroll"><table><thead><tr><th>Источник</th><th>Договоров</th><th>Суммы из CRM</th></tr></thead><tbody>{contracts.sources.map((row,index)=><tr key={index}><td>{row.name}</td><td>{row.count}</td><td>{Object.entries(row.revenue).map(([currency,value])=><div key={currency}>{money(value,currency)}</div>)}{row.missing_amount>0 && <small>Без суммы: {row.missing_amount}</small>}</td></tr>)}</tbody></table></div>{!contracts.sources.length && <p className="muted">Договоров за период нет.</p>}</section>}
      <div className="section-heading"><h2>Что в работе сейчас</h2><span className="muted">Текущий снимок, независимо от выбранного периода</span></div>
      <div className="sales-metrics"><Metric label="Активных лидов" value={workload?.leads?.total}/><Metric label="Не обработаны сейчас" value={workload?.leads?.unprocessed}/><Metric label="Активных сделок продажи" value={workload?.deals?.total}/><Metric label="Задач со сроком сегодня" value={workload?.tasks?.due_today}/><Metric label="Просрочено задач сейчас" value={workload?.tasks?.overdue}/></div>
      <div className="sales-stage-grid"><Stages title="Мои активные лиды по стадиям" stages={workload?.leads?.stages}/><Stages title="Мои сделки продажи по стадиям" stages={workload?.deals?.stages}/></div>
      <section className="card"><h3>Ближайшие действия: просроченные задачи</h3>{workload?.tasks ? workload.tasks.items.length ? <ul className="sales-urgent">{workload.tasks.items.map(task=><li key={task.id}><a href={task.url} target="_blank" rel="noreferrer">{task.title} →</a><small>{new Date(task.deadline).toLocaleString('ru-RU',{timeZone:'Europe/Moscow'})}</small></li>)}</ul> : <p className="muted">Просроченных задач нет.</p> : <p className="muted">Источник задач недоступен.</p>}{(workload?.tasks?.overdue || 0)>10 && <p className="muted">Показаны 10 самых ранних просроченных задач.</p>}</section>
      <details className="card sales-method"><summary>Как считаются показатели</summary><p>Лид учитывается один раз — по времени первого выхода из необработанного состояния и менеджеру, который его обработал. Разбивка по стадиям показывает, где эти лиды находятся сейчас.</p><p>Звонки считаются по сохранённым событиям телефонии и рабочим номерам менеджера. Ручные отметки обзвона не заменяют фактические вызовы. Доля дозвона — успешные исходящие вызовы, делённые на все исходящие попытки. Время разговоров и среднее время относятся к успешным исходящим.</p><p>Договоры берутся из существующего отчёта: по дате договора, с резервной датой создания, и связанной продаже с текущим ответственным. Это отдельный показатель; он не делится на количество обработанных лидов для расчёта конверсии.</p><p>Текущая нагрузка и задачи отражают состояние сейчас. Пустые источники показываются знаком «—», а не нулём. Статистика отражает сохранённые в системе события.</p>{leads && !leads.stage_labels_live && <p>Битрикс не подтвердил названия стадий: использованы последние значения из журнала.</p>}</details>
      {data.generated_at && <p className="fine">Обновлено: {new Date(data.generated_at).toLocaleString('ru-RU',{timeZone:'Europe/Moscow'})} · Даты и время по Москве</p>}
    </>)}
  </div>;
}
