import assert from 'node:assert/strict'
import {join,resolve} from 'node:path'
import {mkdtemp,readFile,writeFile,mkdir} from 'node:fs/promises'
import {Setup,nap} from '../../orca_plugin_onebot_fleet/src/install.ts'

const top=resolve(process.argv[2])
const root=await mkdtemp(join(top,'recovery-'))
const wrong=new Setup(root)
await mkdir(join(root,'orca'))
const invalid=join(root,'orca','host.json')
await writeFile(invalid,JSON.stringify({version:0}))
await assert.rejects(()=>wrong.registered(),/registered/)
assert.deepEqual(JSON.parse(await readFile(invalid,'utf8')),{version:0})

const second=new Setup(await mkdtemp(join(top,'protected-')))
await mkdir(second.directory)
await writeFile(join(second.directory,'pool.json'),'{}')
const existing=await second.status()
assert.equal(existing.data.setup.reason,'registered')
assert.equal(await readFile(join(second.directory,'pool.json'),'utf8'),'{}')

const fresh=new Setup(await mkdtemp(join(top,'consent-')))
await fresh.detect()
fresh.source={kind:'community',base:join(fresh.root,'release')}
await assert.rejects(()=>fresh.action({action:'install',owner:'20001',consent:false}),/consent/)
await assert.rejects(()=>fresh.action({action:'install',owner:'',consent:true}),/invalid/)
assert.equal(await fresh.registered(),null)
const fixture=join(top,'small-invalid.zip')
await writeFile(fixture,'invalid')
const isolated=new Setup(top)
const host=await isolated.registered()
const base=resolve(host.controller,'../..')
await assert.rejects(()=>isolated.provision(base,'napcat',{archive:fixture,sha256:nap.sha256}),/extract/)
console.log('PASS protected registration, preserved data, explicit source consent, admin validation, bad archive rejection')
