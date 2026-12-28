import {Setup} from '../../orca_plugin_onebot_fleet/src/install.ts'
import {join,resolve} from 'node:path'
import {strict as assert} from 'node:assert'
import {readFile,stat} from 'node:fs/promises'
const root=resolve(process.argv[2])
if(!root || root===resolve(process.env.LOCALAPPDATA,'OneBotFleet'))throw Error('Pass an isolated directory')
const setup=new Setup(root)
assert(!await setup.registered())
const state=await setup.status()
console.log('Detected',state.data.setup)
assert.equal(state.data.setup.phase,'ready')
if(state.data.setup.kind==='community'){
 await assert.rejects(()=>setup.action({action:'install',owner:'20001'}),/consent/)
}
await setup.action({action:'install',owner:'20001',consent:true})
await setup.job
console.log('Installer',setup.state)
const registration=await setup.registered()
assert(registration)
const status=await setup.control(registration,{action:'status'})
assert(status.ok)
const d=status.data
assert.equal(d.order.length,0)
assert.equal(d.owner,'20001')
assert.equal(d.policy.bot,'')
assert.deepEqual(d.policy.groups,[])
assert.deepEqual(d.policy.contacts,[])
assert(d.canAdd)
assert(d.ledgers)
assert.equal(d.base[0],3001)
assert.equal(d.base[1],6099)
console.log('PASS clean profile, zero inherited accounts/grants, gateway',d.gatewayPort,'recommended',d.nextPair,'targets',d.bots.length)
const other=new Setup(root)
assert.deepEqual(registration,await other.registered())
console.log('PASS existing application registration preserved')
