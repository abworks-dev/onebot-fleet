import {Setup,dataDir} from './install.ts'
import {readFile,readdir,rename,unlink} from 'node:fs/promises'
import {join} from 'node:path'

const words:Record<string,string>={"login":"登录已失效，请在面板内扫码。","conflict":"端口或账号池被占用，已暂停自动接管。","stopped":"服务停止，请检查账号状态。","waiting":"客户端启动后尚未上线。","offline":"连接中断，正在尝试恢复。","held":"账号或投递保护生效，请核对状态。","stalled":"服务心跳异常，保留原进程以避免重复连接。","delivery":"投递未确认，请先核对，避免重复发送。","exhausted":"已连续尝试三次，暂停自动重启。","restored":"连接已恢复。","test":"桌面提醒测试成功。"}
let timer:ReturnType<typeof setInterval>|undefined
let draining=false

async function consume(orca:OrcaWorkerApi){
  if(draining||!orca.host.has('notifications.show'))return
  draining=true
  const home=join(dataDir,'control')
  try{
    const items=await readdir(join(home,'signals')).catch(()=>[] as string[])
    if(!items.length)return
    const prefs=JSON.parse(await readFile(join(home,'options.json'),'utf8'))
    if(!prefs.desktop)return
    for(const item of items.filter(n=>/^[a-f0-9]{32}\.json$/.test(n))){
      const file=join(home,'signals',item),claimed=file+'.orca'
      try{await rename(file,claimed)}catch{continue}
      try{
        const row=JSON.parse(await readFile(claimed,'utf8'))
        if(!Object.hasOwn(words,row.code)||!Number.isInteger(row.port)||Math.abs(Date.now()/1000-row.at)>150){
          await unlink(claimed);continue
        }
        await orca.host.call('notifications.show',{title:'OneBot Fleet · '+row.port,body:words[row.code]})
        await unlink(claimed).catch(()=>{})
      }catch{await rename(claimed,file).catch(()=>{})}
    }
  }finally{draining=false}
}

export function deactivate(){if(timer)clearInterval(timer)}

const allowed=new Set(['status','install','detect','start','stop','add','base','ports','scan','retry','launch','halt','bots','access','lookup','label','options','testAlert'])

export default function activate(orca:OrcaWorkerApi) {
  const setup=new Setup(dataDir)
  const check=()=>consume(orca).catch(()=>{})
  timer=setInterval(check,3000)
  void check()
  void setup.registered().then(async host=>{
    if(host?.build===setup.release)await setup.control(host,{action:'watch'})
  }).catch(()=>{})
  let busy=false
  orca.panels.handle('personal.control',async(input:unknown)=>{
    if(!input||typeof input!=='object'||!('action' in input)||typeof input.action!=='string'||!allowed.has(input.action))
      return {ok:false,reason:'invalid'}
    if(busy)return {ok:false,reason:'pending'}
    if(Buffer.byteLength(JSON.stringify(input))>131072)return {ok:false,reason:'limit'}
    busy=true
    try{
      const host=await setup.registered()
      if(!host)return await setup.action(input)
      if(input.action==='install'||input.action==='detect')return {ok:false,reason:'changed'}
      return await setup.control(host,input)
    }catch(e){
      const reason=e instanceof Error?e.message:''
      if(input.action==='status'&&reason==='registered')
        return {ok:true,data:{installed:false,setup:{phase:'error',reason},order:[],service:{}}}
      return {ok:false,reason:['consent','setup','invalid','registered'].includes(reason)?reason:'host'}
    }finally{busy=false}
  })
}
