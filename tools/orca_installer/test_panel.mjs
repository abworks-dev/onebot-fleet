// Synthetic operator events only. Run in an isolated disposable browser with no network.
import {createRequire} from 'node:module'
const {chromium}=createRequire(import.meta.url)(process.argv[4] || 'playwright')
import {mkdirSync,readFileSync} from 'node:fs'
import {stripTypeScriptTypes} from 'node:module'
import assert from 'node:assert/strict'
import {resolve} from 'node:path'
const dir=resolve(process.argv[2]||'orca_plugin_onebot_fleet','src')
const html=readFileSync(dir+'/panel.html','utf8').replace(/<script .*<\/script>/,'')
const script=stripTypeScriptTypes(readFileSync(dir+'/view.ts','utf8').replace('export function','function')+
  readFileSync(dir+'/panel.ts','utf8').replace(/^import .*$/gm,''))
const browser=await chromium.launch({executablePath:process.argv[5],headless:true,args:['--disable-gpu']})
const page=await browser.newPage({viewport:{width:392,height:940},deviceScaleFactor:2,colorScheme:'dark',offline:true})
await page.clock.setFixedTime(new Date(2026,0,1,9,41,0))
const errors=[]
page.on('pageerror',e=>errors.push(e.message))
page.setDefaultTimeout(4500)
try{
 await page.setContent(html)
 await page.evaluate(()=>{
  const d=window.mock={order:[],installed:false,setup:{kind:"community",phase:"ready"},base:[3001,6099],nextPair:[3001,6099],owner:'21001',canAdd:true,
   stability:{auto:true,desktop:true,recover:true,watching:true},canStart:true,revision:0,ledgers:true,service:{},policy:{version:1,mode:'independent',bot:'a',groups:[],contacts:[],revision:0},
   bots:[{id:'a',name:'个人助手',group:false},{id:'b',name:'阅读助手',group:false},{id:'c',name:'群聊助手',group:true}],requests:[]}
  window.calls=[]
  window.orca={plugin:{request:async(_,body)=>{
   window.calls.push(body.action)
   if(body.action==='options')d.stability={...d.stability,...body}
   if(body.action==='install'){
    if(!body.consent||body.owner!=='21001') throw Error('consent')
    d.installed=true
   }else if(body.action==='add'){
    d.order=['slot1']
    d.slot1={port:3001,admin:6099,number:body.number,ui:true,renew:true,running:true,launch:false}
   }else if(body.action==='scan'){
    return {ok:true,data:{...structuredClone(d),png:'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l+0AAAAASUVORK5CYII='}}
   }else if(body.action==='access'){d.policy=body.policy;d.policy.revision++}
   else if(body.action==='lookup'){d.choices=[{id:'30001',name:'阅读小组'}]}
   return {ok:true,data:structuredClone(d)}
  }}}
 })
 await page.addScriptTag({content:script})
 const click=async(op,val)=>page.locator('[data-op="'+op+'"]'+(val?'[data-v="'+val+'"]':'')).first().click()
 const shot=async name=>{
  if(!process.argv[3])return
  mkdirSync(process.argv[3],{recursive:true})
  await page.evaluate(()=>document.fonts.ready)
  assert.equal(await page.locator('#qr').count(),0)
  const body=page.locator('body')
  const box=await body.boundingBox()
  await page.screenshot({path:resolve(process.argv[3],name+'.png'),clip:{x:0,y:0,width:392,height:Math.ceil(box.height)}})
 }
 await page.getByText('首次设置',{exact:true}).waitFor()
 await shot('welcome')
 await page.fill('#owner','21001')
 await click('install')
 assert.equal(await page.evaluate(()=>window.calls.includes('install')),false)
 await page.check('#consent')
 await click('install')
 await page.getByText('添加第一个 QQ 账号').waitFor()
 await click('add')
 await page.fill('#number','10001')
 await shot('add-account')
 await page.fill('#ui','3001')
 await click('portsSave')
 await page.locator('#msg[data-kind=error]').waitFor()
 await page.fill('#ui','6099')
 await click('portsSave')
 await page.locator('#qr').waitFor()
 await click('retry')
 await page.locator('#qr').waitFor()
 assert.equal(await page.evaluate(()=>window.calls.filter(k=>k==='retry').length),1)
 await click('close')
 await page.evaluate(()=>Object.assign(window.mock.slot1,{loginPhase:'no_code',ui:false,renew:true}))
 await click('refresh')
 await page.getByText('重新取码',{exact:true}).waitFor()
 await page.getByText('客户端已启动，但还没有生成二维码。可以重新取码。').waitFor()
 await page.evaluate(()=>Object.assign(window.mock.slot1,{loginPhase:'duplicate'}))
 await click('refresh')
 await page.getByText(/QQ 提示此账号已登录/).waitFor()
 await page.evaluate(()=>Object.assign(window.mock.slot1,{loginPhase:'qr',ui:true}))
 await click('retry')
 await page.locator('#qr').waitFor()
 await click('close')
 await page.evaluate(()=>{
   const d=window.mock
   Object.assign(d.slot1,{number:'10001',nickname:'青禾',ws:true,ui:false,loginPhase:'',renew:false})
   d.slot2={...d.slot1,number:'10002',nickname:'小满',port:3002,admin:6100}
   d.slot3={...d.slot1,number:'10003',nickname:'问竹',port:3003,admin:6101}
   d.order.push('slot2','slot3')
   d.service={live:true,stage:'ready',online:d.order,received:3,sent:3,revision:d.policy.revision}
 })
 await click('refresh');await page.getByText('青禾').waitFor()
 assert.equal(await page.locator('#qr').count(),0)
 await shot('pool')
 await page.uncheck('#pref-auto')
 await page.click('#savePrefs')
 await page.waitForFunction(()=>window.mock.stability.auto===false)
 await page.click('[data-op="testAlert"]')
 assert(await page.evaluate(()=>window.calls.includes('testAlert')))
 await page.selectOption('#mode','fresh')
 await page.selectOption('#bot','b')
 await page.click('#apply')
 await page.waitForFunction(()=>window.mock.policy.bot==='b'&&window.mock.policy.mode==='fresh')
 await click('page','access')
 await click('person')
 await page.fill('#identifier','20002')
 await click('manual')
 await click('savePerson')
 await page.waitForFunction(()=>window.mock.policy.contacts.length===1)
 await click('group')
 await click('refresh')
 await click('group')
 await click('lookup')
 await click('pick')
 assert.equal(await page.locator('#groupBot option').count(),2)
 await page.selectOption('#groupBot','c')
 await page.check('#reviewed')
 await page.fill('#identifier','20003')
 await click('manual')
 await shot('group')
 await click('saveGroup')
 await page.waitForFunction(()=>window.mock.policy.groups.length===1)
 await click('refresh')
 await shot('access')
 await click('remove','g30001')
 await click('confirm')
 await page.waitForFunction(()=>window.mock.policy.groups.length===0)
 await click('page','pool')
 for(const width of [282,320,368,480]){
   await page.setViewportSize({width,height:990})
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'layout at '+width)
 }
 assert.deepEqual(errors,[])
 assert(!/切换到专用|迁入|原配置|AstrBot|主号|备用号/.test(await page.locator('body').innerText()))
 console.log('PASS empty, conflict, in-panel QR refresh, full identity, Bot, fresh mode, contact, group, revoke, 4 widths')
} catch(e) { console.log('FAIL',String(e).slice(0,400),errors.slice(0,4));process.exitCode=1 }
finally{await browser.close()}
