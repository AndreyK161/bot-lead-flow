const assert=require('node:assert/strict');
const fs=require('node:fs');const http=require('node:http');const path=require('node:path');
const {test}=require('node:test');const {chromium}=require('playwright');
const today='2026-12-07';
const data=(start=today,end=today)=>({available:true,period:{start,end},employee:{id:1,name:'Менеджер'},generated_at:'2026-12-07T09:00:00Z',timezone:'Europe/Moscow',
 calls:{configured:true,total:20,outbound:16,answered:8,missed:8,incoming:4,incoming_answered:3,incoming_missed:1,long_calls:3,duration_seconds:2000,average_seconds:250,unique_numbers:10},
 leads:{processed:12,stages:{'Недозвон':7,'Качественный лид':5},stage_labels_live:true},
 contracts:{count:2,revenue:{RUB:'123456.78'},missing_amount:1,sources:[{name:'Реклама',count:2,revenue:{RUB:'123456.78'},missing_amount:1}]},
 workload:{leads:{total:30,unprocessed:2,stages:{'Недозвон':28,'Не обработан':2}},deals:{total:20,category_id:'0',stages:{'Думает':20}},tasks:{due_today:4,overdue:2,items:[{id:'1',title:'Позвонить клиенту',deadline:'2026-12-06T09:00:00Z',url:'https://crm.example/task/1'}]}},
 daily:[{day:start,outbound:16,answered:8,processed:12}],errors:{}});
async function fixture(role,handler,run){
 const root=path.resolve(__dirname,'../../static');const server=http.createServer((req,res)=>{try{let f=path.join(root,req.url.replace(/^\/manager\//,''));if(fs.statSync(f).isDirectory())f=path.join(f,'index.html');res.setHeader('Content-Type',f.endsWith('.js')?'application/javascript':f.endsWith('.css')?'text/css':'text/html');res.end(fs.readFileSync(f));}catch{res.statusCode=404;res.end();}});
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));let browser;
 try{browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH}:{})});const page=await browser.newPage({timezoneId:'Pacific/Honolulu'});const errors=[];page.on('pageerror',e=>errors.push(e.message));const origin=`http://127.0.0.1:${server.address().port}`;
 const user={id:1,name:'Менеджер',role,active:1,telegram_id:123,bitrix_id:110};
 await page.route('**/*',route=>{const url=new URL(route.request().url());if(url.origin!==origin)return route.abort();if(!url.pathname.includes('/api/'))return route.continue();const endpoint=url.pathname.replace('/manager/api','');let value=[];
 if(endpoint==='/sales/statistics')return handler(route,url);
 if(endpoint==='/me')value={user,today,timezone:'Europe/Moscow',crm:{connected:false,message:'Тест'}};
 else if(endpoint==='/auth/telegram/session')value={authenticated:true};
 else if(endpoint==='/employees')value=[{...user,id:2,name:'Иван',role:'manager'},{...user,id:3,name:'Анна',role:'manager'}];
 else if(endpoint==='/leads')value={items:[],stages:[],total:0,next:null};
 else if(endpoint==='/outreach/config')value={today,profile:{sales_owner:'',report_group:'main',distribution_enabled:0,can_confirm:0},can_confirm:true,periods:[3],stages:[]};
 else if(endpoint==='/outreach/clients')value={items:[],total:0,next:null,owners:[],stages:[],today,sync:null};
 return route.fulfill({json:value});});
 await page.goto(origin+'/manager/');await page.getByRole('navigation',{name:'Разделы',exact:true}).getByRole('button',{name:'Статистика',exact:true}).click();await run(page);assert.deepEqual(errors,[]);
 }finally{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
}
function metric(page,label){return page.locator('.sales-metric').filter({has:page.getByText(label,{exact:true})}).locator('strong');}

test('statistics: ruble amounts and period presets remain distinct from current workload',async()=>{
 const requests=[];await fixture('manager',(route,url)=>{requests.push(url);return route.fulfill({json:data(url.searchParams.get('start'),url.searchParams.get('end'))});},async page=>{
 await page.getByRole('heading',{name:'Результаты за период',exact:true}).waitFor();assert.equal(await metric(page,'Обработано лидов').textContent(),'12');assert.equal(await metric(page,'Доля дозвона').textContent(),'50,0%');await page.getByText('123 456,78 ₽',{exact:true}).first().waitFor();assert.equal(await page.getByText(/USD/).count(),0);
 assert.equal(requests[0].searchParams.has('employee_id'),false);
 await page.getByRole('button',{name:'Вчера',exact:true}).click();await page.waitForResponse(r=>r.url().includes('start=2026-12-06'));await page.getByRole('heading',{name:'Результаты за период',exact:true}).waitFor();
 assert.equal(requests.at(-1).searchParams.get('end'),'2026-12-06');assert.equal(await metric(page,'Активных лидов').textContent(),'30');
 await page.getByRole('button',{name:'Эта неделя',exact:true}).click();await page.getByLabel('Статистика с').evaluate(el=>{if(el.value!=='2026-12-07')throw Error(el.value);});
 await page.getByRole('button',{name:'7 дней',exact:true}).click();assert.equal(await page.getByLabel('Статистика с').inputValue(),'2026-12-01');
 await page.getByLabel('Статистика с').fill('2026-12-02');assert.equal(requests.at(-1).searchParams.get('start'),'2026-12-01');await page.getByRole('button',{name:'Показать',exact:true}).click();await page.waitForResponse(r=>r.url().includes('start=2026-12-02'));assert.equal(requests.at(-1).searchParams.get('refresh'),'true');
 });
});

test('statistics: partial failure and unmapped telephony show dashes; malformed responses can retry',async()=>{
 let mode='partial';await fixture('manager',(route)=>{const result=data();if(mode==='partial'){result.calls=null;result.errors.calls='Телефония недоступна';}else if(mode==='unmapped'){result.calls.configured=false;}else if(mode==='bad'){result.contracts.revenue.RUB='NaN';}return route.fulfill({json:result});},async page=>{
 await page.getByRole('heading',{name:'Результаты за период',exact:true}).waitFor();assert.equal(await metric(page,'Исходящие звонки').textContent(),'—');assert.equal(await metric(page,'Обработано лидов').textContent(),'12');
 mode='unmapped';await page.getByRole('button',{name:'Обновить данные',exact:true}).click();await page.getByText(/Телефония не привязана/).waitFor();assert.equal(await metric(page,'Доля дозвона').textContent(),'—');
 mode='bad';await page.getByRole('button',{name:'Обновить данные',exact:true}).click();await page.getByRole('alert').waitFor();assert.equal(await page.getByText('NaN',{exact:true}).count(),0);
 mode='good';await page.getByRole('button',{name:'Повторить загрузку статистики',exact:true}).click();await page.getByRole('heading',{name:'Результаты за период',exact:true}).waitFor();assert.equal(await metric(page,'Исходящие звонки').textContent(),'16');
 });
});

test('statistics: supervisor must select employee and late previous responses cannot replace current employee',async()=>{
 let calls=0,release;await fixture('supervisor',async(route,url)=>{calls++;const id=url.searchParams.get('employee_id');if(id==='2')await new Promise(resolve=>release=resolve);const result=data();result.employee={id:Number(id),name:id==='2'?'Иван':'Анна'};return route.fulfill({json:result});},async page=>{
 await Promise.all([page.waitForRequest(r=>r.url().includes('employee_id=2')),page.getByLabel('Менеджер статистики').selectOption('2')]);await page.getByLabel('Менеджер статистики').selectOption('3');await page.getByRole('heading',{name:'Анна',exact:true}).waitFor();const previous=page.waitForResponse(r=>r.url().includes('employee_id=2'));release();await previous;assert.equal(await page.getByRole('heading',{name:'Анна',exact:true}).count(),1);assert.equal(calls,2);
 });
});

test('statistics: phone layout and themes contain wide charts and tables',async()=>fixture('manager',route=>route.fulfill({json:data()}),async page=>{
 await page.getByRole('heading',{name:'Результаты за период',exact:true}).waitFor();await page.screenshot({path:'/tmp/sales-statistics-desktop.png',fullPage:true});await page.setViewportSize({width:390,height:844});
 for(const theme of ['light','dark']){await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.getByText('Таблица по дням',{exact:true}).click();assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);await page.getByText('Таблица по дням',{exact:true}).click();await page.screenshot({path:`/tmp/sales-statistics-mobile-${theme}.png`,fullPage:true});}
}));
