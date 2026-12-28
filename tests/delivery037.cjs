/* One filter pipeline, no post-render hiding. All addresses, staff and requests are synthetic. */
const assert=require('node:assert/strict');
const path=require('node:path');
const {chromium,webkit}=require('playwright');
async function check(engine) {
  const browser=await engine.launch(engine===chromium?{executablePath:process.env.CHROMIUM_PATH}:{});
  try {
    const page=await browser.newPage({viewport:{width:1280,height:840}});
    page.setDefaultTimeout(4000);
    const errors=[];
    page.on('pageerror',err=>errors.push(err.message));
    page.on('console',message=>{if(message.type()==='error')errors.push(message.text())});
    await page.route('**/*',route=>{
      const u=new URL(route.request().url());
      if(u.origin!=='https://test.invalid')return route.abort();
      if(u.pathname==='/company/delivery-badges.css')return route.fulfill({contentType:'text/css',body:''});
      if(u.pathname==='/')return route.fulfill({contentType:'text/html; charset=utf-8',body:`
        <meta charset="utf-8"><body style="margin:0"><section id="pane-dispatch" class="active">
        <iframe width="100%" height="800" style="border:0" src="/dispatch/index.html"></iframe></section>
        <script>window.state={live:true,me:{board:{profile:'director',rows:[]}}};
        window.ctrl=[];window.AlmalyApi={req:async (...args)=>{ctrl.push(args);return state.me.board}};
        window.companyOpenOrder=id=>window.opened=id;
        window.companyMap=ids=>window.selected=ids;</script>
        <script src="/company/streets.js"></script>
        <script src="/company/sources.js"></script>
        <script src="/company/delivery-badges.js"></script>`});
      return route.fulfill({path:path.join(__dirname,'../unified',u.pathname.replace(/^\/company\//,'/'))});
    });
    await page.goto('https://test.invalid/');
    const frame=page.frames()[1],loc=s=>frame.locator(s);
    await frame.evaluate(()=>{
      const today=todayIso(), next=addDaysIso(today,1);
      const orders=[],shipments=[],board=parent.state.me.board;
      for(let i=0;i<56;i++){
        const key='key'+i,id='ext-'+key;
        const cb=i<55?'ЦБ-'+(100+i):'';
        const driver=i===55?'':'Водитель';
        const day=i===5?next:today;
        board.rows.push({id:key,active:true,channel:'Ozon',number:'ОДИН-НОМЕР',driver,has_cb:!!cb,cb,has_courier:!!driver,ozon_status_mismatch:i===2});
        orders.push({id,number:'ОДИН-НОМЕР',external:true,channel:'Ozon',client:'Тест '+i,address:'Город, дом '+i,cb});
        shipments.push({id,order_id:id,number_1c:cb,scheduled_on:day,method:'courier',courierName:driver,courier_id:driver,
          delivery_window:'00:00–00:00',state:'planned',packs_text:'4 уп. · Керамогранит | Всего упаковок: 4 | Вес 1С: 144 кг'});
      }
      orders.push({id:'local',number:'Местный',channel:'Дилер',state:'open'});
      window.sample={orders,shipments};
      setCompanyDispatch(sample);
    });
    const checkCount=async n=>{
      assert.equal(await loc('[data-card]').count(),n);
      assert.equal(Number(await loc('#otabs [aria-selected=true] em').textContent()),n);
      assert.equal(Number(await loc('#storeTabs [aria-selected=true] em').textContent()),n);
    };
    await checkCount(57);
    assert.equal(await loc('[data-db28-strip]').count(),0);
    const text=await loc('[data-card="2"]').innerText();
    for(const word of ['ЦБ-102','Водитель','В пути на Ozon'])assert.equal(text.split(word).length-1,1,text);
    assert.doesNotMatch(text,/00:00–00:00/);
    await loc('#dispatchCondition').selectOption('nocb');
    await checkCount(2);
    await loc('#dispatchSource').selectOption({label:'Ozon'});
    await checkCount(1);
    await loc('[data-db28-assign]').click();
    await loc('[data-db28-courier]').first().click();
    assert.deepEqual(await page.evaluate(()=>[ctrl[0],window.opened||null]),
      [['POST','/api/company/ozon-assign/key55',{courier:'Рашад'}],null]);
    await loc('#dispatchClear').click();
    await checkCount(57);
    await loc('#dispatchCondition').selectOption('other');
    await checkCount(2);
    await loc('#dispatchClear').click();
    await loc('[data-otab=today]').click();
    await checkCount(55);
    await loc('#dispatchClear').click();
    await loc('#dispatchCourier').selectOption('none');
    await checkCount(2);
    await loc('#dispatchMap').click();
    assert.deepEqual(await page.evaluate(()=>window.selected),['ext-key55']);
    await loc('#dispatchClear').click();
    for(const width of [1440,1280,390,360,320]){
      await page.setViewportSize({width,height:840});
      const visible=await loc('#dispatchFilters').isVisible();
      if(visible)await loc('#dispatchFilters').click();
      assert.equal(await frame.evaluate(()=>document.documentElement.scrollWidth<=innerWidth &&
       [...document.querySelectorAll('.o-card,#otabs button')].every(e=>e.scrollWidth<=e.clientWidth+1)),true,'overflow '+width);
      if(visible)await loc('#dispatchDone').click();
    }
    await frame.evaluate(()=>{parent.state.me.board.profile='warehouse';setCompanyDispatch(sample)});
    assert.equal(await loc('[data-db28-assign]').count(),0);
    await frame.evaluate(()=>{parent.state.me.board.profile='director';parent.state.me.board.rows.at(-1).pool={scope:'free'};setCompanyDispatch(sample)});
    assert.equal(await loc('[data-db28-assign]').count(),0);
    await frame.evaluate(()=>{
      const order={id:'split',number:'Две машины',state:'open',partial:true};
      const shipments=['left','right'].map(id=>({id,order_id:'split',method:'courier',courierName:'Тест',
        state:'planned',scheduled_on:todayIso(),number_1c:'ЦБ-'+id}));
      setCompanyDispatch({orders:[order],shipments,theme:'dark'});
    });
    await checkCount(2);
    assert.match(await loc('.o-sh').innerText(),/1 заказ · 2 рейса/);
    await loc('#find').fill('ЦБ-right');
    await checkCount(1);
    await loc('.dispatch-open').click();
    assert.equal(await page.evaluate(()=>window.opened),'split');
    await loc('#find').fill('');
    await frame.evaluate(()=>{
      const {orders,shipments}=sample, board=parent.state.me.board;
      const days=isoToRu(addDaysIso(todayIso(),-2))+', 00:00 — '+isoToRu(addDaysIso(todayIso(),2))+', 23:59';
      for (let i=0;i<5;i++){
        Object.assign(board.rows[i],{items:Array.from({length:i+1},(_,n)=>({
          name:n?'Дополнительная позиция':i===1?'Мрамор 60×120':'Бетон Лайт 60×60',
          art:i===1?'VHF612999':'VHF600501'
        }))});
        Object.assign(shipments[i],{lat:55.74+i*.013,lng:37.62+i*.037,scheduled_on:todayIso(),delivery_window:'13:00–15:00'});
        Object.assign(orders[i],{number:'OZON-000-'+i,paymentHint:'Оплата не указана'});
      }
      Object.assign(shipments[0],{scheduled_on:addDaysIso(todayIso(),-2),delivery_window:days});
      Object.assign(shipments[1],{lat:null,number_1c:'',courierName:'',courier_id:''});
      Object.assign(board.rows[1],{has_cb:false,has_courier:false,driver:'',cb:''});
      delete board.rows[2].ozon_status_mismatch;
      window.preview={orders:orders.slice(0,5),shipments:shipments.slice(0,5),canPay:true};
    });
    for (const [width,height] of [[1440,900],[390,844],[360,800],[320,760]]) for (const theme of ['light','dark']){
      await page.setViewportSize({width,height});
      await frame.evaluate(theme=>{setCompanyDispatch({...preview,theme});scrollTo(0,0)},theme);
      await checkCount(5);
      assert.equal(await loc('[data-metric=today] b').textContent(),'5');
      assert.equal(await loc('[data-metric=missing] b').textContent(),'1');
      assert.equal(await loc('#dispatchMapped').textContent(),'На карте 4 из 5');
      assert.equal(await loc('[data-card="1"] .oc-sample').getAttribute('data-format'),'60×120');
      assert.equal(await loc('[data-card="1"] .oc-more').textContent(),'+1');
      assert.equal(await loc('[data-card="4"] .oc-more').textContent(),'+4');
      await loc('[data-card="0"] .oc-swatch').evaluate(image=>image.decode());
      assert.doesNotMatch(await loc('[data-card="0"] .card-date').innerText(),/00:00|23:59|Просрочен/);
      await loc('#dispatchTodayMap').click();
      assert.equal(await page.evaluate(()=>window.selected.length),5);
      const overflow=await frame.evaluate(()=>[...document.querySelectorAll('html,#otabs button,[data-card],.order-links button,[data-metric],.card-date span,#dispatchTodayMap')]
        .filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>el.outerHTML.slice(0,125)));
      assert.deepEqual(overflow,[],[width,theme,JSON.stringify(overflow)].join(' '));
      const actions=await loc('[data-card="1"] .order-links button').evaluateAll(nodes=>nodes.map(el=>el.getBoundingClientRect().bottom));
      assert.equal(actions.length,2);
      assert.ok(Math.abs(actions[1]-actions[0])<2,'One row of actions');
      // Playwright injects inline styles on WebKit screenshots. Keep the production CSP intact.
      if(process.env.DISPATCH_TEST_SHOTS&&engine===chromium)await page.screenshot({path:path.join(process.env.DISPATCH_TEST_SHOTS,'delivery-'+engine.name()+'-'+width+'-'+theme+'.png')});
    }
    assert.deepEqual(errors,[]);
    console.log('Delivery 037 OK',engine.name());
  }finally{await browser.close()}
}
(async()=>{for(const engine of [chromium,webkit])await check(engine)})().catch(err=>{console.error(err);process.exitCode=1});
