// Synthetic orders only. Exercise the same order drawer used by the board.
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium, webkit} = require('playwright');

(async () => {
  const engine = process.env.WEBKIT ? webkit : chromium;
  const browser = await engine.launch(engine === chromium ? {executablePath: process.env.CHROMIUM_PATH} : {});
  try {
    const page = await browser.newPage({offline: true, viewport: {width: 390, height: 844}});
    page.setDefaultTimeout(3000);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.setContent('<div id="modal" class="modal"><div id="modalBody"></div></div>');
    for (const f of ['web/app.css','unified/shell.css','unified/sources.css','unified/order-cue.css','unified/order-drawer.css'])
      await page.addStyleTag({path: path.join(__dirname, '..', f)});
    await page.evaluate(() => {
      window.state = {live:true, tab:'ordersFeed', orders:[], me:{board:{courierPoolEnabled:true}}};
      window.esc = s => String(s ?? '');
      window.getCaps = () => ({isLead:true,tabs:['orders']});
      window.closeModal = () => document.getElementById('modal').classList.remove('show');
    });
    for (const f of ['order-cue','sources','logistics024','order-drawer'])
      await page.addScriptTag({path:path.join(__dirname, '..', 'unified', f + '.js')});
    const render = (row, profile='director') => page.evaluate(({row,profile}) => {
      state.me.board.profile = profile;
      state.me.board.rows = [{id:'test',number:'TEST',active:true,status:'Новый',channel:'Ozon',...row}];
      openFeedOrder020('test');
    }, {row,profile});
    const result = page.locator('#modalBody .om-pay .economy036');
    const manual = page.locator('#modalBody .unit024');
    const compact = s => s.replace(/\s+/gu,' ').trim();
    const fit = () => page.evaluate(() => [...document.querySelectorAll('.om-scroll,.om-pay,.economy036,.unit024,.unit024-grid input')]
      .filter(el => el.clientWidth).every(el => el.scrollWidth <= el.clientWidth + 1));
    const actual = {status:'actual',area:'7.2',sales:16000,payout:8640,net:7200,profit:-360,cost:7560,
      vat:900,ads:540,fees:7360,deliveryIncome:null,deliveryCost:null,
      details:[{label:'Корректировка',amount:0},{label:'<b>Скидка</b>',amount:120}]};
    const ozon = {items:[{offer:'VHP600813',name:'Плитка',qty:10}],unit024:[[3861,51]],trip024:{amount:'2800'}};
    for (const width of [390,1280]) {
      await page.setViewportSize({width,height:844});
      await render({channel:'Яндекс Маркет',economy036:{...actual,net:8640,profit:1080,ads:null,vat:null,
        details:[{label:'Оплата товаров покупателем',amount:16000},{label:'Размещение',amount:-7360}]}});
      assert.match(compact(await result.innerText()),/По начислениям\s*1\s?200,00 ₽\/м².*Прогноз прибыли\s*150,00 ₽\/м²/);
      await result.locator('summary').click();
      assert.doesNotMatch(await result.innerText(),/Прогноз до закупки|Продажи/);
      assert.equal(compact(await result.innerText()).match(/8\s?640 ₽/g).length,1);
      await render({economy036:{...actual,details:[{label:'Реализация товара',amount:14160},
        {label:'Комиссия Ozon',amount:-5520},{label:'Прочие · прогноз 0,8%',amount:-128}],ads:412}});
      assert.ok(await result.isVisible());
      await result.locator('summary').click();
      const sums=compact(await result.locator('details').innerText());
      assert.doesNotMatch(sums,/Продажи|16\s?000 ₽/);
      assert.match(sums,/Реализация товара\s*14\s?160 ₽.*Комиссия Ozon\s*-5\s?520 ₽.*По начислениям\s*8\s?640 ₽.*Прочие.*-128 ₽.*Реклама\s*-412 ₽.*НДС\s*-900 ₽.*Прогноз до закупки\s*7\s?200 ₽/);
      await render({economy036:{status:'actual',area:7.2,payout:1000.26,profit:-1000.26,sales:2500,
        details:[{label:'SaleAmount',amount:1500.26},{label:'Комиссия',amount:-500}]}});
      assert.match(compact(await result.innerText()),/138,93 ₽\/м².*-138,93 ₽\/м²/);
      await result.locator('summary').click();
      assert.doesNotMatch(await result.innerText(),/Продажи/);
      await render({economy036:actual});
      assert.equal(await result.count(),1,'one marketplace economics card in the drawer');
      assert.equal(await manual.count(),0);
      const text = compact(await result.innerText());
      assert.match(text,/По начислениям\s*1\s?200,00 ₽\/м².*Прогноз до закупки\s*1\s?000,00 ₽\/м².*Прогноз прибыли\s*-50,00 ₽\/м²/);
      await result.locator('summary').click();
      assert.match(compact(await result.innerText()),/Корректировка\s*0 ₽.*<b>Скидка<\/b>/);
      assert.match(compact(await result.innerText()),/НДС\s*-900 ₽.*Закупка\s*-7\s?560 ₽/);
      assert.equal(await result.locator('b').filter({hasText:'Скидка'}).count(),0);
      assert.ok(await fit(), 'marketplace breakdown fits');
      await render({...ozon,economy036:{status:'estimate',area:18,payout:18000,net:null,profit:null,reason:'Нет данных о рекламе'}},'yunus');
      assert.equal(await result.count(),1);
      assert.equal(await manual.count(),1);
      const forecast = compact(await result.innerText());
      assert.match(forecast,/Прогноз.*1\s?000,00 ₽\/м².*Нет данных о рекламе/);
      assert.doesNotMatch(forecast,/Прибыль\s*0|На руки\s*0/);
      await manual.locator('summary').click();
      const delivery = manual.getByLabel('Выплата курьеру', {exact:false});
      const income = manual.getByLabel('Доход от доставки', {exact:false});
      assert.equal(await delivery.inputValue(),'');
      assert.equal(await income.inputValue(),'');
      const estimate = manual.locator('.unit024-result');
      assert.match(compact(await estimate.innerText()),/без доставки/i);
      await delivery.fill('900');
      assert.ok(await delivery.evaluate(el => document.activeElement===el),'editing preserves focus');
      assert.match(compact(await estimate.innerText()),/без доставки/i);
      await income.fill('1080');
      assert.match(compact(await estimate.innerText()),/937,49.*47,49/);
      assert.equal(compact(await result.innerText()),forecast);
      assert.ok(await fit(), 'manual forecast fits');
      await render({...ozon,economy036:{status:'missing',area:null,payout:null}},'operations');
      await manual.locator('summary').click();
      assert.match(await manual.locator('.unit024-result').innerText(),/Уточните площадь/);
      assert.ok(await manual.locator('button').isDisabled());
      await render({channel:'Яндекс Маркет',economy036:{status:'missing',area:null,payout:10,net:null,reason:'Не указана площадь'}});
      assert.match(await result.innerText(),/площадь/);
      assert.doesNotMatch(await result.innerText(),/₽\/м²|Infinity|NaN/);
      await render({economy036:{status:'actual',area:3,payout:0,profit:0,net:0}});
      assert.match(await result.innerText(),/0,00 ₽\/м²/);
      await render(ozon,'warehouse');
      assert.equal(await manual.count(),0);
      for (const profile of ['office','warehouse','courier','avito','manager']) {
        await render({...ozon,economy036:actual},profile);
        assert.equal(await result.count()+await manual.count(),0,profile);
      }
      await render({channel:'Дилеры',economy036:actual});
      assert.equal(await result.count(),0);
    }
    assert.deepEqual(errors,[]);
    console.log('Marketplaces · per m², missing values, access, courier costs and 390/1280px OK',engine.name());
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
