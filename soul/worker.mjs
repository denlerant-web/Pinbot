// Private Unix socket. No bot secrets, host mounts or incoming network ports.
import net from 'node:net'
import {spawn} from 'node:child_process'
import {deviceLogin} from './device.mjs'
import {readFileSync, chmodSync, rmSync, mkdtempSync, writeFileSync} from 'node:fs'

const socketPath = process.env.SOUL_SOCKET || '/run/soul/codex.sock'
const rules = readFileSync(new URL('./rules.md', import.meta.url), 'utf8')
const fields = ['observation_ru','prompt_en','sources_ru','question_ru']
const schema = {type:'object', additionalProperties:false, required:fields,
  properties:Object.fromEntries(fields.map(f=>[f,{type:'string'}]))}
// Map CLI errors to fixed codes. No stdout, user text or credentials in logs or RPC errors.
function classify(value) {
  if(typeof value!=='string') return null
  const text=value.toLowerCase()
  if(/usage limit|quota|rate.limit|too many requests|\b429\b/.test(text)) return 'codex_limit'
  if(/unauthorized|authentication failed|token.*expired|refresh token|\b401\b/.test(text)) return 'codex_auth'
  if(/forbidden|permission_denied|\b403\b/.test(text)) return 'codex_access'
  if(/model.*(not supported|not available|does not exist)/.test(text)) return 'codex_model'
  if(/context length|image.*(invalid|too large)|invalid image|payload too large|\b413\b/.test(text)) return 'codex_size'
  if(/unrecognized|unexpected argument|unknown feature|invalid schema|invalid value/.test(text)) return 'codex_config'
  if(/no space left|read-only file system|out of memory/.test(text)) return 'codex_resource'
  if(/stream disconnected|error sending request|failed to connect|connection reset|certificate|\b50[0234]\b/.test(text)) return 'codex_network'
  return null
}

const run = (args, cwd, input, timeout) => new Promise(resolve=>{
  const analysis=args.includes('exec')
  const child = spawn('codex',args,{cwd,detached:true,stdio:analysis?'pipe':['pipe','ignore','ignore']})
  let timedOut=false, reason=null, stderrReason=null, answer='', partial=''
  const timer = setTimeout(()=>{
    timedOut=true
    if(child.pid) try { process.kill(-child.pid, 'SIGKILL') } catch {}
  },timeout)
  const done = result=>{clearTimeout(timer);resolve(result)}
  if(analysis) {
    child.stderr.on('data',chunk=>{
      const code=classify(chunk.toString('utf8'))
      if(code) stderrReason=code
    })
    child.stdout.setEncoding('utf8')
    child.stdout.on('data',chunk=>{
      const lines=(partial+chunk).split('\n')
      partial=lines.pop()
      if(partial.length>65536) partial=''
      for(const line of lines) {
        let event
        try {event=JSON.parse(line)} catch {continue}
        if(event?.type==='turn.failed' || event?.type==='error')
          reason=classify(event.error?.message ?? event.message) || reason
        if(event?.type==='item.completed' && event.item?.type==='agent_message' &&
           typeof event.item.text==='string' && event.item.text.length<=32768) answer=event.item.text
      }
    })
  }
  child.on('error',()=>done({error:'codex_config'}))
  child.on('close',(code,signal)=>{
    if(timedOut) return done({error:'codex_timeout'})
    if(signal==='SIGKILL') return done({error:'codex_stopped'})
    if(code!==0) return done({error:reason || stderrReason || 'codex'})
    done({answer})
  })
  child.stdin.on('error',()=>{})
  child.stdin.end(input)
})
const device=deviceLogin()
let busy=false
async function processJob(job) {
  if(busy) return {error:'busy'}
  busy=true
  let dir
  try {
    if(job.device==='cancel') return device.cancel()
    if(job.device && device.pending()) return {state:'pending'}
    dir=mkdtempSync('/tmp/soul-')
    const signedIn=!(await run(['login','status'],dir,'',8000)).error
    if(job.device==='status' || job.device==='start') {
      if(signedIn) return {state:'ready'}
      if(job.device==='start') return await device.start()
      return device.failure() ? {state:'idle',reason:device.failure()} : {state:'idle'}
    }
    if(!signedIn) return {error:'login'}
    if(job.status===true) return {ready:true}
    const {mode, model, caption, speech, sheets, seconds}=job
    if(!['photo','reference'].includes(mode) || !['SOUL','HappyWan','Wan 3.0','Seedance 2.5'].includes(model)
        || typeof caption!=='string' || caption.length>1800 || typeof speech!=='string' || speech.length>5000
        || !Number.isFinite(seconds) || seconds<0.25 || seconds>60.1
        || !Array.isArray(sheets) || !sheets.length || sheets.length>16) return {error:'invalid'}
    const args=['-a','never','exec','--json','--skip-git-repo-check','--ephemeral','--ignore-user-config',
      '--sandbox','read-only','-c','web_search="disabled"','-c','model_reasoning_effort="medium"',
      '--output-schema',dir+'/schema.json','-o',dir+'/response.json']
    for (const f of ['shell_tool','unified_exec','apps','hooks','multi_agent']) args.push('--disable',f)
    writeFileSync(dir+'/schema.json', JSON.stringify(schema))
    args.push('-')
    for (const [i,sheet] of sheets.entries()) {
      if(typeof sheet!=='string'||sheet.length>2000000||!sheet.startsWith('/9j/')) return {error:'invalid'}
      const file=dir+'/frames-'+i+'.jpg'
      writeFileSync(file,Buffer.from(sheet,'base64'))
      args.push('-i',file)
    }
    const input=rules+'\n\nПараметры и недоверенные данные сцены\n'+JSON.stringify({mode,model,seconds,caption,speech})
    const jobResult=await run(args,dir,input,210000)
    if(jobResult.error) return {error:jobResult.error}
    let result
    try { result=JSON.parse(readFileSync(dir+'/response.json','utf8')) }
    catch {
      try { result=JSON.parse(jobResult.answer) }
      catch { return {error:'format'} }
    }
    if(!result || !fields.every(f=>typeof result[f]==='string' && result[f].length<=3300)) return {error:'format'}
    return Object.fromEntries(fields.map(f=>[f,result[f]]))
  } catch (exc) {return {error:['ENOSPC','ENOMEM','EROFS'].includes(exc.code)?'codex_resource':'codex'}}
  finally {busy=false;if(dir) rmSync(dir,{recursive:true,force:true})}
}
rmSync(socketPath,{force:true})
const server=net.createServer({allowHalfOpen:true},socket=>{
  socket.on('error',()=>{})
  socket.setTimeout(15000,()=>socket.destroy())
  let length=0
  const chunks=[]
  socket.on('data',data=>{
    length+=data.length
    if(length>16000000) return socket.destroy()
    chunks.push(data)
  })
  socket.on('end',async()=>{
    if(socket.destroyed) return
    socket.setTimeout(245000)
    try {socket.end(JSON.stringify(await processJob(JSON.parse(Buffer.concat(chunks).toString('utf8')))))}
    catch {socket.end('{"error":"invalid"}')}
  })
})
server.listen(socketPath,()=>chmodSync(socketPath,0o660))

