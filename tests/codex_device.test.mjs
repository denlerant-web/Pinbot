import test from 'node:test'
import assert from 'node:assert/strict'
import {PassThrough} from 'node:stream'
import {EventEmitter} from 'node:events'
import {setTimeout as wait} from 'node:timers/promises'
import {deviceLogin,DEVICE_URL} from '../soul/device.mjs'

function mock(overrides={}, ttl=10000){
  const child=Object.assign(new EventEmitter(),{stdin:new PassThrough(),stdout:new PassThrough()})
  const requests=[]
  const reply=message=>setImmediate(()=>child.stdout.write(JSON.stringify(message)+'\n'))
  child.stdin.on('data',data=>{
    const msg=JSON.parse(data)
    requests.push(msg)
    if(msg.id===1) reply({id:1,result:{}})
    if(msg.id===2) reply({id:2,result:{type:'chatgptDeviceCode',verificationUrl:DEVICE_URL,
      userCode:'TEST-ONLY',loginId:'job-1',...overrides}})
  })
  return {login:deviceLogin(()=>child,500,ttl),child,requests,reply}
}

test('device grant only, no code replay, matching completion',async()=>{
  const {login,requests,reply}=mock()
  assert.deepEqual(await login.start(),{state:'pending',code:'TEST-ONLY'})
  assert.deepEqual(await login.start(),{state:'pending'})
  assert.deepEqual(requests.map(r=>r.method),['initialize','initialized','account/login/start'])
  assert.deepEqual(requests[2].params,{type:'chatgptDeviceCode'})
  reply({method:'account/login/completed',params:{loginId:'different',success:true}})
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(login.pending(),true)
  reply({method:'account/login/completed',params:{loginId:'job-1',success:true}})
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(login.pending(),false)
})
test('untrusted destinations and unexpected codes are never forwarded',async()=>{
  for(const item of [{verificationUrl:DEVICE_URL+'.example'},{userCode:'123!??'},{type:'apiKey'}]){
    const {login}=mock(item)
    assert.deepEqual(await login.start(),{state:'unavailable',reason:'protocol'})
    assert.equal(login.pending(),false)
  }
})
test('cancel and expiry discard pending state',async()=>{
  const {login,child}=mock()
  await login.start()
  assert.deepEqual(login.cancel(),{state:'idle'})
  assert.equal(child.stdin.destroyed,true)
  assert.equal(login.pending(),false)
  const {login:short}=mock({},10)
  await short.start()
  await wait(35)
  assert.equal(short.pending(),false)
})
test('missing CLI or malformed response closes the session',async()=>{
  for(const action of ['error','bad']){
    const {child,login}=mock()
    const result=login.start()
    if(action==='error') child.emit('error',new Error('unavailable'))
    else child.stdout.write('unexpected\n')
    assert.deepEqual(await result,{state:'unavailable',reason:action==='error'?'client':'protocol'})
    assert.equal(login.pending(),false)
  }
})


test('retain safe reasons only, without returning provider details',async()=>{
  for(const [msg,reason] of [
    ['failed to request device code: device code request failed with status 403 Forbidden','http_403'],
    ['device code request failed with status 429 Too Many Requests','http_429'],
    ['device code login is not enabled for this Codex server','disabled'],
    ['failed to request device code: error sending request for url','network'],
    ['certificate verify failed','tls'],['unknown','request']
  ]){
    const {child,login}=mock()
    const result=login.start()
    child.stdout.write(JSON.stringify({id:2,error:{message:msg+' private info'}})+'\n')
    assert.deepEqual(await result,{state:'unavailable',reason})
    assert.equal(login.failure(),reason)
    login.cancel()
    assert.equal(login.failure(),null)
  }
})

