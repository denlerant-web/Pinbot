'use strict';
// A Telegram inline Web App supplies signed launch data in the fragment.
// Do not load third-party scripts or retain keys in the browser.
const raw = new URLSearchParams(location.hash.slice(1)).get('tgWebAppData');
const el = id => document.getElementById(id);
let busy = false;
function state(){
  el('save').disabled = busy || !el('free').checked || !el('key').value.trim();
  el('remove').disabled = busy;
}
async function request(action) {
  if(busy) return;
  if(!raw) { el('status').textContent='Открой эту страницу кнопкой из /gemini в Джарвисе.'; return; }
  const params={action};
  if(action==='save'){
    params.key=el('key').value.trim();
    params.free=el('free').checked;
  }
  el('key').value='';
  el('notice').textContent='';
  busy=true;
  state();
  el('save').textContent='Проверяю…';
  try {
    const response=await fetch('/mini/gemini',{method:'POST', cache:'no-store', redirect:'error',
      headers:{'X-Telegram-Init-Data':raw,'Content-Type':'application/json'},body:JSON.stringify(params)});
    const result=await response.json();
    if(!response.ok){
      const d=result.diagnostic;
      const message=result.message||'Не удалось проверить доступ.';
      const detail=d ? ' Новый ключ не сохранён. Поле очищено. ' +
        (d.http ? 'HTTP '+d.http+' · ' : '') + d.code.toUpperCase() : '';
      el(action==='status'?'status':'notice').textContent=message+detail;
      return;
    }
    el('status').textContent=result.message;
    el('settings').hidden=false;
    el('remove').hidden=!result.connected;
    el('free').checked=false;
    el('key').placeholder=result.connected?'Новый ключ для замены':'Вставь API-ключ';
    if(result.connected && action==='save') el('status').scrollIntoView();
  } catch {
    el(action==='status'?'status':'notice').textContent='Сервер не ответил. Открой /gemini ещё раз.';
  } finally {
    busy=false;
    el('save').textContent='Проверить и подключить';
    state();
  }
}
el('key').oninput=el('free').onchange=state;
el('save').onclick=()=>request('save');
el('remove').onclick=()=>{if(confirm('Отключить Gemini и удалить ключ с сервера?'))request('remove');};
window.addEventListener('pagehide',()=>{el('key').value='';});
request('status');
