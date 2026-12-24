const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const {test}=require('node:test');
const {chromium}=require('playwright');
for(const role of ['manager','supervisor']) test(`${role}: workplace menu includes day planning and existing CRM sections`,async()=>{
 const root=path.resolve(__dirname,'../../static');
 const server=http.createServer((req,res)=>{try{let file=path.join(root,req.url.replace(/^\/manager\//,''));if(fs.statSync(file).isDirectory())file=path.join(file,'index.html');res.setHeader('Content-Type',file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');res.end(fs.readFileSync(file));}catch{res.statusCode=404;res.end();}});
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 let browser;
 try{
 browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH}:{})});const page=await browser.newPage();const origin=`http://127.0.0.1:${server.address().port}`;const requested=[];
 await page.route('**/*',route=>{const url=new URL(route.request().url());if(url.origin!==origin)return route.abort();if(!url.pathname.includes('/api/'))return route.continue();const endpoint=url.pathname.replace('/manager/api','');requested.push(endpoint);let value=[];if(endpoint==='/auth/telegram/session')value={authenticated:true};else if(endpoint==='/me')value={user:{id:1,name:'Тест',role,active:1,telegram_id:1,bitrix_id:110},today:'2026-12-03',timezone:'Europe/Moscow',crm:{connected:false,message:'Тест'}};else if(endpoint==='/leads')value={items:[],stages:[],total:0,next:null};else if(endpoint==='/outreach/config')value={today:'2026-12-03',profile:{sales_owner:'',report_group:'main',distribution_enabled:0,can_confirm:0},can_confirm:role==='supervisor',periods:[3],stages:[]};else if(endpoint==='/outreach/clients')value={items:[],total:0,next:null,owners:[],stages:[],today:'2026-12-03',sync:null};return route.fulfill({json:value});});
 await page.goto(origin+'/manager/');const nav=page.getByRole('navigation',{name:'Разделы',exact:true});await nav.getByRole('button',{name:'Сопровождение',exact:true}).waitFor();
 assert.deepEqual(await nav.getByRole('button').allTextContents(),role==='manager'?['Главная','Мои лиды','Мои сделки','Обзвон','Сопровождение','Мой профиль','Мой план','Задачи','Мои результаты','История','Статистика']:['Обзор отдела','Сотрудники','Обзвон','Сопровождение','Планы','Прогресс','Согласования','История','Отчёты','Статистика']);
 await page.locator('.brand').click();await page.getByRole('heading',{name:role==='manager'?'Главная':'Обзор отдела',exact:true}).waitFor();
 assert.ok(requested.includes('/plans'), 'Day plans must load in the regular production build');
 if(role==='manager')assert.ok(await page.getByRole('button',{name:'Открыть план',exact:false}).count()>0);
 }finally{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
});
