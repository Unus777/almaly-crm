(() => {
'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const join = (...a) => a.filter(Boolean).join(' · ');
const msk = s => new Date(s.replace(' UTC','Z').replace(' ','T')).toLocaleString('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
const day = d => d && d.split('-').reverse().join('.');
const readable = s => ({done:'Выполнена',work:'В работе',new:'Новая',cancel:'Отменена',cancelled:'Отменён',delivered:'Доставлен',delivering:'В пути',awaiting_packaging:'Ожидает сборки',awaiting_deliver:'Ожидает отгрузки',arbitration:'Спор',driver_pickup:'У курьера'})[s] || s;
const portal = r => r.channel === 'Заявки';
const logistics = {
  'Все заказы': r => !portal(r),
  'В доставке': r => r.delivery,
  'Ozon': r => r.channel === 'Ozon',
  'Дилеры': r => r.channel === 'Дилеры',
  'Заявки портала': portal,
  'Возвраты': r => r.channel === 'Возвраты',
  'Сверить': r => r.different
};
let sections={}, journals={}, profile='', account, hint='', revision='', busy=false, epoch=0;
const profilePath = path => path+'?profile='+encodeURIComponent(profile);
const canOzon=()=>['director','operations','yunus'].includes(profile);
const sessionHeaders = ['Дата','№ заказа','Тип','Категория','Источник','м²','Способ оплаты','Приход','Расход','Сейф'];
function populate(data) {
  hint=data.note||'';
  journals={};
  if(data.clients?.length)journals['База клиентов']={columns:['Организация','Контакт','Телефон','Адрес','Менеджер'],entries:data.clients};
  if(data.stock?.length)journals['Остатки']={columns:['Артикул','Название','Формат','Покрытие',...(['tver','warehouse2'].includes(profile)?['Тверь','Резерв Тверь']:['Москва','Тверь','Резерв Москва','Резерв Тверь'])],entries:data.stock};
  if(data.tasks?.length||['sales','sales2','coordinator','office'].includes(profile))
    journals['Поручения']={columns:['Дата','Поручение','Срок','Ответственный','Статус'],entries:data.tasks.slice().reverse()};
  if(data.warehouse?.length||['warehouse','warehouse2'].includes(profile))
    journals['Отгрузки']={columns:['Дата','№ заказа','Собран','Отгружен'],entries:data.warehouse.slice().reverse()};
  for (const [k,v] of Object.entries(data.books||{})) {
    journals['Касса · '+k]={columns:sessionHeaders, entries:v.slice().reverse(),period:data.month};
  }
  sections={};
  for (const [label,test] of Object.entries(logistics)){
    if(!['director','operations'].includes(profile) && !rows.some(test)) continue;
    if(['courier','courier2'].includes(profile)&&label!=='Все заказы')continue;
    if(profile==='yunus' && !['Ozon','Сверить'].includes(label))continue;
    if(['coordinator','office'].includes(profile)&&!['Дилеры','Заявки портала'].includes(label))continue;
    sections[label]=test;
  }
  for(const key of Object.keys(journals)) sections[key]=null;
  if(!Object.keys(sections).length) sections['Все заказы']=logistics['Все заказы'];
  if(!(section in sections))section=Object.keys(sections)[0];
}
function journal(j){
  const q=$('query').value.toLowerCase().trim();
  const phone=section==='База клиентов' && /^[+\s()\d-]+$/.test(q) ? q.replace(/\D/g,'') : '';
  const records=j.entries.filter(r=>!q||r.join(' ').toLowerCase().includes(q)||
    (phone.length>=4 && r[2].replace(/\D/g,'').includes(phone)));
  const indices=j.columns.map((_,i)=>i).filter(i=>j.entries.some(r=>r[i]) || !j.entries.length);
  $('journal').innerHTML='<div class="summary">'+esc(join(j.period,'Строк '+records.length))+'</div>'+
    (records.length?'<table><thead><tr>'+indices.map(i=>'<th>'+esc(j.columns[i])+'</th>').join('')+'</tr></thead><tbody>'+
    records.map(r=>'<tr>'+indices.map(i=>'<td>'+esc(r[i]||'—')+'</td>').join('')+'</tr>').join('')+'</tbody></table>':
    '<p>'+(q?'Поиск не дал результатов.':j.period?'В журнале за этот месяц записей нет.':'Подтверждённых записей пока нет.')+'</p>');
}
let token = sessionStorage.getItem('access'), rows = [], visible = [], section='Все заказы', mode='all', current, camera, selectedPin, toastTimer;
const launch = location.hash.slice(1);
if (launch) history.replaceState(null,'','/');
function message(text) {
  $('toast').textContent = text; $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer=setTimeout(() => $('toast').hidden=true,5000);
}
function exit() {
  token = ''; sessionStorage.clear(); $('desk').remove(); $('pane-map').remove();
  location.replace('/');
}
async function get(path, key) {
  const res=await fetch(path.startsWith("/pdf/")?profilePath(path):path,{headers:key ? {'X-Launch':key}:{Authorization:'Bearer '+token},cache:'no-store',redirect:'error',credentials:'omit'});
  if (res.status===401 && !key) exit();
  if (!res.ok) throw new Error(String(res.status));
  if (res.status===204) return;
  return path.startsWith('/pdf/') ? res.blob() : res.json();
}
function stamp(data) {
  const old=Date.now()-Date.parse(data.sheetsAt)>90*60000;
  const staleOzon=data.ozonError || Date.now()-Date.parse(data.ozonAt)>30*60000;
  $('stamp').innerHTML=$('times').innerHTML='Таблицы · '+esc(msk(data.sheetsAt))+
    (old?'<br><span class="warn">Снимок старше 90 мин</span>':'')+'<br>Проверка раз в час'+
    (canOzon()?'<br><br>Ozon · '+esc(msk(data.ozonAt))+'<br>Каждые 15 мин'+(staleOzon?'<br><span class="warn">Ожидает обновления</span>':''):'');
  $('refresh').hidden=$('reload').hidden=!canOzon();
}
function load(data) {
  rows=data.rows.sort((a,b)=> Number(b.active)-Number(a.active) ||
     (b.created||b.day||'').localeCompare(a.created||a.day||''));
  populate(data);
  stamp(data);
  revision=[profile,data.sheetsAt,data.ozonAt,data.ozonError].join();
  const names=[...new Set(rows.map(r=>r.driver).filter(Boolean))].sort();
  const driver=$('driver').value;
  $('driver').innerHTML='<option value="">Все курьеры</option><option value="-">Без курьера</option>'+names.map(n=>'<option>'+esc(n)+'</option>').join('');
  if (names.includes(driver)||driver==='-') $('driver').value=driver;
  $('nav').innerHTML=$('mobile').innerHTML='';
  for (const [label,test] of Object.entries(sections)) {
    const n=test?rows.filter(test).length:journals[label].entries.length;
    $('nav').innerHTML+='<button data-section="'+label+'" class="'+(label==='Сверить'?'warn':'')+'">'+label+'<span>'+n+'</span></button>';
    $('mobile').append(new Option(label+' · '+n,label));
  }
  $('gate').hidden=true; $('desk').hidden=false;
  filter();
}
function matches(r,q) {
  if (!q) return true;
  const text=[r.number,r.cb,r.address,r.phone,r.name,r.person,r.driver,r.packs,r.doc?.name,r.status,readable(r.market),...r.items.flatMap(i=>[i.name,i.art,i.offer])].join(' ').toLowerCase();
  return text.includes(q) || (q.replace(/\D/g,'').length>=4 && /^[+\s()\d-]+$/.test(q) && String(r.phone||'').replace(/\D/g,'').includes(q.replace(/\D/g,'')));
}
function filter() {
  if(!section)return;
  const query=$('query').value.trim().toLowerCase(), driver=$('driver').value, date=$('day').value;
  $('mobile').value=section; $('title').textContent=section;
  $('driver').disabled=section==='Заявки портала';
  document.querySelectorAll('[data-section]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.section===section)));
  const j=journals[section];
  $('journal').hidden=!j;
  $('board').hidden=$('filters').hidden=$('driver').hidden=$('day').hidden=$('map').hidden=!!j;
  $('query').placeholder=j?'Поиск в таблице':'Номер, ЦБ, клиент, телефон, адрес, товар';
  if(j){
    $('hint').textContent=hint;
    $('hint').hidden=!hint;
    journal(j);return;
  }
  const base=rows.filter(r=>sections[section](r) && (!driver || (driver==='-' ? !r.driver : r.driver===driver)) && (!date||date===r.day) && matches(r,query));
  const groups={all:base,work:base.filter(r=>r.active),doc:base.filter(r=>r.doc)};
  document.querySelectorAll('[data-mode]').forEach(b=>{
    b.setAttribute('aria-pressed',String(b.dataset.mode===mode));
    b.textContent=({all:'Все',work:'В работе',doc:'С PDF'})[b.dataset.mode]+' '+groups[b.dataset.mode].length;
    b.hidden=b.dataset.mode==='doc' && section==='Заявки портала';
  });
  visible=groups[mode];
  const count=visible.filter(r=>r.pt).length;
  $('map').textContent='Карта · '+count; $('map').disabled=!count;
  $('hint').textContent=({'Заявки портала':'Заявки показаны отдельно. Связь с рейсом по названию клиента не устанавливается.',
    'Сверить':'Один из источников сообщает о вручении или отмене. Сравните статусы и время обновления.',
    'В доставке':'Все строки журнала доставки, включая завершённые.'})[section] || hint;
  $('hint').hidden=!$('hint').textContent;
  $('list').innerHTML=visible.map(r=>'<button class="row" data-id="'+r.id+'"><div class="top"><b>'+esc(r.number)+'</b><span class="'+(r.different?'warn':r.active?'active':'')+'">'+esc(r.different?'Сверить · '+readable(r.status):readable(r.status))+'</span></div><div>'+esc(r.address||r.name||r.items[0]?.name||'Адрес не указан')+'</div><div class="meta">'+esc(join(r.channel,r.cb,day(r.day),r.driver,r.doc&&'PDF'))+'</div></button>').join('') || '<p>По этим условиям ничего нет. Попробуйте сбросить фильтры.</p>';
  $('list').scrollTop=0;
  detail(visible.find(r=>r.id===current)||visible[0]);
}
function detail(r) {
  current=r?.id;
  document.querySelectorAll('.row').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.id===current)));
  if (!r) { $('detail').innerHTML=''; $('board').classList.remove('opened'); return; }
  const fields=[
    [portal(r)?'Заявка':r.delivery?'Доставка':'',r.delivery||portal(r)?readable(r.status):''],
    ['Ozon',readable(r.market)],['Накладная',r.cb],['Курьер',r.driver],
    [portal(r)?'Отгрузка':'Доставка на',join(day(r.day),r.window)],
    [portal(r)?'Получена':r.delivery?'Передан':'Создан',day(r.created)],
    ['Заказчик',r.name],['Контакт',r.person],['Телефон',r.phone],['Способ',r.method],
    ['Адрес',r.address],['Оплата',r.payment],['Упаковки',r.packs]];
  $('detail').innerHTML='<button id="back">← К списку</button><small>'+esc(portal(r)?'Дилерский портал':r.channel)+'</small><h2>'+esc(r.number)+'</h2>'+
    (r.different?'<p class="warn">Статусы расходятся</p>':'')+
    (!r.delivery&&r.market?'<p>Совпадений в журнале доставки нет</p>':'')+
    '<dl>'+fields.filter(([,v])=>v).map(([k,v])=>'<div><dt>'+esc(k)+'</dt><dd>'+esc(v)+'</dd></div>').join('')+'</dl>'+
    (r.doc?'<button id="pdf" class="primary">Скачать PDF</button>':'')+(r.pt?'<button id="locate">На карте</button>':'')+
    (r.items.length?'<p>Позиции · '+r.items.length+'</p>':'')+
    r.items.map(i=>'<div class="item"><b>'+esc(i.name||i.art||i.offer)+'</b><p>'+esc(join(i.art||i.offer,i.format,i.qty&&'Кол-во '+i.qty,i.packs&&i.packs+' уп.',i.sqm&&i.sqm+' м²',i.kg&&i.kg+' кг',i.wh))+'</p></div>').join('');
  $('detail').scrollTop=0;
  $('back').onclick=()=>$('board').classList.remove('opened');
  if (r.pt) $('locate').onclick=()=>openMap(r);
  if (r.doc) $('pdf').onclick=async e=>{
    const before=epoch;
    const button=e.target; button.disabled=true; button.textContent='Загрузка…';
    try {
      const file=await get('/pdf/'+r.id);
      if(!token || before!==epoch) return;
      const link=document.createElement('a'); link.href=URL.createObjectURL(file); link.download='Алмалы-'+String(r.number).replace(/[^\w-]/g,'')+'.pdf'; link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    } catch { message('PDF недоступен. Возможно, файл заменён или удалён.'); }
    finally {button.disabled=false; button.textContent='Скачать PDF';}
  };
}
function choose(id) {
  const r=visible.find(x=>x.id===id);
  if(!r) return;
  detail(r); $('board').classList.add('opened');
  $('list').querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest'});
}
function reset(next) {
  section=next||section; mode='all'; current=null;
  $('journal').scrollTo(0,0);
  $('query').value=$('driver').value=$('day').value='';
  filter();
}
$('nav').onclick=e=>{ const b=e.target.closest('button'); if(b) reset(b.dataset.section); };
$('mobile').onchange=e=>reset(e.target.value);
$('filters').onclick=e=>{if(e.target.dataset.mode){mode=e.target.dataset.mode;filter();}};
$('clear').onclick=()=>reset();
$('query').oninput=$('driver').onchange=$('day').onchange=filter;
$('list').onclick=e=>choose(e.target.closest('.row')?.dataset.id);

function closeMap() {
  $('pane-map').hidden=true; camera?.dispose(); camera=null;
  document.querySelector('.gmap').replaceWith(Object.assign(document.createElement('div'),{className:'gmap'}));
  $('pin').hidden=true;
}
function openMap(focus) {
  const pins=(focus?[focus]:visible).filter(r=>r.pt);
  if(!pins.length) return;
  $('pane-map').hidden=false;
  $('mapcount').textContent=focus?'Адрес заказа':pins.length+' из '+visible.length+' с координатами';
  const host=document.querySelector('.gmap');
  camera=window.companyOfflineMap(host);
  camera.update(pins.map(r=>({id:r.id,pt:r.pt,addr:r.address||r.number,color:r.different?'#b76205':r.active?'#078465':'#3456bf'})));
  function point(r) {
    selectedPin=r.id; camera.focus(r.id,false);
    $('pin').hidden=false;
    $('pin').textContent=join(r.number,r.driver,r.address,'Открыть →');
  }
  if(focus) point(focus);
  host.onclick=e=>{
    const id=e.target.closest('[data-pin]')?.dataset.pin;
    if(id) point(pins.find(r=>r.id===id));
    else { $('pin').hidden=true; camera.focus(null); }
  };
}
$('map').onclick=()=>openMap();
$('pin').onclick=()=>{closeMap();choose(selectedPin);};
$('closeMap').onclick=closeMap;
$('plus').onclick=()=>camera.zoom(.7); $('minus').onclick=()=>camera.zoom(-.7); $('fit').onclick=()=>camera.fit();
document.onkeydown=e=>{if(e.key==='Escape'){if(camera)closeMap();else $('board').classList.remove('opened');}};
$('lock').onclick=async()=>{ $('desk').hidden=true; try {await get('/lock');}catch{}finally{exit();} };
$('refresh').onclick=$('reload').onclick=async()=>{
  $('refresh').disabled=$('reload').disabled=true;
  try {
    const before=epoch; const data=await get(profilePath('/refresh')); if(before!==epoch)return;
    if(camera) closeMap();
    load(data); message('Ozon обновлён. Дата снимка таблиц указана отдельно.');
  } catch(e) {message(e.message==='429'?'Обновление доступно раз в минуту.':'Не удалось обновить Ozon. Показаны предыдущие данные.');}
  finally { $('refresh').disabled=$('reload').disabled=false; }
};
window.onpageshow=e=>{ if(e.persisted) location.reload(); };
async function changeProfile(id){
  const before=++epoch;
  busy=true;
  if(camera)closeMap();
  $('board').classList.remove('opened');
  $('query').value=$('driver').value=$('day').value='';
  for(const k of ['detail','list','journal','nav','mobile','pin','hint'])$(k).replaceChildren();
  $('driver').replaceChildren();
  $('journal').scrollTo(0,0);
  rows=[]; visible=[]; current=null; mode='all'; section=''; profile=id;
  $('profile').value=id; $('title').textContent='Загрузка…';
  sessionStorage.setItem('profile',id);
  try{
    const data=await get(profilePath('/data'));
    if(epoch===before) load(data);
  }catch{if(epoch===before)exit();}
  finally{if(epoch===before)busy=false;}
}
async function start(){
  if(!launch&&!token) return;
  try {
    if(launch) {
      const session=await get('/enter',launch);
      token=session.session; sessionStorage.setItem('access',token);
    }
    account=await get('/session');
    for (const [id,label] of Object.entries(account.profiles)) $('profile').append(new Option(label,id));
    $('profile').disabled=account.role!=='owner';
    $('profile').onchange=()=>changeProfile($('profile').value);
    const saved=sessionStorage.getItem('profile');
    await changeProfile(Object.hasOwn(account.profiles,saved)?saved:$('profile').value);
    const check=async()=>{
      if(busy||document.hidden) return;
      const before=epoch;
      try{
        const data=await get(profilePath('/data'));
        if(before!==epoch)return;
        stamp(data);
        if(revision===[profile,data.sheetsAt,data.ozonAt,data.ozonError].join())return;
        const oldPins=camera && JSON.stringify(visible.filter(r=>r.pt));
        const pos=['list','detail','journal'].map(k=>[$(k),$(k).scrollTop,$(k).scrollLeft]);
        load(data);
        if(camera && oldPins!==JSON.stringify(visible.filter(r=>r.pt))){
          closeMap();
          if(visible.some(r=>r.pt))openMap();
        }
        for(const [el,y,x] of pos){el.scrollTop=y;el.scrollLeft=x;}
      }catch{message('Не удалось получить новые данные. Проверьте время снимка.');}
    };
    setInterval(check,60000);
    document.addEventListener('visibilitychange',()=>{if(!document.hidden) check();});
  } catch (e) {
    $('message').textContent=e.message==='401'?'Этот вход уже использован. Снова откройте «Заказы Алмалы.command».':'Не удалось открыть данные. Проверьте локальный запуск.';
  }
}
start();
})();
