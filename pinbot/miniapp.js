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
$('reload').onclick=load;
document.querySelectorAll('[data-days]').forEach(b=>b.onclick=()=>{days=+b.dataset.days;limit=10;render();});
app?.ready();
app?.expand();
load();
