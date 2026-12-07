// Runtime checks at the network boundary. Types alone do not validate JSON.
type ObjectValue = Record<string, unknown>;
const object = (v: unknown): v is ObjectValue => !!v && typeof v === 'object' && !Array.isArray(v);
const number = (v: unknown) => typeof v === 'number' && Number.isFinite(v);
const text = (v: unknown) => typeof v === 'string';
const day = (v: unknown) => text(v) && /^\d{4}-\d{2}-\d{2}$/.test(v as string);
const choice = (v: unknown, values: string[]) => text(v) && values.includes(v as string);
const list = (v: unknown, check: (item: unknown) => boolean) => Array.isArray(v) && v.every(check);
const optional = (v: unknown, check: (item: unknown) => boolean) => v === undefined || check(v);
const nullable = (v: unknown, check: (item: unknown) => boolean) => v === null || check(v);
const flag = (v: unknown) => v === 0 || v === 1 || typeof v === 'boolean';
const url = (v: unknown) => {
  if (!text(v)) return false;
  try { const parsed = new URL(v as string); return ['https:', 'http:'].includes(parsed.protocol) && !!parsed.hostname && !parsed.username && !parsed.password; }
  catch { return false; }
};
const employee = (v: unknown) => object(v) && number(v.id) && text(v.name) && v.name.length > 0 && choice(v.role, ['manager', 'supervisor']) && flag(v.active) && ['telegram_id','bitrix_id'].every(k => optional(v[k], x => nullable(x, number)));
const summary = (v: unknown) => object(v) && ['total', 'done', 'moved', 'planned_minutes', 'actual_seconds'].every(k => number(v[k]));
const source = (v: unknown) => object(v) && text(v.name) && number(v.count) && list(v.dates, day);
const task = (v: unknown) => object(v) && ['id','plan_id','employee_id','planned_minutes','actual_value','actual_seconds','revision','locked'].every(k => number(v[k])) && ['title','description','comment','result'].every(k => text(v[k])) && choice(v.kind,['quantitative','general','client','bitrix']) && choice(v.status,['todo','in_progress','done','moved']) && nullable(v.target, number) && nullable(v.timer_started, number) && optional(v.external_url, x => nullable(x, url)) && optional(v.moved_to, x => nullable(x, number)) && optional(v.elapsed_seconds, number) && optional(v.distribution_target_locked, flag) && optional(v.distribution_source, x => nullable(x, source));
const plan = (v: unknown) => object(v) && number(v.id) && number(v.employee_id) && text(v.employee_name) && day(v.day) && choice(v.status,['draft','approved','closed']) && summary(v.summary);
// Historical snapshots need only the fields actually rendered, not new task fields.
const snapshotTask = (v: unknown) => object(v) && number(v.id) && text(v.title) && number(v.planned_minutes) && optional(v.target, x => nullable(x, number));
const detail = (v: unknown) => plan(v) && object(v) && list(v.tasks,task) && number(v.server_time) && optional(v.initial_snapshot, x => nullable(x, s => object(s) && list(s.tasks,snapshotTask)));
const request = (v: unknown) => object(v) && number(v.id) && number(v.task_id) && ['employee_name','title','reason','decision_comment'].every(k => text(v[k])) && day(v.day) && choice(v.field,['target','planned_minutes']) && choice(v.status,['pending','approved','rejected','cancelled']) && number(v.proposed) && nullable(v.old_value, number) && optional(v.created_at, number) && optional(v.decided_at, x => nullable(x, number));
const audit = (v: unknown) => object(v) && number(v.id) && number(v.created_at) && text(v.actor_name) && text(v.action) && text(v.entity) && number(v.entity_id) && (v.before_json === null || object(v.before_json)) && (v.after_json === null || object(v.after_json));
const notice = (v: unknown) => object(v) && text(v.id) && text(v.employee_name) && text(v.reason) && choice(v.status,['imported','review','error']) && nullable(v.count, number) && list(v.dates,day) && optional(v.day, day) && optional(v.employee_id, x => nullable(x, number));
const time = (v: unknown) => text(v) && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(v as string);
const workday = (v: unknown) => object(v) && time(v.start) && time(v.end) && text(v.timezone) && typeof v.reminders_enabled === 'boolean';
const calls = (v: unknown) => object(v) && typeof v.configured === 'boolean' && ['total','outbound','answered','long_calls','duration_seconds'].every(k => number(v[k]));
const leads = (v: unknown) => object(v) && number(v.processed) && object(v.stages) && Object.values(v.stages).every(number);
const pipeline = (v: unknown) => object(v) && ['category_id','total','amount'].every(k => number(v[k])) && object(v.stages) && Object.values(v.stages).every(number);
const crmSummary = (v: unknown) => object(v) && typeof v.available === 'boolean' && day(v.day) && optional(v.message,text) && optional(v.calls,calls) && optional(v.leads,leads) && optional(v.pipelines,x => list(x,pipeline));
const crmPerformance = (v: unknown) => object(v) && typeof v.available === 'boolean' && object(v.period) && day(v.period.start) && day(v.period.end) && optional(v.message,text) && optional(v.calls,calls) && optional(v.leads,leads) && optional(v.employee, x => object(x) && number(x.id) && text(x.name));
const count = (v: unknown) => number(v) && Number.isInteger(v) && (v as number) >= 0;
const counts = (v: unknown) => object(v) && Object.values(v).every(count);
const amounts = (v: unknown) => object(v) && Object.values(v).every(x => text(x) && /^-?\d+(?:\.\d+)?$/.test(x as string));
const contracts = (v: unknown) => object(v) && count(v.count) && amounts(v.revenue) && count(v.missing_amount) && list(v.sources, x => object(x) && text(x.name) && count(x.count) && amounts(x.revenue) && count(x.missing_amount));
const statistics = (v: unknown) => {
  if (!object(v) || typeof v.available !== 'boolean' || !object(v.period) || !day(v.period.start) || !day(v.period.end)) return false;
  if (!v.available) return optional(v.message,text);
  return text(v.generated_at) && Number.isFinite(Date.parse(v.generated_at)) && v.timezone === 'Europe/Moscow'
    && nullable(v.calls, x => object(x) && typeof x.configured === 'boolean' && ['total','outbound','answered','missed','incoming','incoming_answered','incoming_missed','long_calls','duration_seconds','average_seconds','unique_numbers'].every(k => count(x[k])))
    && nullable(v.leads, x => object(x) && count(x.processed) && counts(x.stages) && typeof x.stage_labels_live === 'boolean')
    && nullable(v.contracts,contracts) && object(v.workload)
    && nullable(v.workload.leads,x => object(x) && count(x.total) && count(x.unprocessed) && counts(x.stages))
    && nullable(v.workload.deals,x => object(x) && count(x.total) && text(x.category_id) && counts(x.stages))
    && nullable(v.workload.tasks,x => object(x) && count(x.due_today) && count(x.overdue) && list(x.items, t => object(t) && text(t.id) && text(t.title) && text(t.deadline) && Number.isFinite(Date.parse(t.deadline)) && url(t.url)))
    && list(v.daily,x => object(x) && day(x.day) && ['outbound','answered','processed'].every(k => nullable(x[k],count)))
    && object(v.errors) && Object.values(v.errors).every(text)
    && optional(v.employee,x => object(x) && count(x.id) && text(x.name));
};
const dialerStage = (v: unknown) => object(v) && text(v.id) && text(v.name);
const dialerFilters = (v: unknown) => object(v) && list(v.lead,dialerStage) && object(v.deal) && list(v.deal['0'],dialerStage) && list(v.deal['2'],dialerStage);
const dialerItem = (v: unknown) => object(v) && ['id','position','attempts_count'].every(k => number(v[k])) && ['session_id','entity_type','entity_id','client_name','phone','bitrix_url','status'].every(k => text(v[k])) && optional(v.stage_id,x => nullable(x,text)) && optional(v.stage_name,x => nullable(x,text)) && optional(v.source_name,x => nullable(x,text)) && optional(v.last_result,x => nullable(x,text)) && optional(v.last_call_id,x => nullable(x,text));
const dialerSession = (v: unknown) => object(v) && ['id','bitrix_user_id','manager_name','entity_type','date_from','date_to','status'].every(k => text(v[k])) && number(v.telegram_id) && flag(v.auto_advance);
const dialerSummary = (v: unknown) => object(v) && ['total','completed','answered','failed','remaining'].every(k => number(v[k]));
const dialerPayload = (v: unknown) => object(v) && dialerSession(v.session) && dialerSummary(v.summary) && nullable(v.current,dialerItem) && list(v.items,dialerItem) && optional(v.comments, x => list(x, item => object(item) && number(item.item_id) && ['body','status','last_error'].every(k => text(item[k]))));

const workplaceLead = (v: unknown) => object(v) && ['id','title','name','stage_id','stage_name','source','created_at','updated_at'].every(k => text(v[k])) && url(v.url) && list(v.phones,text) && list(v.emails,text) && optional(v.first_name,text) && optional(v.amount,text) && optional(v.currency,text) && optional(v.stage_semantics, x => choice(x,['P','S','F'])) && optional(v.qualified, x => typeof x === 'boolean');
const workplaceStage = (v: unknown) => object(v) && ['id','name','semantics'].every(k => text(v[k]));
const workplaceSection = (v: unknown, check: (item: unknown) => boolean) => object(v) && list(v.items,check) && typeof v.more === 'boolean' && optional(v.error,text);
const workplaceTask = (v: unknown) => object(v) && ['id','title','status','deadline'].every(k => text(v[k])) && url(v.url);
const workplaceComment = (v: unknown) => object(v) && ['id','text','created_at','author_id'].every(k => text(v[k]));

const careTask = (v: unknown) => object(v) && ['kind','label'].every(k => text(v[k])) && nullable(v.next_date,day);
const careClient = (v: unknown) => object(v) && ['id','name','phone','region','stage','sales_owner','sales_owner_raw','sales_owner_id','crm_url','restriction_reason','claimed_name'].every(k => text(v[k])) && url(v.crm_url) && flag(v.do_not_contact) && nullable(v.claimed_by,number) && number(v.claimed_until) && careTask(v.task);
const careCall = (v: unknown) => object(v) && ['id','employee_name','stage_at_call','comment'].every(k => text(v[k])) && day(v.call_date) && choice(v.result,['reached','missed','not_called']) && flag(v.previous_contact) && nullable(v.previous_date,day) && choice(v.recommendations,['not_discussed','discussed','promised','given']);
const careReferral = (v: unknown) => object(v) && ['id','client_id','name','phone','employee_name','status'].every(k => text(v[k])) && day(v.given_date) && optional(v.client_name,text);
const careAssignment = (v: unknown) => object(v) && number(v.employee_id) && number(v.bitrix_id) && text(v.name) && number(v.count) && list(v.dates,day);
const careVariant = (v: unknown) => object(v) && list(v.assignments,careAssignment) && number(v.spread);
const careCalculation = (v: unknown) => object(v) && text(v.id) && list(v.dates,day) && list(v.stage_ids,text) && object(v.counts) && Object.entries(v.counts).every(([key,count]) => day(key) && number(count)) && list(v.variants,careVariant) && number(v.total) && typeof v.has_more === 'boolean';
function validateCare(route: string, method: string, value: unknown): boolean {
  if (!object(value)) return false;
  if (method === 'GET') {
    if (route === '/outreach/config') return day(value.today) && object(value.profile) && text(value.profile.sales_owner) && choice(value.profile.report_group,['main','separate']) && flag(value.profile.can_confirm) && flag(value.profile.distribution_enabled) && typeof value.can_confirm === 'boolean' && list(value.periods,number) && list(value.stages,workplaceStageName);
    if (route === '/outreach/export') return list(value.rows, row => list(row,text));
    if (route === '/outreach/clients') return list(value.items,careClient) && number(value.total) && nullable(value.next,number) && list(value.owners,text) && list(value.stages,text) && day(value.today) && nullable(value.sync,item => object(item) && text(item.id) && choice(item.status,['running','done','error','interrupted']) && number(item.records) && text(item.message));
    if (/^\/outreach\/clients\/[^/]+$/.test(route)) return careClient(value.client) && list(value.calls,careCall) && list(value.referrals,careReferral) && day(value.today);
    if (route === '/outreach/referrals') return list(value.items,careReferral) && number(value.total) && nullable(value.next,number);
    if (route === '/outreach/stats') return day(value.start) && day(value.end) && list(value.items,item => object(item) && number(item.employee_id) && text(item.name) && choice(item.report_group,['main','separate']) && ['calls','reached','missed','not_called','referrals','recommendations_discussed'].every(k => number(item[k]))) && optional(value.summary, item => object(item) && Object.values(item).every(row => object(row) && ['calls','records','unique_clients','reached','referrals','overdue'].every(key => number(row[key])))) && optional(value.breakdown, item => object(item) && Object.values(item).every(row => object(row) && Object.values(row).every(values => object(values) && Object.values(values).every(number))));
    if (route === '/outreach/participants') return list(value.items,item => object(item) && number(item.id) && number(item.bitrix_id) && text(item.name));
    if (route === '/outreach/staff') return list(value.items,item => object(item) && number(item.id) && nullable(item.bitrix_id,number) && text(item.name) && text(item.sales_owner) && choice(item.role,['manager','supervisor']) && flag(item.active) && choice(item.report_group,['main','separate']) && flag(item.can_confirm) && flag(item.distribution_enabled));
    if (route === '/outreach/distributions') return list(value.items,item => object(item) && text(item.id) && day(item.workday) && number(item.confirmed_at) && object(item.payload) && careVariant(item.payload.variant));
  }
  if (route.endsWith('/calculate') || route.endsWith('/replace-date')) return careCalculation(value);
  return value.ok === true && optional(value.id,text) && optional(value.duplicate,item => typeof item === 'boolean') && optional(value.claimed_until,number) && optional(value.started,item => typeof item === 'boolean');
}
const workplaceStageName = (v: unknown) => object(v) && text(v.id) && text(v.name);

export function validateResponse(path: string, method: string, value: unknown): void {
  const route = path.split('?')[0];
  if (route.startsWith('/outreach/')) { if (!validateCare(route, method, value)) throw new Error('Сервер вернул неожиданные данные сопровождения. Повторите загрузку.'); return; }
  let valid = true;
  if (method === 'GET') {
    if (route === '/me') valid = object(value) && employee(value.user) && day(value.today) && text(value.timezone) && optional(value.workday, x => nullable(x, workday)) && object(value.crm) && text(value.crm.message) && optional(value.crm.connected, x => typeof x === 'boolean');
    else if (route === '/leads/dialer/config') valid = object(value) && typeof value.available === 'boolean' && text(value.message);
    else if (route === '/leads' || route === '/deals') valid = object(value) && list(value.items,workplaceLead) && list(value.stages,workplaceStage) && nullable(value.next, x => number(x) && (x as number) >= 0) && number(value.total);
    else if (/^\/leads\/\d+\/qualification$/.test(route)) valid = object(value) && choice(value.state,['not_qualified','waiting','ready']) && text(value.message) && list(value.deals, item => object(item) && text(item.id) && text(item.title) && url(item.url)) && (value.state !== 'ready' || (value.deals as unknown[]).length > 0);
    else if (/^\/deals\/\d+$/.test(route)) valid = object(value) && workplaceLead(value.deal) && text(value.description) && workplaceSection(value.tasks,workplaceTask) && workplaceSection(value.comments,workplaceComment) && optional(value.stages, x => list(x,workplaceStage)) && optional(value.stage_editing_enabled, x => typeof x === 'boolean') && optional(value.qualification_enabled, x => typeof x === 'boolean');
    else if (/^\/leads\/\d+$/.test(route)) valid = object(value) && workplaceLead(value.lead) && text(value.description) && workplaceSection(value.tasks,workplaceTask) && workplaceSection(value.comments,workplaceComment) && optional(value.stages, x => list(x,workplaceStage)) && optional(value.stage_editing_enabled, x => typeof x === 'boolean') && optional(value.qualification_enabled, x => typeof x === 'boolean');
    else if (route === '/employees') valid = list(value,employee);
    else if (route === '/plans') valid = list(value,plan);
    else if (route === '/requests') valid = list(value,request);
    else if (route === '/distributions') valid = list(value,notice);
    else if (route === '/crm/summary') valid = crmSummary(value);
    else if (route === '/sales/statistics') valid = statistics(value);
    else if (route === '/crm/performance') valid = crmPerformance(value);
    else if (route === '/dialer/filters') valid = dialerFilters(value);
    else if (route === '/dialer/session') valid = value === null || dialerPayload(value);
    else if (/^\/plans\/\d+\/history$/.test(route)) valid = list(value,audit);
    else if (/^\/plans\/\d+(\/report)?$/.test(route)) valid = detail(value);
  } else if (/^\/(leads|deals)\/\d+\/stage$/.test(route)) valid = object(value) && workplaceLead(value.record) && typeof value.changed === 'boolean';
  else if (/^\/plans(\/\d+\/(approve|confirm|close))?$/.test(route)) valid = detail(value);
  else if (route === '/leads/dialer/sessions' || route === '/dialer/workplace/sessions' || /^\/dialer\/sessions(\/[0-9a-f-]+\/(start|result|cancel|auto))?$/.test(route)) valid = dialerPayload(value);
  else if (/^\/employees(\/\d+)?$/.test(route)) valid = employee(value);
  else if (/^\/tasks\/\d+\/requests$/.test(route) || /^\/requests\/\d+\/decision$/.test(route)) {
    valid = object(value) && number(value.id) && choice(value.status,['pending','approved','rejected','cancelled']);
  } else if (/^\/tasks\/\d+(\/(timer|move))?$/.test(route) || /^\/plans\/\d+\/tasks$/.test(route)) valid = task(value);
  if (!valid) throw new Error('Сервер вернул данные в неожиданном формате. Повторите загрузку.');
}
