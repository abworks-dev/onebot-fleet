export function mountFleet(call:(input:any)=>Promise<any>,targetLabel='Bot'){
type Row=Record<string,any>
const $=(id:string)=>document.getElementById(id)!
const field=(id:string)=>$(id) as HTMLInputElement
const value=(id:string)=>field(id)?.value?.trim()||''
const h=(x:unknown)=>String(x??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'","&#39;")
const button=(op:string,label:string,v='',style='',off=false)=>`<button type="button" data-op="${op}" data-v="${h(v)}" class="${style}" ${off?'disabled':''}>${h(label)}</button>`
const option=(id:string,name:string,s:string)=>`<option value="${h(id)}" ${id===s?'selected':''}>${h(name)}</option>`
const time=(t:number)=>new Date(t).toLocaleTimeString('zh-CN',{hour12:false})
const status=(name:string,color='')=>`<span class="dot ${color}">${h(name)}</span>`
const tips:Record<string,string>={invalid:'请输入正确的 QQ 号或群号。',ports:'端口重复、已占用或由本机服务保留。请更换端口。',range:'端口范围为 1024 到 65535。',duplicate:'该账号已存在，或与已绑定的本人账号相同。',offline:'请选择已核验的在线账号。',bot:'未找到可用的本机 Bot，请刷新列表。',groupBot:'请选择与私人管家分开的专用低权限 Bot。',member:'请至少选择一位允许发言的群成员。',changed:'设置已在其他窗口更改，请刷新后重试。',limit:'已达到容量限制。',lookup:'暂时无法获取列表。可手动输入号码，或检查对应账号是否在群内。',busy:'服务正在处理任务或配置已变化。请刷新后再试。',host:'本机控制器无响应。请检查服务状态。',config:'本机配置需要检查，未覆盖现有文件。'}
tips.retryTimeout='实例还在停止，请稍后刷新状态。不会重复启动。'
const loginInfo:Record<string,string>={
 duplicate:'QQ 提示此账号已登录。请核对手机上选择的账号和电脑端登录状态，再重新取码。',
 network:'QQ 登录服务暂未连上，请检查网络后重新取码。',
 no_code:'客户端已启动，但还没有生成二维码。可以重新取码。',
 expired:'二维码已过期，请重新取码。',
 waiting:'正在等待 QQ 生成二维码…',
 initializing:'已收到登录确认，正在等待 OneBot 端口。若长时间未就绪，请核对扫码账号。'
}
let data:Row, page='pool', pageKey='', edit='', sub='', locked=false, queued:any
let list:Row[]=[], picked='', draft:Row={}, scan='', waitUntil=0, scanEnd=0, prompt='', flash=0
const request=async(action:string,body:Row={})=>{
 const r=await call({action,...body}) as Row
 if(!r?.ok) throw new Error(r?.reason||'host')
 return r.data
}
function notify(text='',kind=''){
 $('msg').textContent=text
 $('msg').dataset.kind=kind
 if(flash) window.clearTimeout(flash)
 if(kind==='ok') flash=window.setTimeout(()=>notify(),5000)
}
function close(){
 if($('qr')) $('qr').removeAttribute('src')
 edit='';sub='';pageKey='';scan='';prompt='';waitUntil=0;draft={};list=[]
}
function flags(){
 const s=data.service
 const checked=s.online||[]
 const busy=s.live||data.poolBusy
 const conflict=data.conflict||data.order.some((k:string)=>data[k].conflict)
 return {s,checked,busy,conflict}
}
function name(k:string){const r=data[k];return r.alias||r.nickname||r.number}
function pair(p:number[]){
 return `<div class="cols"><label>OneBot 端口<input type="number" min="1024" max="65535" id="ws" value="${p[0]||''}"></label><label>管理端口<input type="number" min="1024" max="65535" id="ui" value="${p[1]||''}"></label></div>`
}
function portsForm(){
 const base=edit==='base',adding=edit==='add',r=data[pageKey]
 const p=base?data.base:adding?data.nextPair:[r.port,r.admin]
 return `<div class="sheet stack">
 <h3>${base?'默认起始端口':adding?'添加 QQ 账号':'编辑端口 · '+h(r.number)}</h3>
 ${adding?'<label>QQ 号<input id="number" maxlength="12" inputmode="numeric" autocomplete="off" placeholder="输入要登录的账号"></label>':''}
 ${pair(p)}
 <p>${base?'按同一序号递增，任一端口被占用就跳过这对。已有账号不变。':adding?'已自动推荐可用端口，可分别修改。':'只修改这个账号，下次启动时生效。'}</p>
 <div class="actions">${button('close','取消')}${button('portsSave',adding?'创建并启动':'保存端口','','primary')}</div></div>`
}
function accounts(){
 const {s,checked,busy,conflict}=flags(), n=data.order.length
 let html=`<section id="slots"><div class="row"><h2>QQ 账号 <span class="count">${n}</span></h2>
 <div class="left">${button('base','端口设置','','soft')}${n?button('add','＋ 添加账号','','',!data.canAdd||busy):''}</div></div><div class="box">`
 if(!n&&!edit) html+=`<div class="empty"><h2>添加第一个 QQ 账号</h2><p>输入 QQ 号，扫码登录后即可连接 Bot。</p>${button('add','＋ 添加账号','','primary',!data.canAdd)}</div>`
 if(n) html+='<div class="grid top"><span>昵称 / QQ 号</span><span>OneBot</span><span>管理</span><span></span></div>'
 for(const k of data.order){
  const r=data[k],on=checked.includes(k), open=pageKey===k
  const stalled=['network','no_code','duplicate'].includes(r.loginPhase)
  let flag=r.conflict?status('冲突','warn'):on?status('在线','ok'):r.ws?status('就绪'):r.stale?status('已过期','warn'):r.ui?status('待扫码','warn'):stalled?status('待处理','warn'):r.running?status('启动中'):status('已停止')
  html+=`<div class="grid"><div><div class="topline"><span class="name">${h(r.alias||r.nickname||'QQ 账号')}</span>${flag}</div><div class="qq">${h(r.number)}</div></div><span>${r.port}</span><span>${r.admin}</span><button class="go" data-op="row" data-v="${k}" aria-label="${h(name(k))} 账号设置" aria-expanded="${open}">${open?'−':'···'}</button></div>`
  if(scan!==k && loginInfo[r.loginPhase]&&!r.conflict)html+=`<p class="op">${h(loginInfo[r.loginPhase])}</p>`
  if(scan!==k && (!r.running||r.ui||r.stale||stalled)) html+=`<div class="op actions">${r.ui?button('scan','扫码登录',k,'primary'):r.stale||stalled?button('retry','重新取码',k,'primary',!r.renew):button('launch','启动账号',k,'',!r.launch)}</div>`
  if(open&&edit==='row') html+=`<div class="sheet stack"><p>QQ 昵称 · ${h(r.nickname||'暂未获取')}</p><p>本次收到 ${s.slots?.[k]?.received||0} · 已回执 ${s.slots?.[k]?.sent||0}</p><div class="lookup"><label>本地备注<input id="alias" maxlength="24" value="${h(r.alias||'')}" placeholder="可选，不改变 QQ 昵称"></label>${button('label','保存备注',k)}</div><p>${busy?'先停止桥接，再停止本账号即可修改端口。':r.running?'修改端口前请先停止本账号。其他账号不受影响。':'端口仅用于本机，保存后启动账号即可生效。'}</p><div class="actions">${button('ports','编辑端口',k,'',!r.launch)}${r.running?button('askHalt','停止账号',k,'danger',!r.canStop):''}</div></div>`
  if(open&&edit==='halt') html+=`<div class="sheet stack"><p>停止 ${h(name(k))} 的 NapCat 实例？再次启动可能要重新扫码。</p><div class="actions">${button('close','取消')}${button('halt','确认停止',k,'danger')}</div></div>`
  if(open&&edit==='ports') html+=portsForm()
  if(scan===k) html+=`<div id="scan" class="sheet"><h3>手机 QQ 扫码 · ${h(r.number)}</h3><img id="qr" class="qr" alt="登录二维码" hidden draggable="false"><p id="qrNote">正在获取本次登录码…</p><div class="actions">${button('retry','刷新二维码',k,'',!r.renew)}${button('close','收起')}</div><p>刷新会重启当前待扫码实例。</p></div>`
 }
 if(edit==='add'||edit==='base')html+=portsForm()
 html+='</div>'
 if(conflict) html+='<p class="warn">检测到端口或账号池被占用。请先处理冲突，避免重复连接。</p>'
 else if(data.ledgers===false) html+='<p class="warn">原账本缺失，连接已暂停。</p>'
 else if(s.live)html+='<p>停止桥接后可添加账号或修改端口，登录会保留。</p>'
 return html+'</section>'
}
function bots(selected:string,group=false){
 const available=data.bots.filter((b:Row)=>!b.paused&&(!group||(b.group&&b.id!==data.policy.bot)))
 return (available.some((b:Row)=>b.id===selected)?'':option('',group?'选择群专用 Bot':'请选择 Bot',''))+available.map((b:Row)=>option(b.id,b.name,selected)).join('')
}
function lifecycle(){
 const cfg=data.stability
 if(!cfg)return ''
 const toggle=(k:string,t:string)=>'<label class="left"><input type="checkbox" id="pref-'+k+'" '+(cfg[k]?'checked':'')+'>'+t+'</label>'
 const n=cfg.faults?.length||0
 return `<section class="block"><div class="row"><h2>运行保护</h2>${n?status(n+' 个异常','warn'):cfg.paused?status('已暂停'):cfg.watching?status('监控中','ok'):status('未启动')}</div>
 <div class="box pad stack">
 ${toggle('auto','随 Orca 自动启动')}
 ${toggle('recover','掉线后自动恢复')}
 ${toggle('desktop','桌面异常提醒')}
 <p>手动停止会保留。需要扫码时只提醒，不反复重启。</p>
 <div class="row">${button('testAlert','测试提醒','','soft',!cfg.desktop)}<button data-op="options" id="savePrefs" disabled>保存设置</button></div>
 </div></section>`
}
function bridge(){
 const {s}=flags(),p=data.policy
 const dirty=s.live&&s.revision!==p.revision
 const state=s.policyError?status('设置无效','warn'):dirty?status('等待生效','warn'):s.stage==='ready'?status('已连接','ok'):s.live?status('连接中'):status('未连接')
 const name=s.live?'停止桥接':'启动桥接'
 const reason:Row={failed:'启动失败，请检查本机账号和配置。',timeout:'账号核验超时，请确认已扫码登录。',pending:'存在未完成任务，已保护原有投递。',held:'账号暂不可用，请检查限流和准入。',conflict:'检测到其他连接，未重复启动。'}
 return `<section class="block"><div class="row"><h2>消息桥接</h2>${state}</div><div class="box pad stack">
 <div class="session"><label>连接到 ${h(targetLabel)}<select id="bot">${bots(p.bot)}</select></label>
 <label>私聊会话<select id="mode">${option('independent','独立会话',p.mode)}${option('fresh','每条新会话',p.mode)}</select></label></div>
 <p id="modeText">${p.mode==='fresh'?'每条消息新建会话，不继承上一条上下文。':'同一联系人延续对话，不同联系人各自独立。'}</p>
 <div class="row">${button('bots','刷新 Bot 列表','','soft')}<div class="actions"><button id="apply" class="primary" data-op="bind" hidden>保存设置</button>${button(s.live?'stop':'start',name,'',s.live?'':'primary',s.live?!!s.working||s.stage==='stopping':!data.canStart||!p.bot)}</div></div>
 ${reason[s.stage]?`<p class="warn">${reason[s.stage]}</p>`:''}
 </div><div class="row"><small>私聊 ${p.contacts.length+1} 人 · 授权群 ${p.groups.length} 个</small>${button('page','管理授权 →','access','soft')}</div></section>
 ${s.live||s.received?`<div class="row"><small>${s.live?'本次':'上次'}收到 ${s.received||0} · 已回执 ${s.sent||0}${s.uncertain?' · 未确认 '+s.uncertain:''}</small><small>${s.working?'处理中':s.lastAck?time(s.lastAck*1000):''}</small></div>`:''}`
}
function entry(x:Row,action:string,text:string,v:string,extra=''){
 return `<div class="line row"><div class="text"><div class="name">${h(x.name||x.id)}</div><p class="wrap">${x.name?h(x.id)+' ':''}${h(extra)}</p></div>${button(action,text,v,action==='remove'?'soft danger':'')}</div>`
}
function lookup(kind:string){
 const label=kind==='groups'?'群':kind==='members'?'成员':'好友'
 const online=data.service.online||[]
 const options=online.map((k:string)=>option(k,(data[k].nickname||data[k].alias)?name(k)+' · '+data[k].number:data[k].number,picked)).join('')
 return `<div class="stack">${online.length?`<label>从在线账号查找<select id="source">${options}</select></label>
 <div class="lookup"><input id="query" type="search" maxlength="50" placeholder="${label}名称或号码" autocomplete="off">${button('lookup','查找'+label,kind)}</div>
 <div id="matches"></div>`:''}
 <div class="lookup"><label>${kind==='groups'?'群号':'QQ 号'}<input id="identifier" inputmode="numeric" maxlength="12" value="${h(draft.input||'')}" autocomplete="off" placeholder="也可直接输入号码"></label>${button('manual',kind==='groups'?'下一步':kind==='friends'?'选择':'加入名单',kind)}</div></div>`
}
function editor(){
 const group=edit==='group', person=edit==='person'
 let result=`<section class="stack"><div class="row"><h2>${person?'私聊授权':'群聊授权'}</h2>${button('close','返回','','soft')}</div>`
 if(person){
  if(!draft.id) result+=lookup('friends')
  else result+=`<div class="box pad stack"><h3>${h(draft.name||'QQ 联系人')} · ${h(draft.id)}</h3><p>允许该联系人通过池内任一账号私聊 ${h(data.bots.find((b:Row)=>b.id===data.policy.bot)?.name)}。仅授权可信的人，Bot 会使用自身的工具权限。</p>${button('savePerson','确认授权','','primary')}</div>`
 }else if(group){
  if(!draft.id)result+=lookup('groups')
  else {
   const members=draft.members.map((m:Row)=>`<span class="chip">${h(m.name||m.id)}${m.name?' · '+h(m.id):''}${button('drop','移除',m.id,'soft')}</span>`).join('')
   const eligible=data.bots.some((b:Row)=>b.group&&b.id!==data.policy.bot)
   result+=`<div class="box pad stack"><h3>${h(draft.name||'QQ 群')} · ${h(draft.id)}</h3>
   <div class="session"><label>群专用 Bot<select id="groupBot">${bots(draft.bot,true)}</select></label>
    <label>群内会话<select id="groupMode">${option('per_user','按成员隔离',draft.mode)}${option('shared','群内共享',draft.mode)}</select></label></div>
   ${eligible?'':'<p class="warn">暂无可选的专用 Bot。请先在 Orca 创建低权限 Bot，再刷新列表。私人管家不用于群聊。</p>'}
   <div class="row"><small>仅响应名单内成员的 @ 消息</small>${button('bots','刷新列表','','soft')}</div>
   <label class="left"><input type="checkbox" id="reviewed" ${draft.checked?'checked':''}>我已确认此 Bot 仅有群聊所需权限</label>
   </div><h3>允许的成员 · ${draft.members.length}</h3>
   <div class="items">${members||'<p>尚未选择成员，暂不接收本群消息。</p>'}</div>
   ${lookup('members')}
   <div class="actions">${button('close','取消')}${button('saveGroup','保存群授权','','primary',!eligible)}</div>`
  }
 }
 return result+'</section>'
}
function permissions(){
 if(edit==='group'||edit==='person')return editor()
 const p=data.policy
 const requests=data.requests.map((x:Row,i:number)=>entry(x,'approve','审核',String(i),x.group?'群 '+x.group:'私聊')).join('')
 const people=p.contacts.map((x:Row)=>entry(x,'remove','撤销','u'+x.id)).join('')
 const groups=p.groups.map((x:Row)=>`<div class="line stack"><div class="row"><div class="text"><h3>${h(x.name||x.id)}</h3><p>${x.name?h(x.id)+' · ':''}${h(data.bots.find((b:Row)=>b.id===x.bot)?.name||'Bot 不可用')}</p></div>${button('group','编辑',x.id)}</div><div class="row"><small>${x.members.length} 位成员 · 仅 @ · ${x.mode==='shared'?'共享会话':'按成员隔离'}</small>${button('remove','撤销群授权','g'+x.id,'soft danger')}</div></div>`).join('')
 return `${prompt?`<div class="box pad stack"><p>确认撤销 ${h(prompt.slice(1))} 的${prompt[0]==='g'?'群聊':'私聊'}授权？历史会话会保留。</p><div class="actions">${button('close','取消')}${button('confirm','确认撤销',prompt,'danger')}</div></div>`:''}
 ${requests?`<h2>待审核 · ${data.requests.length}</h2><div class="box">${requests}</div><p>只保留最近一天的身份提示。授权前不会将消息交给 Bot。</p>`:''}
 <div class="block"><div class="row"><h2>私聊 · ${p.contacts.length+1}</h2>${button('person','＋ 授权联系人')}</div>
 <div class="box"><div class="line row"><div class="text"><h3>本人</h3><p>${h(data.owner)}</p></div>${status('已绑定','ok')}</div>${people}</div></div>
 <div class="block"><div class="row"><h2>群聊 · ${p.groups.length}</h2>${button('group','＋ 授权群')}</div>
 <div class="box">${groups||'<div class="empty"><h3>尚未授权群聊</h3><small>选择群、专用 Bot 和允许的成员即可。</small></div>'}</div><p>群聊与私聊分别授权。未在名单中的成员即使 @ 账号也不会触发 Bot。</p></div>`
}
function summary(){
 $('updated').textContent=time(Date.now())+' 更新'
 $('summary').textContent=data.installed?'个人 QQ · '+data.order.length+' 个账号':'Windows · 首次设置'
 $('health').textContent=data.installed?(data.service.online||[]).length+' / '+data.order.length+' 已核验':'本地模式'
 $('pending').textContent=data.requests?.length?'· '+data.requests.length:''
 document.querySelectorAll<HTMLElement>('nav button').forEach(b=>b.setAttribute('aria-pressed',String(page===b.dataset.v)))
}
tips.startup='启动项未登记，请检查当前用户的启动目录权限。'
const setupNotes:Record<string,string>={
 busyFiles:'文件暂被占用，安装尚未登记。请稍后重新检测，已下载的软件包会保留。',
 platform:'本版自动部署仅支持 Windows x64。',cli:'未检测到 Orca 桌面 CLI，请检查 Orca 的安装。',space:'可用空间不足，请至少预留 900 MB。',
 network:'无法下载 Python 或依赖。检查网络，或将离线依赖包解压到安装器的 packages 目录。',napNetwork:'无法连接社区归档。可把校验匹配的 NapCat.Shell.Windows.Node.zip 放入「下载」目录后重新检测。',
 integrity:'文件校验不通过。未启动此文件，请核对安装包来源。',extract:'组件解压或自检未通过，请核对 Windows 运行库和安装目录。',check:'本机服务自检未通过。已有资料已保留。',registered:'已有登记或配置不完整。为保护现有账号，已停止安装，请先修复已有服务。',locked:'另一个安装任务正在执行。请稍后重新检测。',gateway:'没有可用的本机网关端口。',process:'运行环境未通过检查。'}
function onboarding(){
 const s=data.setup||{},network=s.kind==='community',resume=s.kind==='resume'
 if(s.phase==='working')return `<div class="box pad stack"><div class="row"><h2>正在准备运行环境</h2><small>${s.percent}%</small></div>
 <progress max="100" value="${s.percent}"></progress><div>${h(s.step)}</div><p>安装完成后将自动进入账号管理。请保持 Orca 运行。</p></div>`
 if(s.phase==='error')return `<div class="box pad stack"><h2>暂时无法完成安装</h2><p>${h(setupNotes[s.reason]||'请检查可用空间、网络和文件权限。')}</p>${button('detect','重新检测')}</div>`
 const source:Row={community:'可从社区归档下载',archive:'已检测到校验匹配的本地包',program:'检测到匹配的本机程序',ready:'程序已就绪',resume:'继续上次安装'}
 return `<section class="block stack"><h2>首次设置</h2><div class="trail"><b>1　准备环境</b><span>2　扫码</span><span>3　绑定</span></div>
 <div class="box pad stack"><div class="row"><b>Orca 桌面版</b>${status('已检测','ok')}</div>
 <div class="row"><b>Python 3.12</b><small>插件独立运行</small></div>
 <div><div class="row"><b>NapCat</b><small>Windows x64 · 4.18.42</small></div><p>${h(source[s.kind]||'正在检查')}</p></div>
 ${network?'<div class="notice"><b>下载来源</b><p>官方发布页已清空。可选用 GitHub 社区归档 XingYunStar/NapCatQQ。安装前会核对固定 SHA-256，无法证明官方签名。</p><details><summary>校验与离线安装</summary><p class="wrap">77397ac38d66f46383e48f08f35d5f9d37ec575c22069f62d6c600e73b4521ed</p><p>也可把同版本的 NapCat.Shell.Windows.Node.zip 放在「下载」目录，再点重新检测。</p></details></div>':''}
 </div>${resume?'':'<label>管理员 QQ 号<input id="owner" inputmode="numeric" maxlength="12" autocomplete="off" placeholder="你用来发消息的 QQ 号"></label><p>默认只允许这个人私聊。接收消息的机器人账号在下一步添加，请使用不同的号码。</p>'}
 ${network?'<label class="left"><input type="checkbox" id="consent">允许下载并使用上述社区归档</label>':''}
 ${button('install',resume?'继续设置':network?'下载并安装 · 约 136 MB':'准备本机环境','','primary full')}
 ${button('detect','重新检测','','soft')}<p>仅写入当前用户目录。不会修改系统 Python、已有 QQ 登录或其他账号池。</p></section>`
}
function render(){
 summary()
 let html=''
 document.querySelector('nav')!.hidden=!data.installed
 if(!data.installed)html=onboarding()
 else if(page==='access') html=permissions()
 else html=accounts()+(data.order.length?bridge()+lifecycle():'')
 $('content').innerHTML=html
 if(scan&&$('qr')) $('qr').oncontextmenu=e=>e.preventDefault()
}
function buttonState(dirty:unknown){($('savePrefs') as HTMLButtonElement).disabled=!dirty}
function changed(){
 if(!$('apply'))return false
 const prefs=$('savePrefs')&&['auto','recover','desktop'].some(k=>field('pref-'+k).checked!==data.stability[k])
 if($('savePrefs'))buttonState(prefs)
 const diff=value('bot')!==data.policy.bot||value('mode')!==data.policy.mode
 $('apply').hidden=!diff
 $('modeText').textContent=value('mode')==='fresh'?'每条私聊新建会话，不继承上一条上下文。':'同一联系人延续对话，不同联系人各自独立。'
 return diff||!!prefs
}
function startEditor(kind:string,row:Row={}){
 close()
 edit=kind
 draft={mode:'per_user',members:[],bot:'',...structuredClone(row)}
 picked=data.service.online?.[0]||''
 render()
}
function take(kind:string,item:Row){
 if(kind==='groups'){
  const old=data.policy.groups.find((g:Row)=>g.id===item.id)
  draft=old?structuredClone(old):{...item,bot:'',members:[],mode:'per_user'}
 }else if(kind==='friends') draft=item
 else if(!draft.members.some((m:Row)=>m.id===item.id)) draft.members.push(item)
 list=[];render()
}
async function save(policy:Row){
 data=await request('access',{policy})
 close();render()
 notify(data.service.live?'设置已保存，桥接将在空闲时应用。':'已保存，启动桥接时生效。','ok')
}
function drawCode(){
 const row=data[scan], img=$('qr') as HTMLImageElement
 if(!img)return
 if(typeof data.png==='string' && /^[A-Za-z0-9+/]+=*$/.test(data.png)){
  const uri='data:image/png;base64,'+data.png
  if(img.getAttribute('src')!==uri) img.src=uri
  img.hidden=false
  $('qrNote').textContent='扫码后在手机上确认。请勿转发二维码。'
 }else{
  img.removeAttribute('src');img.hidden=true
  $('qrNote').textContent=loginInfo[row?.loginPhase]||'正在获取新的登录码…'
 }
 delete data.png
 const renew=document.querySelector<HTMLButtonElement>('#scan [data-op="retry"]')
 if(renew) renew.disabled=!row?.renew
}
async function sync(manual=false){
 const before=data, scanning=scan, dirty=!!before && changed()
 const next=await request(scan?'scan':'status',scan?{key:scan}:{})
 if(document.hidden||scanning!==scan)return
 data=next
 if(!next.installed||!before?.installed){
  if(!manual&&before&&JSON.stringify(before)===JSON.stringify(next)){summary();return}
  close();render();return
 }
 if(scan){
  const row=data[scan]
  if(!row||row.ws||row.conflict||row.marker==='login'||(!row.running&&Date.now()>waitUntil)||Date.now()>scanEnd){
   close();render();return
  }
  if(!$('qr')||before[scan]?.loginPhase!==row.loginPhase||before[scan]?.ui!==row.ui)render()
  drawCode();summary()
  return
 }
 if(!manual&&before&&(dirty||edit||prompt||document.activeElement?.matches('input,select'))){
  if(before.policy?.revision!==data.policy?.revision){close();render();notify('其他窗口已修改设置，请重新确认。');return}
  summary();return
 }
 if(manual) {close();notify()}
 if(!manual&&before&&JSON.stringify(before)===JSON.stringify(data))summary()
 else render()
}
async function act(op:string,v=''){
 if(locked){if(op!=='tick')queued=[op,v];return}
 locked=true
 try{
  if(op==='detect'||op==='install'){
   const owner=value('owner'),consent=!!field('consent')?.checked
   if(op==='install'){
    if(data.setup.kind!=='resume'&&!/^[1-9][0-9]{4,11}$/.test(owner))throw Error('invalid')
    if(data.setup.kind==='community'&&!consent){notify('请确认是否使用社区归档，或选择离线安装。','error');return}
   }
   data=await request(op,{owner,consent});notify();render();return
  }
  if(op==='refresh'||op==='tick'){await sync(op==='refresh');return}
  if(op==='page'||op==='close'){
   close();notify();if(op==='page') page=v
   render();return
  }
  if(op==='row'){
   const open=pageKey!==v
   close()
   if(open){edit='row';pageKey=v}
   render();return
  }
  if(['add','base','ports','askHalt'].includes(op)){
   close();edit=op==='askHalt'?'halt':op;pageKey=v;render()
   if($('number'))field('number').focus()
   return
  }
  if(op==='scan'||op==='retry'){
   close()
   if(op==='retry'){render();notify('正在刷新二维码…');await request(op,{key:v})}
   if(document.hidden)return
   notify();scan=v;scanEnd=Date.now()+300000;waitUntil=Date.now()+25000;render()
   await sync();$('scan')?.scrollIntoView({block:'nearest'});return
  }
  if(op==='label'){
   data=await request('label',{key:v,name:value('alias')})
   close();render();notify('备注已更新。','ok');return
  }
  if(op==='portsSave'){
   const adding=edit==='add'
   const ports=[Number(value('ws')),Number(value('ui'))]
   if(adding&&!/^[1-9][0-9]{4,11}$/.test(value('number')))throw Error('invalid')
   if(ports.some(n=>!Number.isInteger(n)||n<1024||n>65535))throw Error('range')
   if(ports[0]===ports[1])throw Error('ports')
   data=await request(edit,{key:pageKey,ports,revision:data.revision,number:value('number')})
   close()
   if(adding&&!document.hidden){scan=data.order.at(-1);scanEnd=Date.now()+300000;waitUntil=Date.now()+25000}
   render();notify(adding?'账号已添加，正在启动。':'端口设置已保存。','ok')
   return
  }
  if(['start','stop','launch','halt'].includes(op)){
   await request(op,{key:v})
   close()
   notify(op==='stop'||op==='halt'?'正在停止…':'正在启动…','ok')
   if(op==='launch'&&!document.hidden){scan=v;scanEnd=Date.now()+300000;waitUntil=Date.now()+25000}
   await new Promise(resolve=>setTimeout(resolve,850));await sync();if(!scan)render();return
  }
  if(op==='options'||op==='testAlert'){
   data=await request(op,{auto:field('pref-auto').checked,recover:field('pref-recover').checked,desktop:field('pref-desktop').checked})
   close();render();notify(op==='options'?'运行设置已保存。':'已请求发送桌面测试提醒。','ok');return
  }
  if(op==='bots'){data=await request(op);render();notify('已刷新本机 Bot 列表。','ok');return}
  const p=structuredClone(data.policy)
  if(op==='bind'){
   if(!value('bot'))throw Error('bot')
   p.bot=value('bot');p.mode=value('mode');await save(p);return
  }
  if(op==='group'||op==='person'){
   const old=p.groups.find((x:Row)=>x.id===v)
   startEditor(op,old||{});return
  }
  if(op==='approve'){
   const x=data.requests[Number(v)]
   if(x.group){
    const old=p.groups.find((g:Row)=>g.id===x.group)
    startEditor('group',old||{id:x.group})
    take('members',{id:x.id,name:x.name})
   }else startEditor('person',{id:x.id,name:x.name})
   return
  }
  if(op==='lookup'){
   picked=value('source')
   $('matches').textContent='正在查询…'
   list=(await request('lookup',{key:picked,kind:v,group:draft.id||'',query:value('query')})).choices
   $('matches').innerHTML=list.length?`<div class="box">${list.map((row,i)=>entry(row,'pick','选择',v+'-'+i)).join('')}</div>`:'<p>未找到匹配项，可直接输入号码。</p>'
   return
  }
  if(op==='pick'){const [kind,i]=v.split('-');take(kind,list[Number(i)]);return}
  if(op==='manual'){
   const id=value('identifier')
   if(!/^[1-9][0-9]{4,11}$/.test(id))throw Error('invalid')
   take(v,{id,name:''});return
  }
  if(op==='drop'){draft.members=draft.members.filter((m:Row)=>m.id!==v);render();return}
  if(op==='savePerson'){p.contacts.push({id:draft.id,name:draft.name});await save(p);return}
  if(op==='saveGroup'){
   if(!draft.bot||!draft.checked)throw Error('groupBot')
   if(!draft.members.length)throw Error('member')
   p.groups=p.groups.filter((g:Row)=>g.id!==draft.id)
   p.groups.push({id:draft.id,name:draft.name||'',mode:draft.mode,bot:draft.bot,members:draft.members})
   await save(p);return
  }
  if(op==='remove'){prompt=v;render();return}
  if(op==='confirm'){
   if(v!==prompt)return
   const key=v[0]==='g'?'groups':'contacts'
   p[key]=p[key].filter((x:Row)=>x.id!==v.slice(1))
   await save(p)
  }
 }catch(e){
  if($('matches'))$('matches').textContent=''
  const reason=e instanceof Error?e.message:''
  if(reason!=='pending')notify(tips[reason]||'操作未完成，请刷新后检查状态。','error')
  if(scan){close();if(data)render()}
 }finally{
  locked=false
  if(queued){const [a,b]=queued;queued=undefined;void act(a,b)}
 }
}
document.addEventListener('click',e=>{
 const b=(e.target as Element).closest<HTMLButtonElement>('button[data-op]')
 if(b&&!b.disabled)void act(b.dataset.op!,b.dataset.v)
})
document.addEventListener('change',e=>{
 const id=(e.target as Element).id
 if(id==='mode'||id==='bot'||id.startsWith('pref-'))changed()
 if(id==='groupBot'){draft.bot=value(id);draft.checked=false;field('reviewed').checked=false}
 if(id==='groupMode')draft.mode=value(id)
 if(id==='reviewed')draft.checked=field(id).checked
 if(id==='source'){picked=value(id);list=[];$('matches').textContent=''}
})
function hide(){queued=undefined;close();if(data)render()}
document.addEventListener('visibilitychange',()=>{if(document.hidden)hide();else void act('refresh')})
window.addEventListener('pagehide',hide)
void act('refresh')
setInterval(()=>{if(!document.hidden)void act('tick')},3800)
}
