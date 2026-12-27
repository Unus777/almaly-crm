(() => { 'use strict';
// Расчёт юнит-экономики — копия calc() из ../app.py (формула 5 окт 2026). Меняешь одно — меняй и другое.
// cost — цена закупки за упаковку; в calc() берётся из настроек (RATES.cost6060M2 / cost60120M2, ₽ за м²) через packCost()
const FORMATS = {
  "60×60": { m2: 1.80, cost: 1602, floor: 1000, floorOpt: 1000 },
  "60×120": { m2: 1.44, cost: 1512, floor: 1300, floorOpt: 1265 },
};
const OPT_FROM_PACKS = 20, POSTING_FEE = 20, VAT = 0.22, EDGE_RUB_M2 = 50;

// Ставки расчёта «руб м2»: обновляются раз в месяц в Настройки → «Ставки расчёта ₽/м²» (localStorage "oz_rates").
// Проценты — от цены продавца (products[].price). Реклама ноября 2026 ≈ 6% от цены продавца (9,8% от реализации).
const RATES_KEY = "crm_rates_024";
const DEFAULT_RATES = {
  adPct: 3.0,           // реклама, % от цены продавца (после урезания CPC 15.12.2026: 72k -> 34k/нед)
  otherPct: 0.8,        // прочие удержания (логистика, штрафы, Premium…), % от цены продавца
  acquiringPct: 1.24,   // эквайринг, % от цены продавца
  minMarginPct: 5,      // минимальная маржа с м² после всех удержаний и закупки, % от цены продавца за м²
  cost6060M2: 890,      // закупка 60×60, ₽ за м² (1 602 ₽ за упаковку 1,8 м²)
  cost60120M2: 1050,    // закупка 60×120, ₽ за м² (1 512 ₽ за упаковку 1,44 м²)
};
let RATES = Object.assign({}, DEFAULT_RATES);
function cleanRates(o) {
  const out = Object.assign({}, DEFAULT_RATES);
  for (const k of Object.keys(DEFAULT_RATES)) {
    const v = o && o[k] !== "" && o[k] != null ? Number(String(o[k]).replace(",", ".")) : NaN;
    if (Number.isFinite(v) && v >= 0) out[k] = v;
  }
  return out;
}
function getRates() { return Object.assign({}, RATES); }
function setRates(o, persist = true) {
  RATES = cleanRates(o);
  if (persist) { try { localStorage.setItem(RATES_KEY, JSON.stringify(RATES)); } catch {} }
  return getRates();
}
function resetRates() {
  RATES = Object.assign({}, DEFAULT_RATES);
  try { localStorage.removeItem(RATES_KEY); } catch {}
  return getRates();
}
try { const saved = JSON.parse(localStorage.getItem(RATES_KEY) || "null"); if (saved) RATES = cleanRates(saved); } catch {}
const pctText = x => String(Math.round(x * 100) / 100).replace(".", ",");
// Закупка за упаковку из настройки «₽ за м²»
function packCost(fmt) {
  const f = FORMATS[fmt], perM2 = fmt === "60×120" ? RATES.cost60120M2 : RATES.cost6060M2;
  return Math.round(perM2 * f.m2 * 100) / 100;
}

function tileFormat(offerId, name) {
  const text = `${offerId} ${name}`.toLowerCase().replace(/[xх]/g, "×");
  if (offerId.includes("612") || text.includes("60×120")) return "60×120";
  if (offerId.includes("600") || text.includes("60×60")) return "60×60";
  return null;
}

function isFbsPosting(posting) {
  return !!(posting && (posting.tpl_integration_type === "ozon" ||
    (posting.delivery_method || {}).warehouse_id === 1020005035230080 ||
    (posting.delivery_method || {}).tpl_provider === "Доставка Ozon"));
}

// adRub: null/undefined — реклама по ставке из настроек (RATES.adPct от цены продавца); число — явная сумма в рублях
function calc(posting, prices, adRub = null, ppzFee = 0) {
  const lines = [];
  const t = { sales: 0, commission: 0, acquiring: 0, other: 0, cost: 0, m2: 0, packs: 0 };
  const fbs = isFbsPosting(posting);
  for (const p of posting.products) {
    const fmt = tileFormat(p.offer_id, p.name);
    if (!fmt) throw new Error(`Не плитка 60×60/60×120: ${p.offer_id} — расчёт ₽/м² не применим`);
    // /v3/posting/fbs/get отдаёт цену строкой, /v4/posting/fbs/list — объектом {amount, currency}
    const f = FORMATS[fmt], qty = p.quantity, price = parseFloat(p.price?.amount ?? p.price);
    const info = prices[p.offer_id] || {};
    const comms = info.commissions || {};
    const pct = (fbs ? comms.sales_percent_fbs : comms.sales_percent_rfbs) || comms.sales_percent_rfbs || comms.sales_percent_fbs || NaN;
    const boost = ((info.marketing_actions || {}).actions || [])
      .some(a => (a.title || "").toLowerCase().includes("бустинг"));
    const sales = price * qty;
    const line = { offer_id: p.offer_id, name: p.name, fmt, qty, price, m2: f.m2 * qty, price_m2: price / f.m2,
      pct, boost, sales, commission: sales * pct / 100, acquiring: sales * RATES.acquiringPct / 100, other: sales * RATES.otherPct / 100, cost: packCost(fmt) * qty };
    lines.push(line);
    for (const k of ["sales", "commission", "acquiring", "other", "cost", "m2"]) t[k] += line[k];
    t.packs += qty;
  }
  t.fee = POSTING_FEE;
  t.ad = adRub == null ? t.sales * RATES.adPct / 100 : Number(adRub) || 0;
  t.balance = t.sales - t.commission - t.acquiring - t.other - t.ad - POSTING_FEE;
  t.vat_out = t.sales * VAT / (1 + VAT);
  t.vat_in_commission = t.commission * VAT / (1 + VAT);
  t.vat_in_cost = t.cost * VAT / (1 + VAT);
  // входной НДС 22/122 — с комиссии, закупки, рекламы и прочих удержаний (подтверждено владельцем 15.12.2026); эквайринг и сбор за отправление — без НДС
  t.vat_in_ad = t.ad * VAT / (1 + VAT);
  t.vat_in_other = t.other * VAT / (1 + VAT);
  t.vat = Math.max(0, t.vat_out - t.vat_in_commission - t.vat_in_cost - t.vat_in_ad - t.vat_in_other);
  t.payout = t.balance - t.vat;
  t.ppz_fee = Number(ppzFee) || 0;
  t.profit = t.payout - t.cost - t.ppz_fee;
  t.payout_clean = t.payout - t.ppz_fee;
  t.payout_m2 = t.payout_clean / t.m2;
  t.profit_m2 = t.profit / t.m2;
  // «руб м2» = на руки с м² после комиссии, эквайринга, прочих удержаний, рекламы и НДС, до закупки.
  // Маржа с м² = «руб м2» − закупка за м². Флаги: убыток / ниже минимума (RATES.minMarginPct от цены продавца за м²).
  t.cost_m2 = t.cost / t.m2;
  t.margin_m2 = t.payout_m2 - t.cost_m2;
  t.min_margin_m2 = t.sales / t.m2 * RATES.minMarginPct / 100;
  t.margin_flag = t.margin_m2 < 0 ? ["loss", "⚠️ убыток"]
    : t.margin_m2 < t.min_margin_m2 ? ["low", `⚠️ маржа ниже ${pctText(RATES.minMarginPct)}%`] : null;

  const fmts = new Set(lines.map(l => l.fmt));
  const opt = t.packs >= OPT_FROM_PACKS;
  t.floor = Math.max(...[...fmts].map(x => opt ? FORMATS[x].floorOpt : FORMATS[x].floor));
  t.opt = opt && fmts.has("60×120");
  t.status = t.payout_m2 < t.floor ? ["red", "🔴 Ниже порога"]
    : t.payout_m2 < t.floor + EDGE_RUB_M2 ? ["yellow", "🟡 На грани порога"] : ["green", "🟢 Выше порога"];

  const prr = posting.prr_option || {};
  t.delivery = parseFloat(posting.delivery_price || 0);
  t.lift = parseFloat(prr.price || 0);
  t.lift_note = ({ lift: "лифт", stairs: "без лифта" })[prr.code] || prr.code || "";
  if (prr.floor) t.lift_note += `, этаж ${prr.floor}`;
  t.is_fbs = fbs;
  return [lines, t];
}

// «Керамогранит Джозефина Полиш 60х60 глянцевый…» → «Керамогранит Джозефина Полиш 60х60»
function shortName(name) {
  const m = name.match(/^.*?60\s*[xх×]\s*(?:120|60)/i);
  return m ? m[0] : name;
}

// Текст для кнопки «Скопировать»: блок на каждый товар отправления.
// ponytail: товар считается как отдельное отправление (сбор 20 ₽ на каждый) — расхождение копейки на м² в смешанных заказах
function copyText(posting, prices) {
  return posting.products.map(p => {
    const [, t] = calc({ ...posting, products: [p] }, prices);
    const flag = t.margin_flag ? "\n" + t.margin_flag[1] : "";
    return `${p.quantity} уп, ${p.offer_id}\n${shortName(p.name)}\n${Math.round(t.payout_m2)} руб м2 (после НДС)${flag}\nпродажа озон`;
  }).join("\n\n");
}

const make=(tag,txt='',cls='')=>{
  const e=document.createElement(tag);e.className=cls;e.textContent=txt;return e;
};
const asRub=n=>n.toLocaleString('ru-RU',{maximumFractionDigits:2})+' ₽';
const asMeter=n=>n.toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2})+' ₽/м²';
const known=n=>typeof n==='number' ? Number.isFinite(n) :
  typeof n==='string' && n.trim()!=='' && Number.isFinite(Number(n));
function amountLine(box,label,value){
  const line=make('div',label);
  line.append(make('b',value));
  box.append(line);
}
function economics(host,e,channel){
  const area=Number(e.area);
  const hasArea=known(e.area)&&area>0;
  const status={actual:'Расчёт',estimate:'Прогноз',missing:'Неполные данные'}[e.status];
  if(!status)return;
  const section=make('section','','economy036');
  const totals=make('section','','unit024-result');
  totals.append(make('strong',status+(hasArea?' · '+area.toLocaleString('ru-RU')+' м²':'')));
  const payout=[e.status==='actual'?'По начислениям':'После площадки',e.payout];
  const sameNet=channel==='Яндекс Маркет'&&known(e.payout)&&Number(e.net)===Number(e.payout);
  const net=['Прогноз до закупки',sameNet?null:e.net];
  const profit=['Прогноз прибыли',e.profit];
  if(hasArea){
    // Divide integer kopecks by thousandths of m² so 1000.26 / 7.2 rounds to 138.93.
    const areaMilli=Math.round(area*1000);
    for(const [label,value] of [payout,net,profit]){
      if(!known(value))continue;
      const perMeter=Math.round(value*100)*10/areaMilli;
      if(Number.isFinite(perMeter))amountLine(totals,label,asMeter(perMeter));
    }
  }
  section.append(totals);
  const reason=e.reason||(!hasArea?'Не указана площадь заказа.':
    !known(e.profit)?'Для расчёта прибыли нужны все расходы.':'');
  if(reason)section.append(make('p',reason,'s20-note'));
  const details=make('details','','s20-lines');
  const amounts=make('section','','unit024-result');
  const expense=value=>known(value)?-Number(value)||0:null;
  const lines=Array.isArray(e.details)?e.details.filter(i=>i?.label&&known(i.amount)):[];
  const rows=[],other=[];
  // A confirmed marketplace breakdown includes the sale, which can differ from the seller price.
  if(e.status!=='actual'||!lines.length)rows.push(['Продажи',e.sales]);
  for(const item of lines){
    const target=item.label.startsWith('Прочие · прогноз')?other:rows;
    target.push([item.label,item.amount]);
  }
  if(!lines.length)rows.push(['Удержания площадки',expense(e.fees)]);
  rows.push(payout,...other,['Реклама',expense(e.ads)],['НДС',expense(e.vat)],net,
    ['Закупка',expense(e.cost)],['Доход от доставки',e.deliveryIncome],
    ['Выплата курьеру',expense(e.deliveryCost)],profit);
  for(const [label,value] of rows){
    if(!known(value))continue;
    amountLine(amounts,label,asRub(Number(value)));
  }
  if(amounts.childElementCount){
    details.append(make('summary','Суммы за весь заказ'),amounts);
    section.append(details);
  }
  host.append(section);
}
function calculator(host,r){
  const products=r.items.map((v,i)=>({offer_id:String(v.offer||''),name:v.name||'',quantity:Number(v.qty),price:Number(r.unit024[i]?.[0])}));
  const root=make('details','','unit024');
  const box=make('div','','unit024-grid'),inputs=[];
  const total=make('div','','unit024-result'),copy=make('button','Скопировать расчёт','btn sm');
  root.append(make('summary','Ozon · ручной прогноз'),make('p','Цена взята из заказа. Ставки и закупка — допущения для расчёта. Изменения не влияют на заказ.','s20-note'),box,total,copy);
  host.append(root);
  function input(label,value,max){
    const l=make('label',label),n=make('input');
    n.type='number';n.step='any';n.min='0';n.inputMode='decimal';n.required=true;
    if(max)n.max=max;n.value=value??'';l.append(n);box.append(l);inputs.push(n);return n;
  }
  const prices={},fields={};
  products.forEach((v,i)=>{
    const pct=r.unit024[i]?.[1];
    if(!Object.hasOwn(prices,v.offer_id))Object.defineProperty(prices,v.offer_id,{value:input('Комиссия '+v.offer_id+' (%)',pct,100),enumerable:true});
  });
  const labels={cost6060M2:'Закупка 60×60 (₽/м²)',cost60120M2:'Закупка 60×120 (₽/м²)',adPct:'Реклама (%)',otherPct:'Прочие (%)',acquiringPct:'Эквайринг (%)',minMarginPct:'Мин. маржа (%)'};
  for(const [k,text] of Object.entries(labels))fields[k]=input(text,getRates()[k],k.endsWith('Pct')?100:null);
  // Клиентская доставка и выплата курьеру учитываются отдельно от стоимости товара.
  const economy=r.economy036;
  const income=!r.fbs&&input('Доход от доставки и подъёма (₽)',economy?.deliveryIncome);
  const delivery=!r.fbs&&input('Выплата курьеру (₽)',economy?.deliveryCost??r.trip024?.pay);
  if(!r.fbs)income.required=delivery.required=false;
  let clip='';
  function update(){
    copy.disabled=true;total.replaceChildren();
    if(inputs.some(n=>!n.checkValidity())||Object.values(prices).some(n=>+n.value<=0)){
      total.textContent='Уточните ставки. Без комиссии прогноз не рассчитывается.';return;
    }
    const posting={products,tpl_integration_type:r.fbs?'ozon':'non_integrated'};
    const rates=Object.fromEntries(Object.entries(prices).map(([k,v])=>[k,{commissions:{sales_percent_rfbs:+v.value,sales_percent_fbs:+v.value}}]));
    const prev=getRates();
    try{
      setRates(Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,v.value])),false);
      if(!products.length||products.some(p=>!(p.price>0&&p.quantity>0)))throw Error('Нет цены или количества для расчёта.');
      const withTrip=!r.fbs&&known(income.value)&&known(delivery.value);
      const [lines,t]=calc(posting,rates,null,withTrip?+delivery.value-Number(income.value):0);
      if(economy&&(!known(economy.area)||Number(economy.area)<=0||Math.abs(Number(economy.area)-t.m2)>0.001)){
        throw Error('Уточните площадь заказа и количество упаковок.');
      }
      if(!Number.isFinite(t.profit_m2))throw Error('Проверьте цены.');
      const complete=r.fbs||withTrip;
      total.append(make('strong','На руки '+asMeter(t.payout_m2)+(complete?' · прибыль '+asMeter(t.profit_m2):' · без доставки')));
      if(!complete)total.append(make('p','Для прогноза прибыли укажите доход от доставки и выплату курьеру. Если суммы нет, введите 0.','s20-note'));
      total.append(make('div',t.packs+' уп. · '+t.m2.toLocaleString('ru-RU')+' м² · '+(t.margin_flag?.[1]||t.status[1])));
      for(const [label,k] of [['Продажи','sales'],['Комиссия','commission'],['Эквайринг','acquiring'],['Реклама','ad'],['Прочие','other'],['Сбор','fee'],['НДС','vat'],['Закупка','cost']]){
        amountLine(total,label,asRub(t[k]));
      }
      if(withTrip){
        amountLine(total,'Доход от доставки',asRub(+income.value));
        amountLine(total,'Выплата курьеру',asRub(+delivery.value));
      }
      if(complete)amountLine(total,'Прогноз прибыли',asRub(t.profit));
      clip='Прогноз Ozon\n'+lines.map(p=>p.qty+' уп. '+p.offer_id+' · '+shortName(p.name)).join('\n')+'\n'+total.firstChild.textContent+(complete?'\nПрогноз прибыли '+asRub(t.profit):'');
      copy.disabled=false;
    } catch(e){total.textContent=e.message;}finally{setRates(prev,false)}
  }
  box.oninput=update;update();
  copy.onclick=async()=>{try{await navigator.clipboard.writeText(clip);showToast('Скопировано')}catch{showToast('Браузер запретил копирование')}};
}
window.logistics024=(card,r)=>{
  const panel=make('section','','l024');
  const info=r.trip024||{},fields=card.querySelector('.s20-fields');
  for(const [k,label] of Object.entries({ext:'Добавочный',foreman:'Прораб',instruction:'Клиент и адрес',unload:'Разгрузка',ack:'Принято',agreed:'Согласовано',travel:'В пути',onSite:'На месте',driverNote:'Курьер',transfer:'Передача',returnNote:'Клиент предупреждён',closedAt:'Доставлено',price:'Доставка дилера',amount:'Доставка',lift:'Подъём',pay:'Курьеру',cash:'Получить наличными',cashDone:'Наличные сданы',returnPrice:'Забор возврата'})){
    if(!info[k]||info[k]==='0')continue;
    const value=['price','amount','lift','pay','cash','returnPrice'].includes(k)&&Number.isFinite(Number(info[k]))?asRub(Number(info[k])):info[k];
    fields.append(make('dt',label),make('dd',value));
  }
  const note=text=>panel.append(make('p',text,'s20-note'));
  if(r.fbs)note('Склад FBS · Забирает Ozon. В маршрут курьера не входит.');
  if(r.fbs&&r.different&&r.routeStatus)note('Статус старой доставки — '+r.routeStatus+'. Сверьте отмену с Ozon.');
  if(r.crmOrderId&&['Ozon','Яндекс Маркет'].includes(r.channel))note('Заказ связан с CRM. Управление рейсом остаётся в доставке.');
  if(r.conditional)note('Ozon подтвердил условную доставку.');
  if(r.early)note('В Ozon закрыт заранее. Требуется фактическое вручение.');
  if(r.fromPdf)note('Состав и вес из PDF 1С.'+(r.sheetPacks?' В доставке указано '+r.sheetPacks:''));
  if(r.inferredCb)note('Номер прочитан из PDF. Проверьте накладную перед выездом.');
  if(r.invoiceReview)note(r.invoiceReview);
  if(['director','operations','yunus'].includes(state.me.board.profile)&&['Ozon','Яндекс Маркет'].includes(r.channel)){
    if(r.economy036)economics(panel,r.economy036,r.channel);
    if(r.channel==='Ozon'&&r.unit024&&r.items?.length)calculator(panel,r);
  }
  if(!state.me.board.courierPoolEnabled&&!r.pool&&!document.body.classList.contains('cabinet-readonly')&&!r.fbs&&r.active&&!r.different&&!r.crmOrderId&&['Ozon','Яндекс Маркет'].includes(r.channel)&&['director','operations','yunus'].includes(state.me.board.profile)&&r.items?.length){
    const btn=make('button','Оформить в CRM','btn sm');
    btn.onclick=async()=>{
      if(!confirm('Связать отправление '+r.number+' с заказом CRM? Рейс, оплата и отправка курьеру не создаются.'))return;
      btn.disabled=true;
      const epoch=Api.getSessionEpoch();
      try{
        const result=await Api.req('POST','/api/company/board/'+encodeURIComponent(r.id)+'/connect',{});
        if(epoch!==Api.getSessionEpoch())return;
        closeModal();
        if(await syncFromLiveApi({silent:true})&&epoch===Api.getSessionEpoch())window.companyOpenOrder(result.id);
      }catch{if(epoch===Api.getSessionEpoch()){showToast('Обновите список и проверьте состав заказа. Повторное оформление защищено от дублей.');btn.disabled=false}}
    };
    card.querySelector('.s20-actions').append(btn);
  }
  if(panel.childElementCount)card.querySelector('.s20-actions').before(panel);
};
})();
