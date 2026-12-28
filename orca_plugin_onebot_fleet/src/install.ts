import {createHash,randomUUID} from 'node:crypto'
import {createReadStream} from 'node:fs'
import {access,mkdir,readFile,stat,writeFile,rename,unlink,open,statfs,link} from 'node:fs/promises'
import {execFile} from 'node:child_process'
import {dirname,basename,isAbsolute,join,resolve} from 'node:path'
import {homedir} from 'node:os'
import {createServer} from 'node:net'
import {runtime64,installer64,wheels,buildId} from './payload.ts'

export const dataDir=join(process.env.LOCALAPPDATA||join(homedir(),'AppData','Local'),'OneBotFleet')
const embedded={file:'python-3.12.10-embed-amd64.zip',url:'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip',size:11133606,sha256:'4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'}
export const nap={file:'NapCat.Shell.Windows.Node.zip',url:'https://github.com/XingYunStar/NapCatQQ/releases/download/v4.18.42/NapCat.Shell.Windows.Node.zip',size:124162399,sha256:'77397ac38d66f46383e48f08f35d5f9d37ec575c22069f62d6c600e73b4521ed'}
const coreFiles={"node.exe":"7447c4ece014aa41fb2ff866c993c708e5a8213a00913cc2ac5049ea3ffc230d","index.js":"5de31bef6cc1b48cef0229a8b22b32b3211e41253c3e75a9547e996becf9b388","napcat/napcat.mjs":"7967149b1c4f3d30e0506c842f84b7b925c2d361e3c9c75ebf0d4ff24dbdedaa","wrapper.node":"a1e59891e743c271d641ee011f47aa887d9f7dfae6b3bb9292a03af759dec203","QQNT.dll":"2f9ae01c30fa624535439cab9ccc2ba56d95e5f2ec85e6182789cb3c9089f3b7"}
const sys=join(process.env.SystemRoot||'C:/Windows','System32')
type Item={file:string,url:string,size:number,sha256:string}
type RecordData=Record<string,any>
const exists=async(file:string)=>access(file).then(()=>true,()=>false)
const fail=(code:string):never=>{throw Error(code)}
const delay=(ms:number)=>new Promise(resolve=>setTimeout(resolve,ms))
const failure=(e:unknown)=>e instanceof Error&&/^[a-zA-Z]{1,30}$/.test(e.message)?e.message:'process'
async function publish(source:string,dest:string){
  for(const ms of [0,60,150,320,500,900,1400,2400,3400]){
    if(ms) await delay(ms)
    if(await exists(dest))fail('registered')
    try{await rename(source,dest);return}
    catch(e:any){if(!['EPERM','EBUSY','EACCES'].includes(e.code))throw e}
  }
  fail('busyFiles')
}
async function setupLock(path:string){
  const nonce=randomUUID()
  const create=async()=>{
    await writeOnce(path,{pid:process.pid,nonce})
    return async()=>{
      const row=await read(path).catch(()=>null)
      if(row?.nonce===nonce)await unlink(path).catch(()=>{})
    }
  }
  try{return await create()}catch(e:any){
    if(e.code!=='EEXIST')throw e
    const owner=await read(path).catch(()=>null)
    if(!Number.isSafeInteger(owner?.pid)||owner.pid<1||typeof owner.nonce!=='string')fail('locked')
    // A zero signal only checks for process existence. An active worker always wins.
    try{process.kill(owner.pid,0);fail('locked')}catch(err:any){if(err.code!=='ESRCH')fail('locked')}
    const stale=path+'.abandoned-'+owner.nonce
    if(!/^[0-9a-f-]{36}$/.test(owner.nonce))fail('locked')
    if((await read(path)).nonce!==owner.nonce)fail('locked')
    await rename(path,stale)
    return create()
  }
}
const local=(s:string)=>typeof s==='string'&&isAbsolute(s)&&/^[A-Za-z]:[\\/]/.test(s)
const read=async(path:string)=>JSON.parse(await readFile(path,'utf8'))
const writeOnce=async(path:string,obj:any)=>{
  const tmp=path+'.'+randomUUID()+'.tmp'
  await mkdir(dirname(path),{recursive:true})
  await writeFile(tmp,JSON.stringify(obj),{flag:'wx'})
  try{await link(tmp,path)}finally{await unlink(tmp).catch(()=>{})}
}
async function digest(path:string){
  const hash=createHash('sha256')
  for await(const chunk of createReadStream(path))hash.update(chunk)
  return hash.digest('hex')
}
async function valid(path:string,x:Item){
  return await exists(path)&&(await stat(path)).size===x.size&&await digest(path)===x.sha256
}
async function matches(path:string){
  for(const [key,expected] of Object.entries(coreFiles)){
    const p=join(path,key)
    if(!await exists(p)||await digest(p)!==expected)return false
  }
  return true
}
function run(file:string,args:string[],env:NodeJS.ProcessEnv,input:RecordData={},timeout=25000){
  return new Promise<string>((resolve,reject)=>{
    const child=execFile(file,args,{windowsHide:true,timeout,env,maxBuffer:2097152,encoding:'utf8'},
        (err,out)=>err?reject(Error('process')):resolve(out))
    child.stdin?.on('error',()=>{})
    child.stdin?.end(JSON.stringify(input))
  })
}
async function port(){
  for(let p=18792;p<=18991;p++){
    const free=await new Promise<boolean>(done=>{
      const s=createServer()
      s.on('error',()=>done(false))
      s.listen({port:p,host:'127.0.0.1',exclusive:true},()=>s.close(()=>done(true)))
    })
    if(free)return p
  }
  return fail('gateway')
}
async function cli(){
  const candidates=[process.env.ORCA_CLI_COMMAND,
    join(dirname(process.execPath),'resources','bin','orca.exe'),
    join(process.resourcesPath||dirname(process.execPath),'bin','orca.exe'),
    join(process.env.LOCALAPPDATA||'','Programs','orca','resources','bin','orca.exe')]
  for(const path of candidates)if(path&&local(path)&&basename(path).toLowerCase()==='orca.exe'&&await exists(path))return path
  return ''
}

export class Setup {
  readonly release=buildId
  root:string
  directory:string
  registration:string
  state:RecordData={phase:'check',step:'正在检测运行环境',percent:0}
  source:RecordData|null=null
  scan:Promise<any>|null=null
  job:Promise<void>|null=null
  constructor(root=dataDir){
    this.root=resolve(root)
    this.directory=join(this.root,'control')
    this.registration=join(this.root,'orca','host.json')
  }
  env(){return {...process.env,ONEBOT_FLEET_DATA:this.directory}}
  async registered(){
    if(!await exists(this.registration))return null
    const row=await read(this.registration)
    if(row.version!==1||!local(row.python)||!local(row.controller)||basename(row.python)!=='python.exe'||basename(row.controller)!=='desktop.py')fail('registered')
    if(!await exists(row.python)||!await exists(row.controller))fail('registered')
    return row
  }
  async control(profile:RecordData,input:RecordData){
    const out=await run(profile.python,['-I','-B',profile.controller,'panel'],this.env(),input,25000)
    return JSON.parse(out)
  }
  async inspect(){
    const supported=process.platform==='win32'&&process.arch==='x64'
    if(!supported)fail('platform')
    const orca=await cli()
    if(!orca)fail('cli')
    const info=await statfs(dirname(this.root))
    if(info.bsize*info.bavail<900*1024**2)fail('space')
    const final=join(this.root,'versions',buildId)
    const config=join(this.directory,'pool.json')
    if(await exists(config)){
      const pool=await read(config)
      const base=dirname(dirname(pool.guard||''))
      if(!pool.standalone||base!==final||!await exists(join(final,'ready.json')))fail('registered')
      return {orca,kind:'resume',base:final}
    }
    if(await exists(join(final,'ready.json')))return {orca,kind:'ready',base:final}
    for(const z of [join(this.root,'packages',nap.file),join(homedir(),'Downloads',nap.file)]){
      if(await valid(z,nap))return {orca,kind:'archive',zip:z,base:final}
    }
    for(const base of [join(process.env.LOCALAPPDATA||'','NapCat'),join(homedir(),'Downloads','NapCat.Shell.Windows.Node'),join(homedir(),'NapCat')]){
      if(local(base)&&await matches(base))return {orca,kind:'program',program:base,base:final}
    }
    return {orca,kind:'community',base:final}
  }
  progress(step:string,percent:number){this.state={phase:'working',step,percent,kind:this.source?.kind}}
  async detect(){
    if(!this.scan)this.scan=this.inspect().then(result=>{
      this.source=result
      this.state={phase:'ready',kind:result.kind,percent:0}
    }).catch((e)=>{this.state={phase:'error',reason:failure(e),percent:0}})
    await this.scan
  }
  async status(){
    if(!this.job)await this.detect()
    return {ok:true,data:{installed:false,setup:this.state,order:[],service:{}}}
  }
  async action(input:RecordData){
    if(input.action==='status'||input.action==='detect'){
      if(input.action==='detect'&&!this.job){this.scan=null;this.source=null}
      return this.status()
    }
    if(input.action!=='install')fail('setup')
    await this.detect()
    if(!this.source||this.job||this.state.phase==='error')fail('setup')
    if(this.source.kind==='community'&&input.consent!==true)fail('consent')
    if(this.source.kind!=='resume'&&(typeof input.owner!=='string'||!/^[1-9][0-9]{4,11}$/.test(input.owner)))fail('invalid')
    this.progress('正在检查安装目录',2)
    this.job=this.install(this.source,input.owner).catch((e)=>{
      this.state={phase:'error',reason:failure(e),percent:0}
    }).finally(()=>{this.job=null})
    return this.status()
  }
  async acquire(x:Item){
    const cache=join(this.root,'packages')
    await mkdir(cache,{recursive:true})
    const file=join(cache,x.file)
    if(await exists(file)){
      if(await valid(file,x))return file
      await rename(file,file+'.invalid-'+randomUUID())
    }
    const tmp=file+'.'+randomUUID()+'.part'
    try{
      await run(join(sys,'curl.exe'),['--disable','--fail','--silent','--location','--max-redirs','6',
        '--proto','=https','--proto-redir','=https','--connect-timeout','18','--max-time','210',
        '--max-filesize',String(x.size),'--retry','2','--output',tmp,x.url],this.env(),{},260000)
        .catch(()=>fail(x===nap?'napNetwork':'network'))
      if(!await valid(tmp,x))fail('integrity')
      await rename(tmp,file)
      return file
    }finally{await unlink(tmp).catch(()=>{})}
  }
  async provision(base:string,op:string,other:RecordData={}){
    const result=await run(join(base,'python','python.exe'),['-I','-B',join(base,'provision.py')],
                          this.env(),{op,...other},150000).catch(()=>fail('extract'))
    const row=JSON.parse(result)
    if(!row.ok)fail('extract')
    return row.result
  }
  async stage(source:RecordData){
    const tmp=join(this.root,'versions','staging-'+randomUUID())
    const python=join(tmp,'python')
    await mkdir(python,{recursive:true})
    this.progress('正在准备独立 Python',8)
    const zip=await this.acquire(embedded)
    await run(join(sys,'tar.exe'),['-xf',zip,'-C',python],this.env(),{},60000).catch(()=>fail('extract'))
    for(const [i,packageInfo] of wheels.entries()){
      this.progress('正在校验运行依赖 '+(i+1)+' / '+wheels.length,15+i*2)
      await this.acquire(packageInfo)
    }
    this.progress('正在部署 OneBot Fleet',38)
    await writeFile(join(tmp,'runtime.zip'),Buffer.from(runtime64,'base64'),{flag:'wx'})
    await writeFile(join(tmp,'provision.py'),Buffer.from(installer64,'base64'),{flag:'wx'})
    await this.provision(tmp,'payload',{wheels,cache:join(this.root,'packages')})
    await this.provision(tmp,'check')
    let program=source.program
    if(!program){
      this.progress(source.zip?'正在校验离线包':'正在下载 NapCat 4.18.42',48)
      const archive=source.zip||await this.acquire(nap)
      this.progress('正在校验并解压 NapCat',75)
      const relative=await this.provision(tmp,'napcat',{archive,sha256:nap.sha256})
      if(!await matches(join(tmp,relative)))fail('integrity')
      program=join(source.base,relative)
    }
    this.progress('正在核对组件',88)
    await writeOnce(join(tmp,'ready.json'),{buildId,program})
    await publish(tmp,source.base)
  }
  async install(source:RecordData,owner:string){
    await mkdir(this.root,{recursive:true})
    const lock=join(this.root,'setup.lock')
    const release=await setupLock(lock)
    try{
      if(await exists(this.registration))fail('registered')
      if(source.kind!=='resume'&&source.kind!=='ready')await this.stage(source)
      const base=source.base
      const ready=await read(join(base,'ready.json'))
      if(ready.buildId!==buildId||!await matches(ready.program))fail('integrity')
      this.progress('正在创建账号池并检测 Bot',93)
      const pool=join(this.directory,'pool.json')
      const gateway=await port()
      if(source.kind!=='resume'){
        await writeOnce(pool,{version:1,standalone:true,base:[3001,6099],owner,
          logical:'onebot-fleet',ledger:join(this.directory,'state.sqlite3'),program:ready.program,
          guard:join(base,'runtime','local-bind.cjs'),gateway,reserved:[gateway],pool:[],orca:source.orca})
      }
      const profile={version:1,python:join(base,'python','python.exe'),
                     controller:join(base,'runtime','desktop.py'),build:buildId}
      const status=await this.control(profile,{action:'status'})
      if(!status.ok||status.data.owner==null||!status.data.installed)fail('check')
      await this.control(profile,{action:'bots'}).catch(()=>{})
      await writeOnce(this.registration,profile)
      this.progress('准备完成',100)
    }finally{
      await release()
    }
  }
}
