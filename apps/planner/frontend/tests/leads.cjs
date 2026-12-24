const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { test } = require('node:test');
const { chromium } = require('playwright');

const lead = id => ({ id, title: `Заявка ${id}`, name: `Клиент ${id}`, stage_id: 'NEW', stage_name: 'Не обработан',
  phones: ['+79990000000'], emails: [], source: 'Реклама', created_at: '2026-12-01T10:00:00+03:00', updated_at: '', url: `https://crm.example/crm/lead/details/${id}/` });
const stages = [{ id: 'NEW', name: 'Не обработан', semantics: 'P' }, { id: 'MISSED', name: 'Недозвон', semantics: 'P' }, { id: 'WON', name: 'Качественный лид', semantics: 'S' }];

async function fixture(run) {
  const root = path.resolve(__dirname, '../../static');
  const server = http.createServer((req, res) => {
    try {
      let file = path.join(root, req.url.replace(/^\/manager\//, ''));
      if (fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
      res.setHeader('Content-Type', file.endsWith('.js') ? 'application/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html');
      res.end(fs.readFileSync(file));
    } catch { res.statusCode = 404; res.end(); }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH } : {}) });
    const page = await browser.newPage();
    const base = `http://127.0.0.1:${server.address().port}`;
    await run(page, base);
  } finally { if (browser) await browser.close(); await new Promise(resolve => server.close(resolve)); }
}

async function routes(page, base, extra, telephony) {
  const user = { id: 1, name: 'Менеджер', role: 'manager', active: 1, telegram_id: 100, bitrix_id: 110 };
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (!url.pathname.includes('/api/')) return route.continue();
    if (telephony && url.pathname.includes('/dialer/')) return telephony(route, url);
    if (url.pathname.endsWith('/dialer/session')) return route.fulfill({ json: null });
    if (url.pathname.endsWith('/leads/dialer/config')) return route.fulfill({ json: { available: true, message: 'Тестовая телефония' } });
    if (url.pathname.includes('/api/leads') || url.pathname.includes('/api/deals')) return extra(route, url);
    let data = [];
    if (url.pathname.endsWith('/session')) data = { authenticated: true };
    else if (url.pathname.endsWith('/me')) data = { user, today: '2026-12-01', timezone: 'Europe/Moscow', crm: { connected: false, message: 'Тест' } };
    else if (url.pathname.endsWith('/employees')) data = [user];
    else if (url.pathname.endsWith('/summary')) data = { available: false, day: '2026-12-01', message: 'Тест' };
    return route.fulfill({ json: data });
  });
  await page.goto(`${base}/manager/`);
  await page.getByRole('navigation').getByRole('button', { name: 'Мои лиды', exact: true }).click();
}

test('lead workplace: real filters, pagination, contacts, tasks, comments and mobile layout', async () => fixture(async (page, base) => {
  let selectedStage = '';
  await routes(page, base, (route, url) => {
    if (/\/leads\/\d+$/.test(url.pathname)) return route.fulfill({ json: {
      lead: lead('10'), description: 'Просит позвонить вечером',
      tasks: { items: [{ id: '8', title: 'Позвонить клиенту', status: '2', deadline: '2026-12-01T16:00:00+03:00', url: 'https://crm.example/task/8/' }], more: false },
      comments: { items: [{ id: '1', text: '01.12 AndreyK — недозвон <script>window.injected=true</script>', created_at: '2026-12-01T12:00:00+03:00', author_id: '110' }], more: true },
    }});
    selectedStage = url.searchParams.get('stage') || '';
    const start = Number(url.searchParams.get('start'));
    return route.fulfill({ json: { items: selectedStage ? [] : [lead(start ? '20' : '10')], stages, next: start || selectedStage ? null : 50, total: selectedStage ? 0 : 51 } });
  });
  await page.getByRole('button', { name: /Клиент 10/ }).click();
  const card = page.getByRole('region', { name: 'Карточка лида' });
  await card.getByRole('heading', { name: 'Клиент 10' }).waitFor();
  await card.getByRole('link', { name: 'Позвонить клиенту' }).waitFor();
  assert.match(await card.innerText(), /01.12 AndreyK — недозвон/);
  assert.equal(await page.evaluate(() => window.injected), undefined);
  await page.getByText('Показаны последние 50 комментариев.', { exact: false }).waitFor();
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    await page.getByRole('button', { name: /Клиент 10/ }).hover();
    const colors = await page.getByRole('button', { name: /Клиент 10/ }).evaluate(el => ({ color: getComputedStyle(el).color, background: getComputedStyle(el).backgroundColor }));
    assert.notEqual(colors.color, colors.background);
  }
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.getByRole('button', { name: 'Далее', exact: true }).click();
  await page.getByRole('button', { name: /Клиент 20/ }).waitFor();
  assert.equal(await page.getByRole('button', { name: 'Далее', exact: true }).isDisabled(), true);
  await page.getByRole('button', { name: 'Назад', exact: true }).click();
  await page.getByRole('button', { name: /Клиент 10/ }).waitFor();
  await page.getByLabel('Стадия лида').selectOption('MISSED');
  await page.getByRole('heading', { name: 'Лидов не найдено' }).waitFor();
  assert.equal(selectedStage, 'MISSED');
  assert.equal(await page.getByLabel('Стадия лида').locator('option[value=WON]').count(), 0);
}));

test('lead workplace: retry errors and ignore stale detail after choosing another client', async () => fixture(async (page, base) => {
  let fail = true;
  let release, notifyStarted, notifyFinished;
  const started = new Promise(resolve => { notifyStarted = resolve; });
  const finished = new Promise(resolve => { notifyFinished = resolve; });
  await routes(page, base, async (route, url) => {
    const match = url.pathname.match(/\/leads\/(\d+)$/);
    if (match) {
      const id = match[1];
      if (id === '10') await new Promise(resolve => { release = resolve; notifyStarted(); });
      await route.fulfill({ json: { lead: lead(id), description: '', tasks: { items: [], more: false, error: 'Нет доступа к задачам' }, comments: { items: [], more: false } } });
      if (id === '10') notifyFinished();
      return;
    }
    if (fail) return route.fulfill({ status: 503, json: { detail: 'Битрикс24 временно недоступен' } });
    return route.fulfill({ json: { items: [lead('10'), lead('11')], stages, next: null, total: 2 } });
  });
  await page.getByRole('alert').filter({ hasText: 'Битрикс24 временно недоступен' }).waitFor();
  fail = false;
  await page.getByRole('button', { name: 'Повторить загрузку лидов' }).click();
  await page.getByRole('button', { name: /Клиент 10/ }).click();
  await started;
  await page.getByRole('button', { name: /Клиент 11/ }).click();
  const card = page.getByRole('region', { name: 'Карточка лида' });
  await card.getByRole('heading', { name: 'Клиент 11' }).waitFor();
  await card.getByRole('alert').filter({ hasText: 'Нет доступа к задачам' }).waitFor();
  release();
  await finished;
  assert.equal(await card.getByRole('heading', { name: 'Клиент 11' }).count(), 1);
  assert.equal(await card.getByRole('heading', { name: 'Клиент 10' }).count(), 0);
  await page.getByRole('button', { name: 'Обновить лиды' }).click();
  await page.getByRole('heading', { name: 'Выберите лида' }).waitFor();
  assert.equal(await page.getByRole('region', { name: 'Карточка лида' }).count(), 0);
}));

test('lead search: searches beyond current page, resets pagination, keeps stage and clears', async () => fixture(async (page, base) => {
  const requests = [];
  await routes(page, base, (route, url) => {
    const q = url.searchParams.get('q') || '';
    const start = Number(url.searchParams.get('start'));
    requests.push({ q, start, stage: url.searchParams.get('stage') });
    const items = q ? (q.toLowerCase() === 'заявка 99' ? [lead('99')] : []) : [lead(start ? '20' : '10')];
    return route.fulfill({ json: { items, stages, next: q || start ? null : 50, total: q ? items.length : 51 } });
  });
  await page.getByRole('button', { name: /Клиент 10/ }).waitFor();
  await page.getByRole('button', { name: 'Далее', exact: true }).click();
  await page.getByRole('button', { name: /Клиент 20/ }).waitFor();
  const input = page.getByRole('searchbox', { name: 'Поиск по названию' });
  await input.fill('  Заявка 99  ');
  await page.getByRole('button', { name: /Клиент 99/ }).waitFor();
  assert.deepEqual(requests.at(-1), { q: 'Заявка 99', start: 0, stage: null });
  assert.equal(await page.getByRole('button', { name: 'Назад', exact: true }).isDisabled(), true);
  await page.getByLabel('Стадия лида').selectOption('NEW');
  await page.getByRole('button', { name: /Клиент 99/ }).waitFor();
  assert.equal(requests.at(-1).stage, 'NEW');
  assert.equal(requests.at(-1).q, 'Заявка 99');
  await input.fill('Неизвестный');
  await page.getByRole('heading', { name: 'Лидов не найдено' }).waitFor();
  await input.fill('');
  await page.getByRole('button', { name: /Клиент 10/ }).waitFor();
  assert.deepEqual(requests.at(-1), { q: '', start: 0, stage: 'NEW' });
}));


test('lead calls: selected queue, manual confirmation, comment, pause and next client in one screen', async () => fixture(async (page, base) => {
  let queue = null, calls = 0, builds = 0;
  const sessionId = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
  function value() {
    if (!queue) return null;
    queue.current = queue.items.find(i => ['pending','calling','awaiting_confirmation'].includes(i.status)) || null;
    const completed = queue.items.filter(i => ['answered','skipped'].includes(i.status)).length;
    queue.summary = { total: queue.items.length, completed, answered: queue.items.filter(i=>i.status==='answered').length, failed: 0, remaining: queue.items.length-completed };
    if (!queue.current) queue.session.status = 'completed';
    return queue;
  }
  await routes(page, base, (route, url) => {
    const match = url.pathname.match(/\/leads\/(\d+)$/);
    if (match) return route.fulfill({ json: { lead: lead(match[1]), description: '', tasks: {items:[],more:false}, comments:{items:[],more:false} } });
    return route.fulfill({ json: { items: [lead('10'),lead('11')], stages, next:null, total:2 } });
  }, (route, url) => {
    const body = route.request().postDataJSON();
    if (url.pathname.endsWith('/config')) return route.fulfill({ json:{available:true,message:'Тестовая телефония'} });
    if (url.pathname.endsWith('/session')) return route.fulfill({ json:value() });
    if (url.pathname.endsWith('/dialer/workplace/sessions')) {
      builds++;
      queue = {session:{id:sessionId,telegram_id:100,bitrix_user_id:'110',manager_name:'Менеджер',entity_type:'lead',date_from:'2026-12-01',date_to:'2026-12-01',status:'active',auto_advance:body.auto_advance?1:0},comments:[],items:body.entity_ids.map((id,i)=>({id:i+1,session_id:sessionId,position:i+1,entity_type:'lead',entity_id:String(id),client_name:`Клиент ${id}`,phone:'79990000000',bitrix_url:'https://crm.example/lead/'+id,status:'pending',attempts_count:0,last_call_id:null}))};
    } else if (url.pathname.endsWith('/start')) { calls++; value().current.status='awaiting_confirmation'; value().current.last_call_id='test-call'; queue.session.status='paused'; }
    else if (url.pathname.endsWith('/auto')) queue.session.auto_advance=body.enabled?1:0;
    else if (url.pathname.endsWith('/result')) {
      const item=queue.items.find(i=>i.id===body.item_id); item.status=body.result;
      if (body.comment) queue.comments.push({item_id:item.id,body:`01.12 (Менеджер) — ${body.comment}`,status:'pending',last_error:''});
    } else if (url.pathname.endsWith('/cancel')) queue.session.status='cancelled';
    return route.fulfill({ json:value() });
  });
  await page.getByLabel('Выбрать страницу', {exact:true}).check();
  assert.equal(await page.getByRole('region',{name:'Панель обзвона'}).isVisible().catch(()=>false),false);
  await page.getByRole('button',{name:'Передать в обзвон',exact:true}).click();
  await page.getByRole('button',{name:'Создать очередь из выбранных',exact:true}).click();
  const panel=page.getByRole('region',{name:'Панель обзвона'});
  await panel.getByRole('heading',{name:'Текущая очередь'}).waitFor();
  assert.equal(builds,1); assert.equal(calls,0,'building must never make a call');
  await panel.getByRole('button',{name:'Позвонить следующему'}).click();
  await panel.getByLabel('Комментарий по звонку').fill('Договорились созвониться завтра');
  await page.getByRole('navigation').getByRole('button',{name:'Мои лиды',exact:true}).click();
  const searched = page.waitForResponse(r => r.url().includes('/api/leads?') && new URL(r.url()).searchParams.get('q') === 'Заявка');
  await page.getByRole('searchbox', { name: 'Поиск по названию' }).fill('Заявка');
  await searched;
  await page.getByRole('navigation').getByRole('button',{name:'Обзвон',exact:true}).click();
  assert.equal(await panel.getByLabel('Комментарий по звонку').inputValue(),'Договорились созвониться завтра');
  await panel.getByLabel('Автоматически звонить следующему после недозвона').check();
  assert.equal(await panel.getByLabel('Комментарий по звонку').inputValue(),'Договорились созвониться завтра');
  await panel.getByRole('button',{name:'Клиент ответил',exact:true}).click();
  await panel.getByRole('button',{name:'Позвонить следующему'}).waitFor();
  assert.equal(calls,1,'confirmed conversation must pause before the next client');
  await panel.getByText('Комментарий сохранён.',{exact:false}).waitFor();
  await panel.getByText('Комментарии по звонкам · 1').click();
  await panel.getByText('01.12 (Менеджер) — Договорились созвониться завтра').waitFor();
  await panel.getByRole('button',{name:'Клиент 11',exact:true}).click();
  await page.getByRole('region',{name:'Карточка лида'}).getByRole('heading',{name:'Клиент 11'}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Позвонить клиенту',exact:true}).count(),0,'catalog cards do not launch competing calls');
  await panel.getByRole('button',{name:'Пропустить',exact:true}).click();
  await panel.getByRole('heading',{name:'Очередь завершена'}).waitFor();
  assert.equal(calls,1);
}));

test('lead calls: unavailable telephony disables call buttons without hiding CRM cards', async () => fixture(async (page, base) => {
  await routes(page, base, (route,url)=>route.fulfill({json:/\/leads\/\d+$/.test(url.pathname)
    ? {lead:lead('10'),description:'',tasks:{items:[],more:false},comments:{items:[],more:false}}
    : {items:[lead('10')],stages,next:null,total:1}}), (route,url)=>route.fulfill({json:url.pathname.endsWith('/config')?{available:false,message:'Для менеджера не настроена телефония'}:null}));
  await page.getByRole('button',{name:/Клиент 10/}).click();
  await page.getByRole('region',{name:'Карточка лида'}).getByRole('heading',{name:'Клиент 10'}).waitFor();
  await page.getByRole('button',{name:'В очередь обзвона',exact:true}).click();
  assert.equal(await page.getByRole('button',{name:'Создать очередь из выбранных',exact:true}).isDisabled(),true);
  await page.getByText('Звонки недоступны:',{exact:false}).waitFor();
}));


test('deals: own sales card and selected deals are handed to the separate call page without calling', async () => fixture(async (page, base) => {
  const item = { ...lead('77'), title: 'Договор 77', name: 'Иван', amount: '100000', currency: 'RUB', url:'https://crm.example/crm/deal/details/77/' };
  let body, calls=0, queue=null;
  await routes(page, base, (route,url)=>route.fulfill({json:/\/deals\/\d+$/.test(url.pathname)
    ? {deal:item,description:'Договор на подготовке',tasks:{items:[],more:false},comments:{items:[],more:false}}
    : {items:url.pathname.includes('/deals')?[item]:[],stages,next:null,total:url.pathname.includes('/deals')?1:0}}), (route,url)=>{
      if(url.pathname.endsWith('/config'))return route.fulfill({json:{available:true,message:'Тестовая телефония'}});
      if(url.pathname.endsWith('/session'))return route.fulfill({json:queue});
      if(url.pathname.endsWith('/dialer/workplace/sessions')) {
        body=route.request().postDataJSON();
        const session={id:'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',telegram_id:100,bitrix_user_id:'110',manager_name:'Менеджер',entity_type:'deal',date_from:'2026-12-02',date_to:'2026-12-02',status:'active',auto_advance:0};
        const current={id:1,session_id:session.id,position:1,entity_type:'deal',entity_id:'77',client_name:'Иван',phone:'79990000000',bitrix_url:item.url,status:'pending',attempts_count:0};
        queue={session,current,items:[current],summary:{total:1,completed:0,answered:0,failed:0,remaining:1}};
      } else if(url.pathname.endsWith('/start')) calls++;
      return route.fulfill({json:queue});
    });
  await page.getByRole('navigation').getByRole('button',{name:'Мои сделки',exact:true}).click();
  await page.getByRole('button',{name:/Договор 77/}).click();
  const card=page.getByRole('region',{name:'Карточка сделки'});
  await card.getByRole('heading',{name:'Договор 77'}).waitFor();
  await card.getByText('100000 RUB').waitFor();
  assert.equal(await page.getByRole('region',{name:'Панель обзвона'}).isVisible().catch(()=>false),false);
  await card.getByRole('button',{name:'В очередь обзвона',exact:true}).click();
  await page.getByRole('button',{name:'Создать очередь из выбранных',exact:true}).click();
  const panel=page.getByRole('region',{name:'Панель обзвона'});
  await panel.getByRole('heading',{name:'Текущая очередь'}).waitFor();
  await panel.getByText('ОБЗВОН СДЕЛОК',{exact:true}).waitFor();
  assert.deepEqual(body,{entity_type:'deal',entity_ids:[77],auto_advance:false});
  assert.equal(calls,0,'handing off and building a queue must not call');
  await page.getByRole('navigation').getByRole('button',{name:'Мои сделки',exact:true}).click();
  assert.equal(await panel.isVisible(),false);
  await page.getByRole('navigation').getByRole('button',{name:'Обзвон',exact:true}).click();
  await panel.getByRole('heading',{name:'Текущая очередь'}).waitFor();
}));


for (const kind of ['lead','deal']) test(`${kind}: stage editor keeps confirmed state on errors and refreshes the filtered list after save`, async () => fixture(async (page, base) => {
  const endpoint=kind==='lead'?'leads':'deals';
  const initial={...lead('42'),title:'Тестовая карточка',stage_semantics:'P',updated_at:'2026-12-02T10:00:00+03:00'};
  let record={...initial}, fail=true, writes=0;
  await routes(page, base, (route,url)=>{
    const stageMatch=url.pathname.match(new RegExp(`/api/${endpoint}/42/stage$`));
    if(stageMatch){writes++;const body=route.request().postDataJSON();
      assert.equal(body.expected_stage_id,'NEW');
      assert.equal(body.expected_updated_at,initial.updated_at);
      if(fail)return route.fulfill({status:422,json:{detail:'Заполните обязательное поле: сумма долга'}});
      record={...record,stage_id:body.stage_id,stage_name:'Недозвон',updated_at:'2026-12-02T11:00:00+03:00'};
      return route.fulfill({json:{record,changed:true}});
    }
    if(url.pathname.endsWith(`/${endpoint}/42`))return route.fulfill({json:{[kind]:record,description:'',tasks:{items:[],more:false},comments:{items:[],more:false},stages,stage_editing_enabled:true}});
    const selected=url.searchParams.get('stage');
    const items=url.pathname.includes('/'+endpoint)&&(!selected||selected===record.stage_id)?[record]:[];
    return route.fulfill({json:{items,stages,next:null,total:items.length}});
  });
  if(kind==='deal')await page.getByRole('navigation').getByRole('button',{name:'Мои сделки',exact:true}).click();
  await page.getByLabel(kind==='lead'?'Стадия лида':'Стадия сделки').selectOption('NEW');
  await page.getByRole('button',{name:kind==='lead'?/Клиент 42/:/Тестовая карточка/}).click();
  const card=page.getByRole('region',{name:kind==='lead'?'Карточка лида':'Карточка сделки'});
  const editor=card.getByRole('region',{name:'Изменение стадии'});
  await editor.getByLabel('Новая стадия').selectOption('MISSED');
  await editor.getByRole('button',{name:'Сохранить стадию',exact:true}).click();
  await editor.getByRole('alert').filter({hasText:'сумма долга'}).waitFor();
  assert.equal(await card.locator('.badge.lead-stage').innerText(),'Не обработан');
  assert.equal(await editor.getByRole('button',{name:'Сохранить стадию',exact:true}).isDisabled(),true);
  assert.equal(writes,1);
  await editor.getByRole('button',{name:'Обновить карточку',exact:true}).click();
  await card.getByLabel('Новая стадия').waitFor();
  fail=false;
  await card.getByLabel('Новая стадия').selectOption('MISSED');
  await card.getByRole('button',{name:'Сохранить стадию',exact:true}).evaluate(button=>{button.click();button.click();});
  await card.getByRole('status').filter({hasText:'Стадия сохранена'}).waitFor();
  assert.equal(await card.locator('.badge.lead-stage').innerText(),'Недозвон');
  assert.equal(writes,2,'double click must not send a second transition');
  await page.getByRole('heading',{name:kind==='lead'?'Лидов не найдено':'Сделок не найдено'}).waitFor();
}));


test('qualification: wait for Bitrix robots, then open the linked deal without a second stage write', async () => fixture(async (page, base) => {
  await page.clock.install();
  const choices=[{id:'NEW',name:'Не обработан',semantics:'P'},{id:'QUALIFIED',name:'Качественный лид',semantics:'P',qualifies_lead:true},{id:'CONVERTED',name:'Сконвертирован',semantics:'S'}];
  let record={...lead('42'),updated_at:'2026-12-02T10:00:00+03:00',qualified:false},writes=0,checks=0,ready=false;
  const sale={...lead('99'),title:'Сделка по квалифицированному лиду',url:'https://crm.example/crm/deal/details/99/',qualified:false};
  await routes(page,base,(route,url)=>{
    if(url.pathname.endsWith('/leads/42/stage')){assert.deepEqual(route.request().postDataJSON().qualification,{name:'Анна',phone:'+79991234567'});writes++;record={...record,stage_id:'CONVERTED',stage_name:'Сконвертирован',stage_semantics:'S',qualified:true};return route.fulfill({json:{record,changed:true}});}
    if(url.pathname.endsWith('/leads/42/qualification')){checks++;return route.fulfill({json:ready?{state:'ready',message:'Связанная сделка найдена в Битриксе.',deals:[{id:sale.id,title:sale.title,url:sale.url}]}:{state:'waiting',message:'Сделка пока не найдена. Ожидаем результат роботов Битрикса.',deals:[]}});}
    if(url.pathname.endsWith('/leads/42'))return route.fulfill({json:{lead:record,description:'',tasks:{items:[],more:false},comments:{items:[],more:false},stages:choices,stage_editing_enabled:true}});
    if(url.pathname.endsWith('/deals/99'))return route.fulfill({json:{deal:sale,description:'',tasks:{items:[],more:false},comments:{items:[],more:false}}});
    const items=url.pathname.includes('/deals')?[sale]:record.qualified?[]:[record];
    return route.fulfill({json:{items,stages:choices,next:null,total:items.length}});
  });
  await page.getByRole('button',{name:/Клиент 42/}).click();
  const card=page.getByRole('region',{name:'Карточка лида'});
  await card.getByLabel('Новая стадия').selectOption('QUALIFIED');
  const save=card.getByRole('button',{name:'Подтвердить передачу в продажу',exact:true});
  assert.equal(await save.isDisabled(),true,'empty first name must block qualification');
  await card.getByLabel('Имя клиента').fill('Анна');
  await card.getByLabel('Телефон клиента').fill('+7');
  assert.equal(await save.isDisabled(),true,'incomplete phone must block qualification');
  await card.getByLabel('Телефон клиента').fill('+79991234567');
  await card.getByText('После перехода в «Качественный лид»',{exact:false}).waitFor();
  await card.getByRole('button',{name:'Подтвердить передачу в продажу',exact:true}).click();
  const transition=card.getByRole('region',{name:'Переход в сделку'});
  await transition.getByRole('status').filter({hasText:'Сделка пока не найдена'}).waitFor();
  assert.equal(await transition.getByRole('button',{name:'Открыть в «Моих сделках»'}).count(),0);
  assert.equal(writes,1);
  ready=true;
  const checked=page.waitForResponse(r=>r.url().endsWith('/leads/42/qualification'));
  await page.clock.fastForward(3001);await checked;
  await transition.getByRole('button',{name:'Открыть в «Моих сделках»'}).waitFor();
  await page.clock.fastForward(30001);
  assert.equal(checks,2,'polling stops when a deal is found');
  assert.equal(writes,1,'waiting and polling must never repeat the stage transition');
  await transition.getByRole('button',{name:'Открыть в «Моих сделках»'}).click();
  await page.getByRole('region',{name:'Карточка сделки'}).getByRole('heading',{name:sale.title}).waitFor();
  assert.equal(writes,1);
}));

test('qualification: a late lookup cannot open a deal for a different selected lead', async () => fixture(async(page,base)=>{
  const qualified={...lead('42'),qualified:true};
  let release,started;
  const requested=new Promise(resolve=>{started=resolve;});
  const finished=new Promise(resolve=>{release=resolve;});
  await routes(page,base,async(route,url)=>{
    if(url.pathname.endsWith('/qualification')){started();await finished;return route.fulfill({json:{state:'ready',message:'Найдена',deals:[{id:'99',title:'Старая сделка',url:'https://crm.example/deal/99'}]}});}
    const match=url.pathname.match(/\/leads\/(\d+)$/);
    if(match)return route.fulfill({json:{lead:match[1]==='42'?qualified:lead('43'),description:'',tasks:{items:[],more:false},comments:{items:[],more:false}}});
    return route.fulfill({json:{items:[qualified,lead('43')],stages,next:null,total:2}});
  });
  await page.getByRole('button',{name:/Клиент 42/}).click();await requested;
  await page.getByRole('button',{name:/Клиент 43/}).click();
  await page.getByRole('region',{name:'Карточка лида'}).getByRole('heading',{name:'Клиент 43'}).waitFor();
  release();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await page.getByRole('region',{name:'Переход в сделку'}).count(),0);
  assert.equal(await page.getByText('Старая сделка',{exact:true}).count(),0);
}));


test('qualification: dedicated handoff is available while other stage writes remain disabled',async()=>fixture(async(page,base)=>{
 const choices=[{id:'NEW',name:'Не обработан',semantics:'P'},{id:'MISSED',name:'Недозвон',semantics:'P'},{id:'QUALITY',name:'Качественный лид',semantics:'P',qualifies_lead:true}];
 let record={...lead('42'),first_name:'Иван',qualified:false},writes=0,fail=true;
 await routes(page,base,(route,url)=>{
  if(url.pathname.endsWith('/leads/42/stage')){
   const body=route.request().postDataJSON();assert.equal(body.stage_id,'QUALITY');assert.deepEqual(body.qualification,{name:'Анна',phone:'+79991234567'});assert.equal(body.manager_id,undefined);writes++;
   if(fail)return route.fulfill({status:422,json:{detail:'Битрикс не подтвердил переход. Проверьте обязательные поля.'}});
   record={...record,stage_id:'QUALITY',stage_name:'Качественный лид',qualified:true};return route.fulfill({json:{record,changed:true}});
  }
  if(url.pathname.endsWith('/leads/42/qualification'))return route.fulfill({json:{state:'waiting',message:'Ждём роботов',deals:[]}});
  if(url.pathname.endsWith('/leads/42'))return route.fulfill({json:{lead:record,description:'',tasks:{items:[],more:false},comments:{items:[],more:false},stages:choices,stage_editing_enabled:false,qualification_enabled:true}});
  return route.fulfill({json:{items:[record],stages:choices,next:null,total:1}});
 });
 await page.getByRole('button',{name:/Клиент 42/}).click();const card=page.getByRole('region',{name:'Карточка лида'});
 await card.getByRole('button',{name:'Передать в продажу',exact:true}).click();assert.equal(await card.getByLabel('Новая стадия').locator('option[value="MISSED"]').count(),1);assert.equal(await card.getByLabel('Новая стадия').locator('option[value="MISSED"]').evaluate(option=>option.disabled),true);
 assert.equal(await card.getByLabel('Имя клиента').inputValue(),'Иван');assert.equal(await card.getByLabel('Телефон клиента').inputValue(),'+79990000000');
 await card.getByLabel('Имя клиента').fill('Анна');await card.getByLabel('Телефон клиента').fill('+79991234567');
 await card.getByRole('button',{name:'Подтвердить передачу в продажу',exact:true}).click();await card.getByRole('alert').waitFor();
 assert.equal(await card.locator('.badge.lead-stage').innerText(),'Не обработан');assert.equal(await card.getByLabel('Имя клиента').inputValue(),'Анна');assert.equal(writes,1);
 fail=false;await card.getByRole('button',{name:'Обновить карточку',exact:true}).click();await card.getByRole('button',{name:'Передать в продажу',exact:true}).click();
 await card.getByLabel('Имя клиента').fill('Анна');await card.getByLabel('Телефон клиента').fill('+79991234567');
 await card.getByRole('button',{name:'Подтвердить передачу в продажу',exact:true}).evaluate(b=>{b.click();b.click();});
 await card.getByRole('region',{name:'Переход в сделку'}).getByText('Ждём роботов',{exact:true}).waitFor();assert.equal(writes,2);
 assert.equal(await card.getByRole('button',{name:'Передать в продажу',exact:true}).count(),0);
}));

for(const kind of ['lead','deal'])test(`${kind}: full funnel stays visible and every ordinary stage sends only its stage change`,async()=>fixture(async(page,base)=>{
 const names=kind==='lead'?['Не обработан','Недозвон','Неудобно говорить','Маленький долг/не подходит по ситуации','Работает с другой компанией']:['Не обработан','Приоритет','Недозвон','Неудобно говорить','Думает','Возражение','Условно качественные','Нет смысла звонить','Начал работать с другой компанией','Ушли в игнор','Возврат на первую линию','Прогрев на МФЦ','Ждём паспорт','Договор составлен, ждём подписания','Прогрев'];
 const choices=names.map((name,i)=>({id:i?`STAGE_${i}`:'NEW',name,semantics:'P'}));
 if(kind==='lead')choices.push({id:'QUALITY',name:'Качественный лид',semantics:'P',qualifies_lead:true});
 const endpoint=kind==='lead'?'leads':'deals';let record={...lead('42'),title:'Тестовая карточка',qualified:false},writes=0;
 await routes(page,base,(route,url)=>{
  if(url.pathname.endsWith(`/${endpoint}/42/stage`)){
   const body=route.request().postDataJSON();assert.equal(body.qualification,undefined);assert.equal(body.expected_stage_id,record.stage_id);const stage=choices.find(s=>s.id===body.stage_id);assert.ok(stage);writes++;
   record={...record,stage_id:stage.id,stage_name:stage.name};return route.fulfill({json:{record,changed:true}});
  }
  if(url.pathname.endsWith(`/${endpoint}/42`))return route.fulfill({json:{[kind]:record,description:'',tasks:{items:[],more:false},comments:{items:[],more:false},stages:choices,stage_editing_enabled:true,qualification_enabled:kind==='lead'}});
  return route.fulfill({json:{items:[record],stages:choices,next:null,total:1}});
 });
 if(kind==='deal')await page.getByRole('navigation',{name:'Разделы',exact:true}).getByRole('button',{name:'Мои сделки',exact:true}).click();
 await page.getByRole('button',{name:kind==='lead'?/Клиент 42/:/Тестовая карточка/}).click();
 const card=page.getByRole('region',{name:kind==='lead'?'Карточка лида':'Карточка сделки'});
 const selector=card.getByLabel('Новая стадия');await selector.locator('option').nth(choices.length-1).waitFor({state:'attached'});assert.deepEqual(await selector.locator('option').allTextContents(),choices.map(s=>s.name));
 for(const stage of choices.slice(1).filter(s=>s.id!=='QUALITY')){
  await selector.selectOption(stage.id);assert.equal(await card.getByLabel('Имя клиента').count(),0);
  await card.getByRole('button',{name:'Сохранить стадию',exact:true}).click();
  await page.waitForFunction(name=>document.querySelector('.lead-detail .badge.lead-stage')?.textContent===name,stage.name);
  assert.equal(await selector.inputValue(),stage.id);
 }
 assert.equal(writes,names.length-1);
 if(kind==='lead'){
  await card.getByRole('button',{name:'Передать в продажу',exact:true}).click();await card.getByLabel('Имя клиента').waitFor();
  await selector.selectOption('STAGE_1');assert.equal(await card.getByLabel('Имя клиента').count(),0);
  assert.deepEqual(await selector.locator('option').allTextContents(),choices.map(s=>s.name));
 }
}));
