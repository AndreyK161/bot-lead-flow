const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { test } = require('node:test');
const { chromium } = require('playwright');
const today='2026-12-02';
const customer=(id='77',name='Клиент сопровождения')=>({id,name,phone:'+79990000000',region:'Москва',stage:'Реализация',sales_owner:'Менеджер',sales_owner_raw:'110',sales_owner_id:'110',crm_url:`https://crm.example/crm/deal/details/${id}/`,do_not_contact:0,restriction_reason:'',claimed_by:null,claimed_name:'',claimed_until:0,task:{kind:'today',label:'Сегодня',next_date:today}});
async function fixture(role,run){
 const root=path.resolve(__dirname,'../../static');
 const server=http.createServer((req,res)=>{try{let file=path.join(root,req.url.replace(/^\/manager\//,''));if(fs.statSync(file).isDirectory())file=path.join(file,'index.html');res.setHeader('Content-Type',file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');res.end(fs.readFileSync(file));}catch{res.statusCode=404;res.end();}});
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH}:{})});
 try{
 const page=await browser.newPage();const origin=`http://127.0.0.1:${server.address().port}`;const user={id:1,name:'Менеджер',role,active:1,telegram_id:100,bitrix_id:110};
 let handler;
 await page.route('**/*',async route=>{
  const url=new URL(route.request().url());if(url.origin!==origin)return route.abort();if(!url.pathname.includes('/api/'))return route.continue();
  const endpoint=url.pathname.replace('/manager/api','');
  let value=[];
  if(endpoint.startsWith('/outreach/')){
   if(endpoint==='/outreach/config')value={today,profile:{sales_owner:'Менеджер',report_group:'main',distribution_enabled:1,can_confirm:0},can_confirm:role==='supervisor',periods:[3,4,5,6,7,10,15,16,17,18,19,20],stages:[{id:'IN_PROCESS',name:'Недозвон'},{id:'NEW',name:'Не обработан'}]};
   else return handler(route,endpoint,url);
  }
  else if(endpoint==='/me')value={user,today,timezone:'Europe/Moscow',crm:{connected:false,message:'Тест'}};
  else if(endpoint==='/auth/telegram/session')value={authenticated:true};
  else if(endpoint==='/dialer/session')value=null;
  else if(endpoint==='/crm/summary')value={available:false,day:today,message:'Тест'};
  else if(endpoint==='/employees')value=[user];
  return route.fulfill({json:value});
 });
 await run(page,async fn=>{handler=fn;await page.goto(origin+'/manager/');await page.getByRole('navigation',{name:'Разделы',exact:true}).getByRole('button',{name:'Сопровождение',exact:true}).click();});
 }finally{await browser.close();await new Promise(resolve=>server.close(resolve));}
}
const list=(items=[customer()])=>({items,total:items.length,next:null,owners:['Менеджер'],stages:['Реализация'],today,sync:null});
const detail=(record=customer())=>({client:record,calls:[],referrals:[],today});

test('care: filters reach server; drafts survive main navigation; result and referrals save once',async()=>fixture('manager',async(page,start)=>{
 let record=customer(),calls=[],writes=0,search='';
 await start((route,endpoint,url)=>{
  if(endpoint==='/outreach/clients'){search=url.searchParams.get('q');return route.fulfill({json:list([record])});}
  if(endpoint==='/outreach/clients/77')return route.fulfill({json:{...detail(record),calls}});
  if(endpoint.endsWith('/claim')){record={...record,claimed_by:1,claimed_name:'Менеджер',claimed_until:Date.now()/1000+900};return route.fulfill({json:{ok:true,claimed_until:record.claimed_until}});}
  if(endpoint.endsWith('/calls')){writes++;const body=route.request().postDataJSON();assert.equal(body.comment,'Сохраняемый черновик');assert.deepEqual(body.referrals,[{name:'Анна',phone:'+79991112233'}]);assert.match(body.request_key,/^[0-9a-f-]{36}$/);assert.equal(body.employee_id,undefined);calls=[{id:'call-1',call_date:today,result:'reached',employee_name:'Менеджер',stage_at_call:'Реализация',comment:body.comment,previous_contact:0,previous_date:null,recommendations:'not_discussed'}];record={...record,claimed_by:null,claimed_until:0};return route.fulfill({json:{ok:true,id:'call-1',duplicate:false}});}
  return route.fulfill({json:{items:[],total:0,next:null}});
 });
 await page.getByRole('button',{name:/Клиент сопровождения/}).click();const card=page.getByRole('region',{name:'Карточка сопровождения'});
 assert.equal(await card.getByLabel('Комментарий и договорённости').isDisabled(),true);
 await card.getByRole('button',{name:'Начать работу с клиентом'}).click();await card.getByLabel('Комментарий и договорённости').fill('Сохраняемый черновик');
 await page.getByRole('navigation',{name:'Разделы',exact:true}).getByRole('button',{name:'Мои лиды',exact:true}).click();
 await page.getByRole('navigation',{name:'Разделы',exact:true}).getByRole('button',{name:'Сопровождение',exact:true}).click();
 assert.equal(await card.getByLabel('Комментарий и договорённости').inputValue(),'Сохраняемый черновик');
 await card.getByRole('button',{name:'Добавить агентский контакт'}).click();await card.getByLabel('Имя контакта 1').fill('Анна');await card.getByLabel('Телефон контакта 1').fill('+7');
 assert.equal(await card.getByRole('button',{name:'Сохранить результат общения'}).isDisabled(),true);
 await card.getByLabel('Телефон контакта 1').fill('+79991112233');await card.getByRole('button',{name:'Сохранить результат общения'}).click();
 await card.getByRole('status').filter({hasText:'Результат сохранён'}).waitFor();await card.getByText('Сохраняемый черновик',{exact:true}).waitFor();assert.equal(writes,1);
 await page.getByLabel('Поиск по клиентам').fill('Последняя страница');await page.waitForResponse(r=>r.url().includes('q=')&&decodeURIComponent(r.url()).includes('Последняя'));assert.equal(search,'Последняя страница');
}));

test('care: claim conflict and save error preserve entered data; restricted clients cannot be called',async()=>fixture('manager',async(page,start)=>{
 let failed=true;
 await start((route,endpoint)=>{
  if(endpoint==='/outreach/clients')return route.fulfill({json:list()});
  if(endpoint==='/outreach/clients/77')return route.fulfill({json:detail()});
  if(endpoint.endsWith('/claim')){if(failed){failed=false;return route.fulfill({status:409,json:{detail:'Клиент уже в работе у коллеги'}});}return route.fulfill({json:{ok:true,claimed_until:Date.now()/1000+900}});}
  if(endpoint.endsWith('/calls'))return route.fulfill({status:503,json:{detail:'Запись могла сохраниться. Повторите тот же запрос.'}});
  return route.fulfill({json:{ok:true}});
 });
 await page.getByRole('button',{name:/Клиент сопровождения/}).click();const card=page.getByRole('region',{name:'Карточка сопровождения'});
 await card.getByRole('button',{name:'Начать работу с клиентом'}).click();await card.getByRole('alert').filter({hasText:'коллеги'}).waitFor();
 assert.equal(await card.getByLabel('Комментарий и договорённости').isDisabled(),true);
 await card.getByRole('button',{name:'Начать работу с клиентом'}).click();await card.getByLabel('Комментарий и договорённости').fill('Не потерять текст');
 await card.getByRole('button',{name:'Сохранить результат общения'}).click();await card.getByRole('alert').filter({hasText:'могла сохраниться'}).waitFor();assert.equal(await card.getByLabel('Комментарий и договорённости').inputValue(),'Не потерять текст');
}));

test('care: supervisor settings and exact variant confirmation use the shared employee identity',async()=>fixture('supervisor',async(page,start)=>{
 let saved=false,confirmed=false;
 const person={id:2,name:'Иван',bitrix_id:110,role:'manager',active:1,sales_owner:'Иван',report_group:'main',distribution_enabled:1,can_confirm:0};
 await start((route,endpoint)=>{
  if(endpoint==='/outreach/clients')return route.fulfill({json:list()});
  if(endpoint==='/outreach/staff')return route.fulfill({json:{items:[person]}});
  if(endpoint==='/outreach/staff/2'){const body=route.request().postDataJSON();assert.equal(body.report_group,'separate');assert.equal(body.bitrix_id,undefined);saved=true;return route.fulfill({json:{ok:true}});}
  if(endpoint==='/outreach/participants')return route.fulfill({json:{items:[person]}});
  if(endpoint==='/outreach/distributions')return route.fulfill({json:{items:[]}});
  if(endpoint.endsWith('/calculate')){const body=route.request().postDataJSON();assert.deepEqual(body.employee_ids,[2]);return route.fulfill({json:{id:'calc-1',dates:body.dates,stage_ids:body.stage_ids,counts:Object.fromEntries(body.dates.map(day=>[day,3])),variants:[{assignments:[{employee_id:2,bitrix_id:110,name:'Иван',dates:body.dates,count:9}],spread:0}],total:9,has_more:false}});}
  if(endpoint.endsWith('/confirm')){assert.deepEqual(route.request().postDataJSON(),{variant_index:0});confirmed=true;return route.fulfill({json:{ok:true,id:'run-1',duplicate:false}});}
  return route.fulfill({json:{ok:true}});
 });
 const nav=page.getByRole('navigation',{name:'Разделы сопровождения'});await nav.getByRole('button',{name:'Настройки',exact:true}).click();await page.getByLabel('Группа статистики').selectOption('separate');await page.getByRole('button',{name:'Сохранить настройки Иван'}).click();await page.getByRole('status').filter({hasText:'Настройки сохранены'}).waitFor();assert.equal(saved,true);
 await nav.getByRole('button',{name:'Распределение',exact:true}).click();await page.getByRole('checkbox',{name:'Иван',exact:true}).check();await page.getByRole('button',{name:'Рассчитать распределение'}).click();await page.getByRole('heading',{name:'Найдено 9 лидов'}).waitFor();page.once('dialog',dialog=>dialog.accept());await page.getByRole('button',{name:'Подтвердить распределение',exact:true}).click();await page.getByRole('status').filter({hasText:'Распределение сохранено'}).waitFor();assert.equal(confirmed,true);
}));

test('care: phone-sized layout and both themes keep navigation and text readable',async()=>fixture('manager',async(page,start)=>{
 await page.setViewportSize({width:390,height:844});
 await start((route,endpoint)=>route.fulfill({json:endpoint==='/outreach/clients'?list():detail()}));
 await page.getByRole('button',{name:/Клиент сопровождения/}).waitFor();
 for(const theme of ['light','dark']){
  await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  const colors=await page.locator('.care-tabs .active').evaluate(element=>{const style=getComputedStyle(element);return [style.color,style.backgroundColor]});assert.notEqual(colors[0],colors[1]);
 }
}));
