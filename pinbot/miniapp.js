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
let data, days = 7, limit = 10;
const fields = {clicks:'Клики по пинам', outbound:'Переходы по ссылке', saves:'Сохранения', ctr:'CTR переходов'};
function sum(items, field) {
  const values = items.map(p => p[field]).filter(Number.isFinite);
  return values.length ? values.reduce((a,b) => a+b,0) : null;
}
function render() {
  const dates = Array.from({length:days},(_,i) =>
    new Date(Date.parse(data.today+'T00:00:00Z')-(days-i-1)*86400000).toISOString().slice(0,10));
  const account = $('account').value;
  const pins = data.pins.filter(p => (!account || p.account_id === account) && p.time >= dates[0]);
  document.querySelectorAll('[data-days]').forEach(b=>b.setAttribute('aria-pressed',String(+b.dataset.days===days)));
  $('count').textContent = 'Пины · '+fmt(pins.length);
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
  $('cards').replaceChildren(...Object.entries(fields).map(([field,label])=>{
    const value = field==='ctr' ? (base ? fmt(+(sum(pairs,'outbound')*100/base).toFixed(2))+'%' : '—') : fmt(sum(pins,field));
    const box = el('div',null,'box');
    box.append(el('small',label),el('strong',value));
    return box;
  }));
  const sort = $('sort').value;
  let rows = pins;
  if (!['new','best'].includes(sort)) {
    const groups = new Map();
    for(const p of pins) {
      const key = p[sort] || 'Без названия';
      if (!groups.has(key)) groups.set(key,[]);
      groups.get(key).push(p);
    }
    rows = Array.from(groups,([title,ps])=>({title,group:'Пины · '+ps.length,
      impressions:sum(ps,'impressions'),saves:sum(ps,'saves'),clicks:sum(ps,'clicks'),outbound:sum(ps,'outbound')}));
  }
  if (sort!=='new') rows.sort((a,b)=>(b.impressions??-1)-(a.impressions??-1));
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
    return block;
  }));
  if(!rows.length) $('list').textContent='За этот период пинов нет.';
  $('more').hidden=rows.length<=limit;
}
async function load() {
  document.querySelector('h1').textContent='Пин · Аналитика';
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
    $('notice').textContent=e.message==='auth'?'Откройте дашборд из личного чата с ботом командой /dashboard. Вход доступен владельцу в течение 15 минут.':'Отчёт временно недоступен. Нажмите ↻, чтобы повторить.';
  } finally { $('reload').disabled=false; }
}
$('more').onclick=()=>{limit+=10;render();};
$('account').onchange=$('sort').onchange=()=>{limit=10;render();};

document.querySelectorAll('[data-days]').forEach(b=>b.onclick=()=>{days=+b.dataset.days;limit=10;render();});
app?.ready();
app?.expand();

const paths = {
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
const tabs={analytics:'Пины',trends:'Тренды',fresh:'Новые',saved:'Избранное',settings:'Настройки'};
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
async function switchTab(name,refresh=false){
  if($('reload').disabled && tab) return;
  const changed=tab!==name;
  tab=name;
  for(const b of $('tabs').children)b.setAttribute('aria-current',String(b.dataset.tab===tab));
  $('tabs').hidden=!app?.initData;
  $('prefs').hidden=$('feed').hidden=$('report').hidden=true;
  window.scrollTo(0,0);
  if(name==='analytics')return load();
  $('reload').disabled=true;
  $('notice').hidden=false;
  $('notice').textContent='Загружаем видео…';
  document.querySelector('h1').textContent=name==='trends'?'Видеотренды':name==='fresh'?'Новые видео':tabs[name];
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
  }catch(e){
    $('notice').textContent=e.message==='auth'?'Откройте /trends снова в личном чате с ботом. Вход действует 15 минут.':'Ошибка загрузки. Нажмите ↻ для повтора.';
  }finally{$('reload').disabled=false;}
}
for(const [id,title] of Object.entries(tabs)){
  const b=btn(null,()=>switchTab(id));b.dataset.tab=id;b.append(icon(id),title);$('tabs').append(b);
}
$('reload').onclick=()=>switchTab(tab,true);
$('tune').append(icon('settings'));
$('tune').onclick=()=>{
  $('filters').hidden=!$('filters').hidden;
  $('tune').classList.toggle('active',!$('filters').hidden);
  $('tune').setAttribute('aria-expanded',String(!$('filters').hidden));
};
for(const id of ['order','range','channel','length','unused'])$(id).onchange=redraw;
$('search').oninput=redraw;
$('reset').onclick=()=>{reset();redraw();};
$('next').onclick=()=>{shown+=16;draw();};
switchTab(new URLSearchParams(location.search).get('tab')==='trends'?'trends':'analytics');
