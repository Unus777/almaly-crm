/* Run from the release root. Synthetic snapshots shaped by ozon_delivering028, no network. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium, webkit} = require('playwright');

async function check(engine) {
  const browser = await engine.launch(engine===chromium ? {executablePath:process.env.CHROMIUM_PATH} : {});
  try {
    const page = await browser.newPage({offline:true,viewport:{width:360,height:800}});
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror',err=>errors.push(err.message));
    page.on('console',m=>{if(m.type()==='error')errors.push(m.text())});
    await page.setContent('<main><section id="pane-ozonFeed"></section></main>');
    await page.evaluate(()=>{
      const base = {channel:'Ozon',market:'delivering',status:'delivering',active:true,delivery:true,
        has_cb:false,has_courier:false,driver:'',items:[],name:'Тест'};
      const rows = [
        {...base,id:'rfbs',number:'OZ-1',virtualTrip:true},
        {...base,id:'match',number:'OZ-2',driver:'Рашад',has_courier:true,
          status:'В пути',deliveryStatus:'Доставлен',ozon_status_mismatch:true},
        {...base,id:'closed',number:'OZ-3',status:'Доставлен',active:false,conditional:true},
        {...base,id:'pool',number:'OZ-4',pool:{scope:'free'}}
      ];
      const board = {rows,profile:'director',courierPoolEnabled:true};
      window.state = {live:true,tab:'ozonFeed',orders:[],me:{board}};
      window.getCaps = ()=>({tabs:['ozonFeed'],isLead:true});
      window.esc = x=>String(x??'');
      window.calls = [];
      window.AlmalyApi = {req:async (...args)=>{
        calls.push(args);
        if(args[0]==='POST'){
          Object.assign(rows[0],{driver:args[2].courier,has_courier:true,crmAssigned:true});
          return {ok:true};
        }
        return board;
      }};
      window.renderAll = ()=>renderFeed020('ozonFeed');
    });
    for (const file of ['order-cue','sources','delivery-badges']) {
      await page.addScriptTag({content:fs.readFileSync('unified/'+file+'.js','utf8')});
    }
    await page.evaluate(()=>renderAll());
    const loc = selector=>page.locator(selector);
    assert.equal(await loc('[data-field=mode]').inputValue(),'active');
    assert.equal(await loc('.oc-tile').count(),3);
    assert.match(await loc('[data-id=match]').innerText(),/В пути на Ozon/);
    assert.match(await loc('[data-id=rfbs]').innerText(),/Без курьера/);
    assert.equal(await loc('[data-db28-assign]').count(),1);
    await loc('[data-scope=free]').click();
    assert.equal(await loc('.oc-tile').count(),2);
    await loc('[data-db28-assign=rfbs]').click();
    await loc('[data-db28-courier="Михаил"]').click();
    assert.deepEqual(await page.evaluate(()=>calls),[
      ['POST','/api/company/ozon-assign/rfbs',{courier:'Михаил'}],['GET','/api/company/board']
    ]);
    assert.equal(await loc('[data-db28-assign]').count(),0);
    await loc('[data-scope=active]').click();
    assert.match(await loc('[data-id=rfbs]').innerText(),/Михаил/);
    // Even a stale FBS row in the raw snapshot must not become a courier trip.
    const route = await page.evaluate(()=>{
      const fbs = {...state.me.board.rows[0],fbs:true,id:'warehouse',driver:'',has_courier:false};
      state.me.board.rows.push(fbs);
      return {action:deliveryAction037(fbs),ids:external020().shipments.map(run=>run.id)};
    });
    assert.equal(route.action,'');
    assert.ok(route.ids.includes('ext-rfbs')&&!route.ids.includes('ext-warehouse'));
    assert.deepEqual(errors,[]);
    console.log('Ozon 039 OK',engine.name());
  } finally { await browser.close(); }
}
(async()=>{for(const engine of [chromium,webkit])await check(engine)})().catch(err=>{console.error(err);process.exitCode=1});
