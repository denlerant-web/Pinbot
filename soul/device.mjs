// Private stdio only. The official Codex client owns the credentials.
// Hand the one-time code to the initiating request only, never to a status poll.
import {spawn} from 'node:child_process'
import {createInterface} from 'node:readline'

export const DEVICE_URL = 'https://auth.openai.com/codex/device'

// Never expose raw CLI errors, protocol payloads or credentials to diagnostics.
function classify(message) {
  const text=typeof message==='string' ? message.toLowerCase() : ''
  const status=text.match(/device code request failed with status ([45]\d\d)\b/)
  if(status) return 'http_'+status[1]
  if(text.includes('device code login is not enabled')) return 'disabled'
  if(text.includes('certificate')) return 'tls'
  if(text.includes('timed out')) return 'timeout'
  if(text.includes('error sending request') || text.includes('connection refused')) return 'network'
  return 'request'
}

function openClient() {
  return spawn('codex', ['app-server', '--listen', 'stdio://'], {
    cwd:'/tmp', detached:true, stdio:['pipe','pipe','ignore']
  })
}

export function deviceLogin(launch=openClient, startupMs=20000, ttlMs=600000) {
  let active=null, failure=null
  return {
    pending:()=>active !== null,
    failure:()=>failure,
    cancel() {
      if(active) active.stop(null)
      failure=null
      return {state:'idle'}
    },
    async start() {
      if(active) return {state:'pending'}
      failure=null
      const child=launch()
      const lines=createInterface({input:child.stdout})
      return new Promise(resolve=>{
        let loginId=null, initialized=false, closed=false
        let timer=setTimeout(()=>stop('timeout'), startupMs)
        const session={stop}
        active=session
        function stop(reason='protocol') {
          if(closed) return
          closed=true
          failure=reason
          clearTimeout(timer)
          lines.close()
          if(active===session) active=null
          child.stdin.destroy()
          if(child.pid && child.exitCode==null && child.signalCode==null) {
            try { process.kill(-child.pid,'SIGKILL') } catch {}
          }
          resolve({state:'unavailable',reason})
        }
        function send(msg) { child.stdin.write(JSON.stringify(msg)+'\n') }
        child.once('error',()=>stop('client'))
        child.once('close',()=>stop('client'))
        child.stdin.on('error',()=>stop('client'))
        lines.on('error',()=>stop('client'))
        lines.on('line',line=>{
          if(closed) return
          let msg
          try { msg=JSON.parse(line) } catch {return stop()}
          if(!msg || typeof msg!=='object') return stop()
          if(msg.method==='account/login/completed') {
            if(loginId && msg.params?.loginId===loginId) stop(msg.params.success===true ? null : 'confirmation')
            return
          }
          if(msg.method || ![1,2].includes(msg.id)) return
          if(msg.error || !msg.result) return stop(msg.id===1 ? 'client' : classify(msg.error?.message))
          if(msg.id===1 && !initialized) {
            initialized=true
            send({method:'initialized',params:{}})
            send({id:2,method:'account/login/start',params:{type:'chatgptDeviceCode'}})
            return
          }
          if(msg.id!==2 || !initialized || loginId) return stop()
          const value=msg.result
          if(value.type!=='chatgptDeviceCode' || value.verificationUrl!==DEVICE_URL ||
            typeof value.loginId!=='string' || !value.loginId ||
            typeof value.userCode!=='string' || !/^[a-zA-Z0-9-]{6,24}$/.test(value.userCode)) return stop()
          loginId=value.loginId
          clearTimeout(timer)
          timer=setTimeout(()=>stop('expired'),ttlMs)
          resolve({state:'pending',code:value.userCode})
        })
        send({method:'initialize',id:1,params:{
          clientInfo:{name:'soul_jarvis',title:'Jarvis SOUL',version:'1.0.0'},capabilities:null
        }})
      })
    }
  }
}
