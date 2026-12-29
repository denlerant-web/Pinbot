// Private stdio only. The official Codex client owns the credentials.
// Hand the one-time code to the initiating request only, never to a status poll.
import {spawn} from 'node:child_process'
import {createInterface} from 'node:readline'

export const DEVICE_URL = 'https://auth.openai.com/codex/device'

function openClient() {
  return spawn('codex', ['app-server', '--listen', 'stdio://'], {
    cwd:'/tmp', detached:true, stdio:['pipe','pipe','ignore']
  })
}

export function deviceLogin(launch=openClient, startupMs=20000, ttlMs=600000) {
  let active=null
  return {
    pending:()=>active !== null,
    cancel() {
      if(active) active.stop()
      return {state:'idle'}
    },
    async start() {
      if(active) return {state:'pending'}
      const child=launch()
      const lines=createInterface({input:child.stdout})
      return new Promise(resolve=>{
        let loginId=null, initialized=false, closed=false
        let timer=setTimeout(stop, startupMs)
        const session={stop}
        active=session
        function stop() {
          if(closed) return
          closed=true
          clearTimeout(timer)
          lines.close()
          if(active===session) active=null
          child.stdin.destroy()
          if(child.pid && child.exitCode==null && child.signalCode==null) {
            try { process.kill(-child.pid,'SIGKILL') } catch {}
          }
          resolve({state:'unavailable'})
        }
        function send(msg) { child.stdin.write(JSON.stringify(msg)+'\n') }
        child.once('error',stop)
        child.once('close',stop)
        child.stdin.on('error',stop)
        lines.on('error',stop)
        lines.on('line',line=>{
          if(closed) return
          let msg
          try { msg=JSON.parse(line) } catch {return stop()}
          if(!msg || typeof msg!=='object') return stop()
          if(msg.method==='account/login/completed') {
            if(loginId && msg.params?.loginId===loginId) stop()
            return
          }
          if(msg.method || ![1,2].includes(msg.id)) return
          if(msg.error || !msg.result) return stop()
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
          timer=setTimeout(stop,ttlMs)
          resolve({state:'pending',code:value.userCode})
        })
        send({method:'initialize',id:1,params:{
          clientInfo:{name:'soul_jarvis',title:'Jarvis SOUL',version:'1.0.0'},capabilities:null
        }})
      })
    }
  }
}
