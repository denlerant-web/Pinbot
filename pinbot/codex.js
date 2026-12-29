'use strict';
const raw=new URLSearchParams(location.hash.slice(1)).get('tgWebAppData');
const el=id=>document.getElementById(id);
let busy=false, expires=0, poll, clock;
const messages={
  idle:['Можно подключить','Подтверди вход через ChatGPT. Сессия Codex сохранится на сервере Джарвиса. Действуют лимиты твоего тарифа.'],
  ready:['Codex подключён','Вернись в бот, отправь ролик до 60 секунд и 20 МБ и нажми «Промпт SOUL».'],
  pending:['Подтверди вход','Скопируй код, открой сайт OpenAI и введи его там. Затем вернись сюда.'],
  waiting:['Вход уже начат','Заверши вход в первой открытой форме. Если код потерян, отмени вход и получи новый.'],
  expired:['Вход не завершён','Код истёк или OpenAI не подтвердил вход. Проверь разрешение на вход по коду устройства в ChatGPT и попробуй снова.'],
  forbidden:['Нужно открыть форму заново','Отправь /codex с основного аккаунта владельца в Telegram.'],
  unavailable:['Нет связи с обработчиком','Нажми «Проверить подключение». Если ошибка повторится, открой /codex заново.'],
  browser:['Форма потеряла связь с Джарвисом','Проверь подключение к интернету и запроси статус входа.'],
  busy:['Codex занят','Подожди немного и проверь подключение снова.']
};
function explain(reason) {
  const issues={
    timeout:'Сервер не дождался ответа при запросе кода.',
    network:'Сервер Джарвиса не смог связаться со службой входа OpenAI.',
    tls:'Сервер не смог проверить сертификат службы входа OpenAI.',
    client:'Не удалось запустить клиент Codex на сервере.',
    protocol:'Клиент Codex вернул неожиданный формат ответа.',
    request:'Клиент Codex не смог получить код устройства.',
    disabled:'Служба входа не поддерживает авторизацию по коду устройства.',
    confirmation:'OpenAI не подтвердил вход. Проверь разрешение на вход по коду устройства в настройках безопасности ChatGPT.',
    expired:'Время подтверждения истекло. Получи новый код.',
    http_403:'Служба входа отказала серверу в выдаче кода (HTTP 403). Причина отказа не указана.',
    http_429:'Слишком много попыток (HTTP 429). Подожди несколько минут перед повтором.'
  };
  if(Object.hasOwn(issues,reason)) return issues[reason];
  if(/^http_[45][0-9]{2}$/.test(reason)) return 'Служба входа вернула HTTP '+reason.slice(5)+'. Код не выдан.';
  return '';
}
function clearCode(){
  clearInterval(clock);
  el('code').textContent='';
  el('challenge').hidden=true;
  expires=0;
}
function tick(){
  const left=Math.ceil((expires-Date.now())/1000);
  if(left<=0){clearCode(); request('status'); return;}
  el('timer').textContent='Осталось времени · '+Math.floor(left/60)+':'+String(left%60).padStart(2,'0');
}
function render(state,reason){
  clearTimeout(poll);
  const error=state==='unavailable' && explain(reason);
  const retry=!error && ['busy','unavailable','browser'].includes(state);
  if(state!=='pending' && !retry) clearCode();
  if(state==='pending' && !expires) state='waiting';
  const [title,description]=messages[state] || messages.unavailable;
  el('title').textContent=error?'Вход не завершён':title;
  el('description').textContent=error||description;
  el('start').hidden=!error && !['idle','expired'].includes(state);
  el('challenge').hidden=!expires;
  el('cancel').hidden=!expires && state!=='waiting';
  el('check').hidden=!retry && !['pending','waiting'].includes(state);
  if(['pending','waiting'].includes(state) && !document.hidden)
    poll=setTimeout(()=>request('status'),5000);
}
async function request(action){
  if(!raw) return render('forbidden');
  if(busy) return;
  busy=true;
  clearTimeout(poll);
  const buttons=document.querySelectorAll('button');
  buttons.forEach(b=>b.disabled=true);
  if(action==='start') el('title').textContent='Запрашиваю код…';
  try {
    const res=await fetch('/mini/codex',{method:'POST',cache:'no-store',redirect:'error',
      headers:{'X-Telegram-Init-Data':raw,'X-Device-Action':action},signal:AbortSignal.timeout(35000)});
    const data=await res.json();
    if(action==='start' && res.ok && data.state==='pending' && data.code){
      el('code').textContent=data.code;
      expires=Date.now()+600000;
      tick();
      clock=setInterval(tick,1000);
    }
    render(action==='status' && expires && data.state==='idle'?'expired':data.state,data.reason);
  } catch {render('browser')}
  finally {busy=false;buttons.forEach(b=>b.disabled=false)}
}
el('start').onclick=()=>request('start');
el('cancel').onclick=()=>request('cancel');
el('check').onclick=()=>request('status');
document.addEventListener('visibilitychange',()=>{
  if(document.hidden) clearTimeout(poll);
  else request('status');
});
window.addEventListener('pagehide',()=>{clearTimeout(poll);clearCode()});
request('status');
