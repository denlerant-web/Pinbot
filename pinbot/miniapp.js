'use strict';
const app = window.Telegram?.WebApp;
const $ = id => document.getElementById(id);
const fmt = n => n == null ? '—' : n.toLocaleString('ru-RU');
const dayLabel = s => s.slice(5,10).split('-').reverse().join('.');
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
let filmMode = new URLSearchParams(location.search).get('kind')==='video', dayOne=false;
let data, days = filmMode ? 30 : 7, limit = 10;
const fields = {clicks:'Клики по пинам', outbound:'Переходы по ссылке', saves:'Сохранения', ctr:'CTR переходов'};
function sum(items, field) {
  const values = items.map(p => p[field]).filter(Number.isFinite);
  return values.length ? values.reduce((a,b) => a+b,0) : null;
}
function render() {
  const dates = Array.from({length:days},(_,i) =>
    new Date(Date.parse(data.today+'T00:00:00Z')-(days-i-1)*86400000).toISOString().slice(0,10));
  const account = $('account').value;
  const source = filmMode ? (data.videoPins||[]) : data.pins;
  const cohort = source.filter(p => (!account || p.account_id === account) && p.time >= dates[0]);
  const early=filmMode && dayOne;
  const pins=early ? cohort.filter(p=>p.day1).map(p=>({...p,...p.day1})) : cohort;
  for(const [id,on] of [['stillPins',!filmMode],['filmPins',filmMode],['allTime',!dayOne],['firstDay',dayOne]])
    $(id).setAttribute('aria-pressed',String(on));
  $('samplePick').hidden=$('sampleNote').hidden=$('filmSort').hidden=!filmMode;
  $('sort').hidden=filmMode;
  $('sampleNote').textContent=early
    ? 'Первый замер через 24–27 часов после публикации есть у '+pins.length+' из '+cohort.length+' роликов. Более поздние данные сюда не попадают.'
    : 'В сортировке по CTR и доле сохранений сначала идут видео от 100 показов. CTR — переходы по ссылке на 100 показов.';
  $('periodNote').textContent='Отбор по дате публикации. '+(early?'':'Цифры накопительные. ')+'Прочерк — нет данных от Pinterest.';
  document.querySelectorAll('[data-days]').forEach(b=>b.setAttribute('aria-pressed',String(+b.dataset.days===days)));
  $('count').textContent = (filmMode?'Видео · ':'Пины · ')+fmt(pins.length);
  $('impressions').textContent = fmt(sum(pins,'impressions'));
  $('coverage').textContent = 'Есть данные о показах для '+pins.filter(p=>p.impressions!=null).length+' из '+pins.length;
  const series = dates.map(d=>sum(pins.filter(p=>p.time.startsWith(d)), 'impressions'));
  $('legend').textContent='Показы по дате публикации пина';
  const max = Math.max(1,...series);
  $('chart').replaceChildren(...series.map((v,i)=>{
    const col = el('div',null,'col');
    col.title = dayLabel(dates[i])+' · '+fmt(v);
    col.setAttribute('role','img');
    col.setAttribute('aria-label',col.title);
    col.onclick=()=>{$('legend').textContent=dayLabel(dates[i])+' · Показы: '+fmt(v);};
    const bar = el('div',null,v==null?'empty':'bar');
    if(v!=null) bar.style.height = Math.max(2,Math.round(v/max*78))+'px';
    col.append(bar);
    return col;
  }));
  $('first').textContent = days===1 ? 'Сегодня' : dayLabel(dates[0]);
  $('last').textContent = dayLabel(data.today);
  const pairs = pins.filter(p=>p.outbound!=null && p.impressions!=null);
  const base = sum(pairs,'impressions');
  const counters={...fields};
  if(filmMode) {
    if(sum(pins,'views')!=null) counters.views='Просмотры MRC';
    if(sum(pins,'p95')!=null) counters.p95='Досмотрели до 95%';
  }
  $('cards').replaceChildren(...Object.entries(counters).map(([field,label])=>{
    const value = field==='ctr' ? (base ? fmt(+(sum(pairs,'outbound')*100/base).toFixed(2))+'%' : '—') : fmt(sum(pins,field));
    const box = el('div',null,'box');
    box.append(el('small',label),el('strong',value));
    const n=field==='ctr'?pairs.length:pins.filter(p=>p[field]!=null).length;
    if(filmMode && n>0 && n<pins.length) box.append(el('small','Данные по '+n+' из '+pins.length));
    return box;
  }));
  const sort = $(filmMode?'filmSort':'sort').value;
  let rows = pins;
  if (!filmMode && !['new','best'].includes(sort)) {
    const groups = new Map();
    for(const p of pins) {
      const key = p[sort] || 'Без названия';
      if (!groups.has(key)) groups.set(key,[]);
      groups.get(key).push(p);
    }
    rows = Array.from(groups,([title,ps])=>({title,group:'Пины · '+ps.length,
      impressions:sum(ps,'impressions'),saves:sum(ps,'saves'),clicks:sum(ps,'clicks'),outbound:sum(ps,'outbound')}));
  }
  if (sort!=='new') {
    const key=filmMode?sort:'impressions';
    const rate=key==='ctr'||key==='save_rate';
    const score=p=>rate && (p.impressions??0)<100 ? -1 : (p[key]??-1);
    rows.sort((a,b)=>score(b)-score(a)||(b.impressions??-1)-(a.impressions??-1));
  }
  $('list').replaceChildren(...rows.slice(0,limit).map(p=>{
    const block=el('div',null,'card');
    const title=el(p.url?'a':'b',p.title || 'Без названия');
    if(p.url) {
      title.href=p.url;
      title.rel='noreferrer noopener';
      title.target='_blank';
      if(app?.openLink) title.onclick=e=>{e.preventDefault();app.openLink(p.url);};
    }
    const metrics=el('div',null,'metrics');
    for(const [key,name] of Object.entries({impressions:'Показы',clicks:'Клики',outbound:'Переходы',saves:'Сохр.'})) {
      const span=el('span',name+' ');
      span.append(el('strong',fmt(p[key])));
      metrics.append(span);
    }
    block.append(el('small',p.group || p.account_id+' · '+dayLabel(p.time)+' '+p.time.slice(11)),title,metrics);
    if(filmMode) {
      const rateText=v=>v==null?'—':fmt(v)+'%';
      const videoInfo=[];
      if(p.views!=null) videoInfo.push('MRC · '+fmt(p.views));
      if(p.p95!=null) videoInfo.push('До 95% · '+fmt(p.p95));
      if(videoInfo.length) block.append(el('small',videoInfo.join('   ·   ')));
      block.append(el('div','CTR '+rateText(p.ctr)+' · Доля сохранений '+rateText(p.save_rate),'rateLine'));
      if(p.observed) block.append(el('small','Замер '+p.observed+((p.impressions??100)<100?' · Мало показов':'')));
    }
    return block;
  }));
  if(!rows.length) $('list').textContent=early && cohort.length?'Пока нет замеров через сутки. Открой накопительные данные.':filmMode?'В этом периоде нет видео от Джарвиса.':'За этот период пинов нет.';
  $('more').hidden=rows.length<=limit;
}
async function load() {
  showTabTitle('Pinterest','Загрузка…');
  $('notice').hidden=false;
  $('notice').textContent='Загружаем отчёт…';
  $('report').hidden=true;
  $('reload').disabled=true;
  try {
    if(!app?.initData) throw new Error('auth');
    const r=await fetch('/mini/data',{method:'POST',headers:{'X-Telegram-Init-Data':app.initData},cache:'no-store'});
    if(!r.ok) throw new Error(r.status===403?'auth':'fetch');
    data=await r.json();
    const prev=$('account').value;
    $('account').replaceChildren(new Option('Все аккаунты',''),...data.accounts.map(a=>new Option(a,a)));
    if(data.accounts.includes(prev)) $('account').value=prev;
    $('state').textContent=data.mode;
    $('alert').hidden=!data.warning;
    $('updated').textContent=(data.updated?'Данные Pinterest · '+data.updated+' · '+data.timezone:'Ожидаем первое обновление')+' · Автоматически раз в час';
    render();
    $('notice').hidden=true;
    $('report').hidden=false;
  } catch(e) {
    $('notice').textContent=e.message==='auth'?authText:'Отчёт временно недоступен. Нажмите ↻, чтобы повторить.';
  } finally { $('reload').disabled=false; }
}
$('more').onclick=()=>{limit+=10;render();};
$('stillPins').onclick=()=>{filmMode=false;limit=10;render();};
$('filmPins').onclick=()=>{filmMode=true;limit=10;render();};
$('allTime').onclick=()=>{dayOne=false;limit=10;render();};
$('firstDay').onclick=()=>{dayOne=true;if(days===1)days=7;limit=10;render();};
$('filmSort').onchange=$('account').onchange=$('sort').onchange=()=>{limit=10;render();};

document.querySelectorAll('[data-days]').forEach(b=>b.onclick=()=>{days=+b.dataset.days;if(days===1)dayOne=false;limit=10;render();});
app?.ready();
app?.expand();
// Keep list gestures inside the Mini App. The Telegram title bar can still close it.
if(app?.isVersionAtLeast?.('7.7'))app.disableVerticalSwipes?.();
if(app?.isVersionAtLeast?.('6.9')){
  app.setHeaderColor?.('#EBECEF');
  app.setBackgroundColor?.('#EBECEF');
}

const paths = {
  funnel:'M3 5H21L14 13V19L10 21V13Z',
  calendar:'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2M7 3v4M17 3v4M3 10h18M8 15h1',
  addPerson:'M14 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M3 20v-1a6 6 0 0 1 6-5h2a6 6 0 0 1 6 5v1M20 6v6M17 9h6',
  tick:'M4 13l5 5L20 6',
  home:'M3 10 12 3 21 10V21H15V14H9V21H3Z',
  external:'M6 18 18 6M7 6H18V17',
  plus:'M12 4V20M4 12H20',
  partners:'M15 20v-1a6 6 0 0 0-12 0v1M13 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M17 4q6 3 0 7m0 3q5 1 5 6',
  clock:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2',
  arrow:'M9 5l7 7-7 7',
  refresh:'M20 5V11H14M20 11a8 8 0 1 0-1 6',
  analytics:'M4 20V10m8 10V4m8 16v-7',
  trends:'M3 17l7-7 4 4 7-9m-7 0h7v7',
  fresh:'M13 2 4 14h7l-1 8 10-13h-8z',
  saved:'M6 4Q6 3 8 3H16Q18 3 18 5V21L12 17 6 21Z',
  settings:'M3 6h7m4 0h7M3 18h3m4 0h11M3 12h12m4 0h2M10 4v4h4V4zM6 16v4h4v-4zM15 10v4h4v-4z',
  eye:'M2 12Q12 -3 22 12 12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  play:'M7 4 20 12 7 20Z'
};
function icon(name){
  const node=document.createElementNS('http://www.w3.org/2000/svg','svg');
  const path=document.createElementNS(node.namespaceURI,'path');
  node.setAttribute('viewBox','0 0 24 24');
  node.setAttribute('aria-hidden','true');
  path.setAttribute('d',paths[name]);
  node.append(path);
  return node;
}
function btn(label,action,cls){
  const b=el('button',label,cls);
  b.onclick=action;
  return b;
}
const tabs={home:'Главная',analytics:'Pinterest',partners:'Партнёры',trends:'Тренды',fresh:'Новые',saved:'Избранное',settings:'Настройки'};
let tab,library,shown=16,busy=false,timer;
const modal=$('detail');
function toast(message){
  if(modal.open) { modal.querySelector('[role=status]').textContent=message; return; }
  clearTimeout(timer);
  $('toast').textContent=message;
  $('toast').hidden=false;
  timer=setTimeout(()=>$('toast').hidden=true,3500);
}
async function request(change){
  if(!app?.initData) throw new Error('auth');
  const r=await fetch('/mini/trends',{method:'POST',headers:{'X-Telegram-Init-Data':app.initData},
    cache:'no-store',body:change?JSON.stringify(change):undefined});
  if(!r.ok) throw new Error(r.status===403?'auth':'fetch');
  return r.json();
}
async function save(action,id,value,done){
  if(busy) return;
  busy=true;
  try{
    await request({action,id,value});
    done();
    app?.HapticFeedback?.selectionChanged?.();
  } catch(e) {
    toast(e.message==='auth'?'Сессия истекла. Откройте /trends снова.':'Изменения не сохранены. Попробуйте ещё раз.');
  } finally {busy=false;}
}
const short=n=> n==null?'—':n>=1000000?fmt(+(n/1000000).toFixed(1))+' млн':n>=10000?fmt(+(n/1000).toFixed(1))+' тыс.':fmt(n);
const speed=n=>n==null?'Рост —':(n?'≈ +':'≈ ')+short(n)+' в час';
const factor=n=>n==null?'—':'×'+fmt(+n.toFixed(n<1?2:1));
const stamp=n=>new Date(+n*1000).toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
const copies=item=>new Set(item.sources.map(s=>s.channel.toLowerCase())).size;
function duration(n){
  if(!n)return '';
  return Math.floor(n/60)+':'+String(n%60).padStart(2,'0');
}
function sourceLink(s){
  const a=el('a',null,'source');
  a.href='https://t.me/'+s.post;
  a.rel='noopener noreferrer';
  a.target='_blank';
  a.append(el('span','@'+s.channel+' ↗'),el('small',fmt(s.views)+' · '+stamp(s.published)));
  if(app?.openTelegramLink) a.onclick=e=>{e.preventDefault();app.openTelegramLink(a.href);};
  return a;
}
function detail(item,s){
  modal.replaceChildren();
  const head=el('div',null,'row');
  const close=btn('Закрыть',()=>modal.close(),'soft');
  head.append(el('h2','@'+s.channel,'trim'),close);
  modal.append(head,el('small','Опубликовано '+stamp(s.published)+' · '+duration(s.seconds)));
  const playable=s.src?s:item.sources.find(v=>v.src);
  const warning=el('p','Видео доступно по ссылке на пост ниже.','note');
  warning.hidden=!!playable;
  if(playable){
    const player=el('video');
    player.controls=true;
    player.playsInline=true;
    player.preload='metadata';
    if(playable.poster)player.poster=playable.poster;
    player.onerror=()=>{warning.hidden=false;player.hidden=true;};
    player.src=playable.src;
    modal.append(player);
    if(playable!==s) modal.append(el('small','Видео из @'+playable.channel));
  }
  modal.append(warning);
  const row=el('div',null,'row');
  function controls(){
    row.replaceChildren(...['saved','used'].map(k=>{
      const label=k==='saved'?(item.saved?'★ В избранном':'☆ Сохранить'):(item.used?'✓ Использовано':'Отметить использованным');
      const b=btn(label,()=>save(k,item.id,!item[k],()=>{
        item[k]=!item[k];controls();draw();
      }),item[k]?'active':'soft');
      b.setAttribute('aria-pressed',String(item[k]));
      return b;
    }));
  }
  controls();
  const notice=el('p','','note');
  notice.setAttribute('role','status');
  modal.append(el('p',fmt(s.views)+' просмотров · '+speed(s.rate)+' · '+factor(s.ratio)),
    el('small','Замер '+stamp(s.updated)+' · сравнение с медианой канала'),el('p',s.title),row,notice,
    el('h2','Источники · '+copies(item)),sourceLink(s),...item.sources.filter(x=>x!==s).map(sourceLink));
  modal.showModal();
  modal.scrollTop=0;
}
modal.onclose=()=>modal.replaceChildren();
function tile({item,s}){
  const wrap=el('article',null,'tile');
  const open=btn(null,()=>detail(item,s));
  const cover=el('div',null,'cover');
  const poster=s.poster || item.sources.find(v=>v.poster)?.poster;
  if(poster){
    const img=el('img');
    img.loading='lazy';img.alt='';img.referrerPolicy='no-referrer';
    img.onerror=()=>img.remove();
    img.src=poster;
    cover.append(img);
  }
  const play=el('span',null,'play');
  play.append(icon('play'));
  const views=el('span',null,'views');
  views.append(icon('eye'),short(s.views));
  cover.append(el('div',null,'shade'),play,views,el('span',duration(s.seconds),'duration'));
  if(s.ratio!=null)cover.append(el('b',factor(s.ratio),'rating'));
  const info=el('div',null,'info');
  const n=copies(item);
  info.append(el('b','@'+s.channel),el('small',stamp(s.published)+(n>1?' · ещё '+(n-1):'')),
              el('span',speed(s.rate)+(item.used?' · ✓':'') ,'speed'));
  open.append(cover,info);
  const star=btn(null,()=>save('saved',item.id,!item.saved,()=>{
    item.saved=!item.saved;
    if(tab==='saved') draw(); else mark();
  }),'saved');
  function mark(){
    star.setAttribute('aria-label',item.saved?'Убрать из избранного':'В избранное');
    star.setAttribute('aria-pressed',String(item.saved));
  }
  star.append(icon('saved'));mark();
  wrap.append(open,star);
  return wrap;
}
function draw(){
  const order=$('order').value;
  const from=+$('range').value?Date.now()/1000-+$('range').value*86400:0;
  const ch=$('channel').value, q=$('search').value.toLowerCase().trim(),len=$('length').value;
  const compare=(a,b)=>(b[order]??-1)-(a[order]??-1)||(b.views??-1)-(a.views??-1)||b.published-a.published;
  const results=[];
  for(const item of library.items){
    if((tab==='saved'&&!item.saved)||($('unused').checked&&item.used)) continue;
    const matches=item.sources.filter(s=>s.published>=from && (!ch||s.channel===ch)
      && (!q||('@'+s.channel+' '+s.title).toLowerCase().includes(q))
      && (len==='all'||(s.seconds && (len==='15'?s.seconds<=15:len==='60'?s.seconds>15&&s.seconds<=60:s.seconds>60))));
    if(matches.length)results.push({item,s:matches.sort(compare)[0]});
  }
  results.sort((a,b)=>(order==='copies'?copies(b.item)-copies(a.item):0)||compare(a.s,b.s));
  $('found').textContent='Видео · '+fmt(results.length);
  $('stamp').textContent=library.updated?'Сбор '+stamp(library.updated):'Первый сбор';
  $('partial').hidden=!library.warning;
  $('clips').replaceChildren(...results.slice(0,shown).map(tile));
  $('next').hidden=results.length<=shown;
  $('nothing').hidden=!!results.length;
  $('nothing').textContent=!library.items.length?'Собираем первые видео. Обновите ленту через несколько минут.':
    tab==='saved'&&!library.items.some(i=>i.saved)?'Нажмите на закладку в углу видео, чтобы сохранить его здесь.':'Видео не найдены. Проверьте период и фильтры.';
}
function prefs(){
  const list=el('section'),alerts=el('section');
  alerts.append(el('h2','Быстрый рост'),el('p','Уведомить в личном чате при росте от 1 000 просмотров в час и результате от ×2. Не чаще раза в час.','note'),
    btn(library.alerts?'Отключить уведомления':'Включить уведомления',()=>save('alerts','owner',!library.alerts,()=>{
      library.alerts=!library.alerts;prefs();
    }),'soft wide'));
  const form=el('form',null,'row');
  const field=el('input');field.placeholder='@канал или t.me/…';field.maxLength=100;field.required=true;
  form.append(field,el('button','Добавить','soft'));
  form.onsubmit=e=>{
    e.preventDefault();
    if(confirm('Подключить канал? Бот отправит до двух последних видео в подключённую группу, затем будет присылать новые.'))
      save('channel',field.value.trim(),true,()=>switchTab('settings',true));
  };
  list.append(el('h2','Каналы · '+library.channels.length),form,el('p','Проверяем публичные посты примерно раз в 10 минут.','note'));
  for(const ch of library.channels){
    const row=el('div',null,'source');
    row.append(el('span','@'+ch),btn('Убрать',()=>{
      if(confirm('Перестать следить за @'+ch+'? Собранные карточки останутся в архиве.'))
        save('channel',ch,false,()=>{library.channels=library.channels.filter(x=>x!==ch);prefs();});
    }));
    list.append(row);
  }
  $('prefs').replaceChildren(alerts,list);
}
function redraw(){shown=16;draw();}
function reset(){
  $('channel').value='';$('search').value='';$('length').value='all';$('unused').checked=false;
  $('range').value=tab==='saved'?'0':'7';
  $('order').value=tab==='trends'?'ratio':'published';
}
const editor=$('editor');
const trendIds=['trends','fresh','saved','settings'];
let book,mode='all',pageSize=24,editing=false,loadedAt=0;
const clockText=t=>new Date(t*1000).toLocaleString('ru-RU',{timeZone:'Europe/Moscow',
  day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
const isDue=r=>r.due && r.due<book.tomorrow;
function showTabTitle(title,subtitle){
  document.querySelector('h1').textContent=title;
  $('state').textContent=subtitle;
}
async function readPrivate(path,change){
  if(!app?.initData)throw new Error('auth');
  const response=await fetch('/mini/'+path,{method:'POST',headers:{'X-Telegram-Init-Data':app.initData},
    cache:'no-store',body:change?JSON.stringify(change):undefined});
  if(response.status===403)throw new Error('auth');
  const result=await response.json();
  if(!response.ok)throw new Error(result.error||'fetch');
  return result;
}
const authText='Откройте приложение заново из профиля бота или через /app в личном чате. Сеанс действует 15 минут.';

function stat(top,description,value,action){
  const tile=btn(null,action,'metric');
  const label=el('div',top,'row');
  label.append(icon('external'));
  tile.append(label,el('div',fmt(value),'number'),el('small',description));
  return tile;
}
let homeData;
function refreshAgenda(){
  const jobs=book.items.filter(r=>r.due).sort((a,b)=>a.due-b.due||a.id-b.id);
  overview({...homeData,contacts:book.items.length,scheduled:jobs.length,
    day:book.today,tomorrow:book.tomorrow,agenda:jobs.slice(0,4),
    overdue:jobs.filter(r=>r.due<book.today).length,
    today:jobs.filter(r=>r.due>=book.today&&r.due<book.tomorrow).length});
}
function overview(d){
  const root=$('overview');
  homeData=d;
  loadedAt=Date.now();
  book={today:d.day,tomorrow:d.tomorrow,stages:d.stages,actions:d.actions,items:d.agenda};
  const date=new Date(d.day*1000).toLocaleDateString('ru-RU',{weekday:'long',day:'numeric',month:'long',timeZone:'Europe/Moscow'});
  showTabTitle('Джарвис',date);
  const title=el('div',null,'greeting');
  const firstName=app?.initDataUnsafe?.user?.first_name;
  title.append(el('h2',firstName?'Привет, '+firstName+'!':'Привет!'),el('small',date[0].toUpperCase()+date.slice(1)+' · МСК'));
  const all=()=>goPartners('tasks');
  const newPerson=async()=>{mode='all';$('lookup').value='';$('stageFilter').replaceChildren();await switchTab('partners');if(!$('partners').hidden)contactForm();};
  const add=btn(null,newPerson,'newPartner');
  add.setAttribute('aria-label','Добавить партнёра');add.append(icon('addPerson'));
  title.append(add);
  const jobs=d.agenda;
  const urgent=jobs.filter(r=>r.due<book.today);
  const today=jobs.filter(r=>r.due>=book.today&&r.due<book.tomorrow);

  const task=urgent[0]||today[0];
  const spotlight=el('section',null,'spotlight');
  const figure=el('img',null,'robot');
  figure.src='/mini/jarvis.webp';figure.alt='';
  const body=el('div',null,'spotText'),actions=el('div',null,'choiceRow');
  if(task){
    const late=task.due<book.today;
    const time=clockText(task.due);
    const tag=el('div',null,'priority');
    tag.append(icon('clock'),late?'Просрочено':'Дальше по плану');
    const profile=btn('@'+task.tg,()=>showCard(task),'handle');
    profile.append(icon('external'));
    const stamp=late?(task.due>=book.today-86400?'Вчера, '+time.slice(-5):time):'Сегодня, '+time.slice(-5);
    body.append(tag,profile,el('div',book.actions[task.task],'jobTitle'),el('small',stamp));
    const act=async action=>{
      if(editing)return;
      const job=task;
      const buttons=[...root.querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);
      try{await mutate(action,job)}finally{buttons.forEach(b=>b.disabled=false);}
    };
    const done=btn('Готово',()=>act('done'),'finish'),postpone=btn('На завтра',()=>act('later'),'postpone');
    done.prepend(icon('tick'));postpone.prepend(icon('calendar'));
    actions.append(done,postpone);
  }else{
    body.append(el('div','План на сегодня','priority'),el('b','Всё готово!','handle'),el('div','На сегодня задач нет','jobTitle'));
    actions.append(btn('Добавить партнёра',newPerson,'finish'),btn('Все задачи',all,'postpone'));
  }
  spotlight.append(figure,body,actions);
  const list=el('section',null,'diary');
  const heading=el('div',null,'row');
  const rest=jobs.filter(r=>r.id!==task?.id);
  const sameDay=rest.filter(r=>r.due<book.tomorrow);
  const rows=sameDay.length?sameDay:rest;
  const name=sameDay.length?(urgent.length>1?'В работе':urgent.length?'Сегодня':'Ещё сегодня'):(rows.length?'Дальше по плану':'Партнёры');
  const label=el('h2',name);
  const count=(sameDay.length?d.overdue+d.today:d.scheduled)-(task?1:0);
  if(count)label.append(el('span',fmt(count)));
  const link=btn('Все задачи',all,'allTasks');link.append(icon('arrow'));
  heading.append(label,link);list.append(heading);
  for(const person of rows.slice(0,3)){
    const row=btn(null,()=>showCard(person),'slot');
    const when=clockText(person.due);
    const same=person.due>=book.today&&person.due<book.tomorrow;
    const time=el('div',same?when.slice(-5):when.slice(0,5),person.due<book.today?'hour late':'hour');
    const desc=el('div',null,'job');
    desc.append(el('b','@'+person.tg,'trim'),el('small',book.actions[person.task]));
    row.append(time,el('span',null,'point'),desc,icon('arrow'));
    list.append(row);
  }
  if(!rows.length)list.append(btn('Открыть контакты · '+d.contacts,()=>goPartners('all'),'openContacts'));
  const tiles=el('div',null,'twins');
  tiles.append(stat('Pinterest','пинов сегодня',d.pins,()=>switchTab('analytics')),stat('Тренды','видео в ленте',d.clips,()=>switchTab('trends')));
  root.replaceChildren(title,spotlight,list,tiles);
}

function goPartners(next){
  mode=next;
  $('lookup').value='';$('stageFilter').replaceChildren();pageSize=24;
  if(tab==='partners')drawPeople();else switchTab('partners');
}
function badge(r){
  return el('span',book.stages[r.stage],'tag s'+r.stage);
}
function when(r){
  const dt=clockText(r.due);
  return r.due<book.today?'Просрочено · '+dt:isDue(r)?'Сегодня в '+dt.slice(-5):dt;
}
function drawPeople(){
  const tasks=book.items.filter(r=>r.due).sort((a,b)=>a.due-b.due||a.id-b.id);
  const items=mode==='all'?book.items:tasks;
  showTabTitle('Партнёры','На сегодня · '+tasks.filter(r=>isDue(r)&&r.due>=book.today).length+
    '    /    Просрочено · '+tasks.filter(r=>r.due<book.today).length);
  $('contactTabs').replaceChildren(...[['all','Контакты',book.items],['tasks','Задачи',tasks]].map(([key,title,rows])=>{
    const b=btn(title+' · '+rows.length,()=>goPartners(key));
    b.setAttribute('aria-pressed',String(mode===key));return b;
  }));
  const filter=$('stageFilter');
  const prev=filter.value;
  const labels=mode==='all'?['Все статусы',...book.stages]:['Все сроки','Просрочено','Сегодня','Позже'];
  filter.replaceChildren(...labels.map((s,i)=>new Option(s,String(i))));
  if(prev)filter.value=prev;
  const n=+filter.value;
  const query=$('lookup').value.trim().toLowerCase().replace(/^.*(?:instagram\.com|t\.me)\//,'').split(/[?#]/)[0].replace(/^@|\/$/g,'');
  const rows=items.filter(r=>{
    if(query&&![r.tg,r.ig].some(v=>v.toLowerCase().includes(query)))return false;
    if(!n)return true;
    if(mode==='all')return r.stage===n-1;
    return n===1?r.due<book.today:n===2?r.due>=book.today&&isDue(r):r.due>=book.tomorrow;
  });
  $('matches').textContent=(mode==='all'?'Контакты':'Задачи')+' · '+rows.length;
  $('morePeople').hidden=rows.length<=pageSize;
  $('people').replaceChildren(...rows.slice(0,pageSize).map(r=>{
    const b=btn(null,()=>showCard(r),'person'),info=el('div');
    const wrap=el('div',null,'personRow');
    const insta=el('a','Instagram','insta');
    insta.append(icon('external'));
    insta.href='https://instagram.com/'+encodeURIComponent(r.ig);
    insta.setAttribute('aria-label','Instagram @'+r.ig);
    insta.target='_blank';insta.rel='noopener noreferrer';
    if(app?.openLink)insta.onclick=e=>{e.preventDefault();app.openLink(insta.href);};
    const subline=el('div',null,'subline');
    subline.append(badge(r));
    info.append(el('b','@'+r.tg,'trim'),subline);
    if(r.due){
      const line=el('div',null,'when'+(r.due<book.today?' late':''));
      line.append(icon('clock'),el('span',book.actions[r.task]+' · '+when(r)));
      info.append(line);
    }
    b.append(el('span',r.tg.slice(0,2).toUpperCase(),'initial s'+r.stage),info,icon('arrow'));
    wrap.append(b,insta);return wrap;
  }));
  if(!rows.length){
    const empty=query||n?'Нет совпадений. Измените поиск или фильтр.':mode==='tasks'?'Задач пока нет. Откройте контакт и назначьте напоминание.':
      'Здесь появятся партнёры из бота. Добавьте первый контакт по нику Telegram и ссылке на Instagram.';
    $('people').append(el('p',empty,'note'));
  }
}
function sheet(title,...content){
  const head=el('div',null,'row'),err=el('p',null,'note');
  err.setAttribute('role','status');
  const close=btn('×',()=>editor.close(),'close');close.setAttribute('aria-label','Закрыть');
  head.append(el('h2',title,'trim'),close);editor.replaceChildren(head,...content,err);
  if(!editor.open)editor.showModal();
  editor.scrollTop=0;
  if(app?.BackButton)app.BackButton.show();
}
async function mutate(action,r,changes={}){
  if(editing)return;
  editing=true;
  const controls=[...editor.querySelectorAll('button')];
  controls.forEach(x=>x.disabled=true);
  try{
    book=await readPrivate('partners',{action,id:r?.id,rev:r?.rev,...changes});
    loadedAt=Date.now();
    const saved=book.items.find(p=>p.id===book.changed);
    if(tab==='home')refreshAgenda();
    else if(action==='new')goPartners('all');
    else drawPeople();
    if(saved&&['new','edit','schedule'].includes(action))showCard(saved,'Сохранено');
    else{editor.close();toast(action==='delete'?'Контакт удалён':action==='later'?'Перенесено на завтра':'Задача выполнена');}
  }catch(e){
    const reason={duplicate:'Такой Telegram или Instagram уже есть в списке.',auth:authText,
      invalid:action==='schedule'?'Выберите будущее время по Москве.':'Проверьте ник Telegram и ссылку на профиль Instagram.',
      stale:'Данные изменились. Закройте карточку и нажмите ↻.'};
    if(!editor.open){toast(reason[e.message]||'Не удалось сохранить. Обновите страницу.');return;}
    const err=editor.querySelector('[role=status]');
    err.textContent=reason[e.message]||'Не удалось сохранить. Обновите список и проверьте карточку.';
    err.scrollIntoView({block:'nearest'});
  }finally{editing=false;controls.forEach(x=>x.disabled=false);}
}
function showCard(r,note){
  const links=el('div',null,'links'),actions=el('div',null,'entry');
  for(const [domain,handle] of [['t.me',r.tg],['instagram.com',r.ig]]){
    const a=el('a',domain+'/'+handle);a.append(icon('external'));a.href='https://'+domain+'/'+encodeURIComponent(handle);
    a.target='_blank';a.rel='noopener noreferrer';
    if(domain==='t.me'&&app?.openTelegramLink)a.onclick=e=>{e.preventDefault();app.openTelegramLink(a.href);};
    else if(app?.openLink)a.onclick=e=>{e.preventDefault();app.openLink(a.href);};
    links.append(a);
  }
  const task=el('div');
  if(r.due){
    task.className='task';
    const row=el('div',null,'row');
    row.append(btn('✓ Готово',()=>mutate('done',r)),btn('На завтра',()=>mutate('later',r)));
    task.append(el('b',book.actions[r.task]),el('small',when(r)+' мск'),row);
  }
  actions.append(btn('Изменить статус или данные',()=>contactForm(r)),
      btn(r.due?'Изменить напоминание':'Назначить напоминание',()=>scheduleForm(r)));
  const remove=btn('Удалить контакт',()=>{
    const row=el('div',null,'row');
    row.append(btn('Отмена',()=>showCard(r)),btn('Удалить',()=>mutate('delete',r),'danger'));
    sheet('Удалить контакт?',el('p','@'+r.tg+' и напоминание исчезнут из бота и приложения.'),row);
  },'danger wide');
  sheet('@'+r.tg,badge(r),links,task,actions,remove);
  if(note)editor.querySelector('[role=status]').textContent=note;
}
function label(title,input){
  const field=el('label',title);field.append(input);return field;
}
function choice(values,selected=0){
  const select=el('select');
  values.forEach((v,i)=>select.append(new Option(v,String(i))));select.selectedIndex=selected;
  return select;
}
function contactForm(r){
  const form=el('form'),tg=el('input'),ig=el('input'),stage=choice(book.stages,r?.stage);
  for(const input of [tg,ig]){
    input.required=true;input.maxLength=350;input.autocapitalize='off';input.autocomplete='off';input.spellcheck=false;
  }
  tg.placeholder='@username';ig.placeholder='instagram.com/profile';
  if(r){tg.value='@'+r.tg;ig.value='instagram.com/'+r.ig;}
  const hint=el('small');
  stage.onchange=()=>{
    hint.textContent=r&&+stage.value===r.stage?'Текущее напоминание сохранится.':
      ['Напомним написать завтра в 10:00 мск.','Без автоматического напоминания.','Напомним проверить послезавтра в 10:00 мск.','Без напоминания.'][+stage.value];
    if(r&&+stage.value!==r.stage&&r.due)hint.textContent+=' Прежняя задача будет снята.';
  };
  stage.onchange();
  form.append(label('Telegram',tg),label('Instagram',ig),label('Статус',stage),hint,el('button','Сохранить','primary'));
  form.onsubmit=e=>{e.preventDefault();mutate(r?'edit':'new',r,{tg:tg.value.trim(),ig:ig.value.trim(),stage:+stage.value});};
  sheet(r?'Изменить контакт':'Новый партнёр',form);
}
function scheduleForm(r){
  const task=choice(book.actions,r.task??0),time=el('input'),form=el('form');
  time.type='datetime-local';time.required=true;
  const next=r.due>Date.now()/1000?r.due:book.tomorrow+36000;
  time.value=new Date((next+10800)*1000).toISOString().slice(0,16);
  form.append(label('Задача',task),label('Дата и время по Москве',time),el('button','Сохранить','primary'));
  form.onsubmit=e=>{e.preventDefault();mutate('schedule',r,{task:+task.value,when:time.value});};
  sheet('Напомнить · @'+r.tg,form);
}
$('newContact').prepend(icon('plus'));$('newContact').onclick=()=>contactForm();
$('lookup').oninput=$('stageFilter').onchange=()=>{pageSize=24;drawPeople();};
$('morePeople').onclick=()=>{pageSize+=24;drawPeople();};
editor.oncancel=e=>{if(editing)e.preventDefault();};
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden&&['home','partners'].includes(tab)&&!editor.open&&!editing&&Date.now()-loadedAt>10000)switchTab(tab,true);
});

function syncBack(){
  if(!app?.BackButton)return;
  if(tab==='home'&&!modal.open&&!editor.open)app.BackButton.hide();
  else app.BackButton.show();
}
editor.onclose=syncBack;
app?.BackButton?.onClick(()=>{
  if(editing)return;
  if(editor.open)editor.close();
  else if(modal.open)modal.close();
  else if(trendIds.slice(1).includes(tab))switchTab('trends');
  else switchTab('home');
});
async function switchTab(name,refresh=false){
  if(editing||($('reload').disabled && tab))return;
  const changed=tab!==name;
  const content=$('content');
  const previousTop=changed?0:content.scrollTop;
  const agendaTop=changed?0:content.querySelector('.diary')?.scrollTop||0;
  tab=name;document.body.dataset.page=name;
  syncBack();
  const isFeed=trendIds.includes(name);
  for(const b of $('tabs').children)b.setAttribute('aria-current',String(b.dataset.tab===(isFeed?'trends':name)));
  $('tabs').hidden=!app?.initData;
  $('trendTabs').hidden=!isFeed||!app?.initData;
  for(const b of $('trendTabs').children)b.setAttribute('aria-pressed',String(b.dataset.tab===name));
  for(const key of ['prefs','feed','report','partners','overview'])$(key).hidden=true;
  content.scrollTop=0;
  if(name==='analytics'){
    await load();
    content.scrollTop=previousTop;
    return;
  }
  $('reload').disabled=true;
  $('notice').hidden=false;
  $('notice').textContent='Загружаем…';
  showTabTitle(isFeed?'Тренды':name==='home'?'Джарвис':'Партнёры','');
  if(!isFeed){
    try{
      if(name==='home'){
        overview(await readPrivate('overview'));$('overview').hidden=false;
      }else{
        book=await readPrivate('partners');loadedAt=Date.now();drawPeople();$('partners').hidden=false;
      }
      $('notice').hidden=true;
      content.scrollTop=previousTop;
      if(name==='home')content.querySelector('.diary').scrollTop=agendaTop;
    }catch(e){
      $('notice').textContent=e.message==='auth'?authText:'Не удалось загрузить. Нажмите ↻ для повтора.';
    }finally{$('reload').disabled=false;}
    return;
  }
  try{
    if(!library||refresh||Date.now()-library.loaded>600000){ library=await request(); library.loaded=Date.now(); }
    $('state').textContent='Telegram · Каналов '+library.channels.length;
    const prev=$('channel').value;
    const names=new Set([...library.channels,...library.items.flatMap(i=>i.sources.map(s=>s.channel))]);
    $('channel').replaceChildren(new Option('Все каналы',''),...Array.from(names).sort().map(ch=>new Option('@'+ch,ch)));
    if(names.has(prev))$('channel').value=prev;
    if(changed)reset();
    if(name==='settings'){prefs();$('prefs').hidden=false;}
    else{redraw();$('feed').hidden=false;}
    $('notice').hidden=true;
    content.scrollTop=previousTop;
  }catch(e){
    $('notice').textContent=e.message==='auth'?authText:'Ошибка загрузки. Нажмите ↻ для повтора.';
  }finally{$('reload').disabled=false;}
}
for(const id of ['home','analytics','partners','trends']){
  const b=btn(null,()=>id==='partners'&&!editing?goPartners('all'):switchTab(id));b.dataset.tab=id;b.append(icon(id),tabs[id]);$('tabs').append(b);
}
for(const id of trendIds){
  const b=btn(id==='settings'?null:id==='trends'?'Топ':tabs[id],()=>switchTab(id));
  if(id==='settings'){b.append(icon('settings'));b.setAttribute('aria-label','Настройки трендов');}
  b.dataset.tab=id;$('trendTabs').append(b);
}
$('reload').replaceChildren(icon('refresh'));
$('reload').onclick=()=>switchTab(tab,true);
$('tune').append(icon('funnel'));
$('tune').onclick=()=>{
  $('filters').hidden=!$('filters').hidden;
  $('tune').classList.toggle('active',!$('filters').hidden);
  $('tune').setAttribute('aria-expanded',String(!$('filters').hidden));
};
for(const id of ['order','range','channel','length','unused'])$(id).onchange=redraw;
$('search').oninput=redraw;
$('reset').onclick=()=>{reset();redraw();};
$('next').onclick=()=>{shown+=16;draw();};
const start=new URLSearchParams(location.search).get('tab')||app?.initDataUnsafe?.start_param;
switchTab(start==='crm'?'partners':Object.keys(tabs).includes(start)?start:'home');
