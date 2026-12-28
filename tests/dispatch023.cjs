/* Exercise the shipped dispatch template with synthetic orders, entirely offline. */
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    const page = await browser.newPage({offline:true});
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    page.setDefaultTimeout(4000);
    await page.route('**/*', route => {
      const file = new URL(route.request().url()).pathname.replace(/^\/company\//, '/');
      return route.fulfill({path:path.join(__dirname, '../unified', file)});
    });
    await page.goto('https://test.invalid/dispatch/index.html');
    await page.evaluate(() => {
      window.companyOpenOrder = id => window.selected = id;
      window.companyMap = ids => window.mapIds = ids;
      const today = todayIso();
      const before = addDaysIso(today,-1), after = addDaysIso(today,1);
      const order = (id, opts={}) => ({
        id:'ext-'+id,number:'TEST-'+id,channel:'Ozon',external:true,state:'new',
        delivery:false,created:before,address:'Тестовая улица, дом '+id,...opts
      });
      const trip = (id,day,courier,state='planned') => ({
        id:'ext-'+id,order_id:'ext-'+id,method:'courier',scheduled_on:day,
        courier_id:courier,courierName:courier,state
      });
      window.data = {
        orders:[
          ...[1,2,3,4,5].map(id=>order(id,{delivery:true})),
          order(6),order(7,{channel:'Яндекс Маркет'}),
          order(8,{state:'closed',rawStatus:'delivered',address:'Архивная, дом 8'}),
          order(9,{state:'cancelled',rawStatus:'cancelled'}),
          order(10,{delivery:true,state:'closed',rawStatus:'Доставлен'})
        ],
        shipments:[
          {...trip(1,today,'Курьер А'),lat:55.74,lng:37.62,number_1c:'ЦБ-1'},trip(2,before,'Курьер Б'),trip(3,after,'Курьер А'),
          trip(4,'','Курьер Б'),trip(5,today,'Не назначен'),
          {...trip(7,null,null),marketOnly:true},trip(10,today,'Курьер А','delivered')
        ]
      };
      setCompanyDispatch(data);
    });
    const tab = key => page.locator('[data-otab="'+key+'"]');
    const cards = page.locator('[data-card]');
    const assertCount = async n => assert.equal(await cards.count(),n);
    const clickTab = async (key,n) => {await tab(key).click();await assertCount(n)};
    await assertCount(7);
    assert.equal(await tab('active').getAttribute('aria-selected'),'true');
    const metric = key => page.locator('[data-metric="'+key+'"]');
    assert.match(await page.locator('.s-today h2').innerText(),/На сегодня\s*2 заказа/);
    assert.match(await page.locator('.s-overdue h2').innerText(),/Просрочено\s*1 заказ/);
    for (const [mode,total] of [['today',2],['drivers',1],['missing',1],['overdue',1]]) {
      assert.equal(Number(await metric(mode).locator('b').textContent()),total);
      await metric(mode).click();
      await assertCount(total);
    }
    await page.locator('#dispatchTodayMap').click();
    assert.deepEqual(await page.evaluate(()=>mapIds.sort()),['ext-1','ext-5']);
    await clickTab('nocb',6);
    await clickTab('free',3);
    await clickTab('active',7);
    for (const width of [1440,1220,860,390,360,355,315]) {
      await page.setViewportSize({width,height:720});
      for (const key of ['active','today','nocb','ahead','free']) assert.ok(await tab(key).isVisible());
      assert.ok(await page.locator('#dispatchTodayMap').evaluate(el=>el.clientHeight<=160&&getComputedStyle(el).touchAction==='pan-y'));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
        [...document.querySelectorAll('#otabs,#otabs button,[data-metric],.o-addr')].every(x=>x.scrollWidth<=x.clientWidth+1)),true, 'width '+width);
    }
    assert.equal(await page.locator('#dispatchCourier').isVisible(),false);
    assert.equal(await tab('any').isVisible(),false);
    await page.click('#dispatchFilters');
    await page.locator('#dispatchCourier').selectOption({label:'Без курьера'});
    await assertCount(3);
    await page.locator('#dispatchSource').selectOption({label:'Ozon'});
    await assertCount(2);
    await page.evaluate(()=>setCompanyDispatch(data));
    await assertCount(2);
    await page.locator('#dispatchClear').click();
    await clickTab('any',10);
    const tone=id=>cards.filter({hasText:new RegExp('TEST-'+id+'(?![0-9])')}).getAttribute('data-cue');
    assert.equal(await tone(1),'route');
    assert.equal(await tone(2),'problem');
    assert.equal(await tone(6),'new');
    assert.equal(await tone(8),'done');
    assert.equal(await tone(9),'quiet');
    await clickTab('today',2); // Delivered today belongs in the archive.
    await clickTab('fresh',4);
    await clickTab('ahead',1);
    await clickTab('archive',3);
    await page.locator('[data-arch="1"]').click();
    await assertCount(2);
    await clickTab('active',7);
    await page.locator('#find').fill('Архивная');
    await assertCount(1);
    assert.equal(await tab('any').getAttribute('aria-selected'),'true');
    assert.match(await cards.innerText(),/Архивная, дом 8/);
    await cards.click();
    assert.equal(await page.evaluate(()=>selected),'ext-8');
    await page.locator('#find').fill('TEST-9');
    await assertCount(1);
    await page.locator('#dispatchClear').click();
    await assertCount(7);
    await page.locator('#dispatchMap').click();
    assert.deepEqual(await page.evaluate(()=>mapIds.sort()),[1,2,3,4,5,7].map(n=>'ext-'+n));

    // A long packing list must not stretch every other card on the same row.
    await page.evaluate(()=>{
      const positions=Array.from({length:25},(_,i)=>'1 шт · ART-'+(100+i)+' Керамогранит тестовый 60×120');
      const orders=data.orders.slice(0,4);
      const shipments=data.shipments.slice(0,4).map(s=>({...s,scheduled_on:todayIso()}));
      Object.assign(shipments[0],{
        number_1c:'УУЦБ-TEST-1',
        address:'Тестовая область, муниципальный округ Примерный, промышленная зона Северная, '+
          'улица Испытательная, владение 123, строение 45, корпус 6, складской комплекс, '+
          'второй въезд после шлагбаума, дальний разгрузочный терминал, ворота 17',
        packs_text:positions.join('; ')+' | Всего упаковок: 0 | Вес 1С: 234,5 кг'
      });
      window.sample=shipments[0];
      setCompanyDispatch({orders,shipments,theme:'dark'});
    });
    await assertCount(4);
    for (const width of [1240,370]) {
      await page.setViewportSize({width,height:840});
      await page.evaluate(()=>window.scrollTo(0,0));
      const summary=await cards.filter({hasText:'TEST-1'}).innerText();
      assert.match(summary,/234,5\s*кг/);
      assert.doesNotMatch(summary,/ART-124/);
      const heights=await cards.evaluateAll(nodes=>nodes.map(el=>el.getBoundingClientRect().height));
      assert.ok(heights.every(h=>h>0 && h<435),'card heights at '+width+': '+heights);
      if (process.env.DISPATCH_TEST_SHOTS) {
        await page.screenshot({path:path.join(process.env.DISPATCH_TEST_SHOTS,'dispatch-'+width+'.png')});
      }
    }
    await cards.filter({hasText:'TEST-1'}).locator('.cargo').click();
    assert.equal(await page.evaluate(()=>selected),'ext-1');
    assert.match(await page.evaluate(()=>sample.packs_text),/ART-124/);
    await page.evaluate(()=>{
      const orders=['issue','picking','new'].map((state,i)=>({
        id:'crm-'+i,number:'TEST-'+(51+i),channel:'Авито',state:'open',
        picks:[{state,shipOn:i===1?addDaysIso(todayIso(),-1):todayIso()}]
      }));
      setCompanyDispatch({orders});
    });
    assert.equal(await tone(51),'problem');
    assert.equal(await tone(52),'problem');
    assert.equal(await tone(53),'new');
    const longNumber='PROJECT-123-'.repeat(28);
    for (const [width,theme] of [[390,'light'],[390,'dark'],[1280,'light'],[1440,'dark']]) {
      await page.setViewportSize({width,height:840});
      await page.evaluate(([number,theme])=>setCompanyDispatch({theme,orders:[{
        id:'long',channel:'Яндекс Маркет',external:true,state:'new',number,
        sourceStatus:'Изменение статуса '.repeat(24)
      }]}),[longNumber,theme]);
      assert.equal(await cards.count(),1);
      assert.ok(await cards.locator('.dispatch-number strong').evaluate(s=>s.clientHeight<=49));
      assert.ok((await cards.boundingBox()).height<425);
      assert.ok((await cards.textContent()).includes(longNumber));
    }
    assert.deepEqual(errors,[]);
    console.log('Dispatch 023 OK — all dates, active, archive, sources, courier, search, details, map, mobile');
  } finally {await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
