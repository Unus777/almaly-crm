// Browser checks against a freshly seeded local --training DB. No business data writes.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const host=process.argv[2]||'http://127.0.0.1:8801/';
assert.ok(/^http:\/\/127\.0\.0\.1:\d+\/$/.test(host));
const failures=[];
async function run(){
  const b=await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  const p=await b.newPage({viewport:{width:1390,height:860}});
  p.setDefaultTimeout(5000);
  const shot=async name=>{
    if(process.env.COMPANY_SHOTS)await p.screenshot({path:process.env.COMPANY_SHOTS+'/'+name+'.png'});
  };
  const nav=tab=>p.click('#sideNav [data-company="'+tab+'"]');
  const profile=async id=>{
    await p.goto(host+'?profile='+id);
    await p.waitForSelector('#sideNav [aria-current]',{state:'attached'});
    await p.waitForFunction(()=>state.live&&!state.loading);
    assert.equal(await p.getAttribute('body','data-training'),'1');
    assert.equal(await p.evaluate(()=>sessionStorage.getItem('training-actor')),id);
  };
  p.on('pageerror',e=>failures.push(e.message));
  p.on('response',r=>{if(r.status()>=400)failures.push(r.status()+' '+r.url())});
  await p.route('**/*',r=>{
    const url=r.request().url();
    if(url.startsWith(host))return r.continue();
    failures.push('External request '+url.split('?')[0]);return r.abort();
  });
  try{
    const actors=await (await p.request.get(host+'training/profiles')).json();
    assert.equal(actors.length,15);
    await profile('director');
    assert.deepEqual(await p.locator('#sideNav .co-group').allTextContents(),['Логистика','CRM','Отчётность']);
    const board=p.frameLocator('#pane-dispatch iframe');
    await board.locator('#find').fill('1703');
    const first=board.locator('[data-card]').first();
    await first.waitFor();
    assert.match(await first.innerText(),/1703/);
    await first.click();
    await p.waitForSelector('#orderSheet.show');
    const id=await p.evaluate(()=>state.selectedOrderId);
    assert.ok(id);
    const close=async()=>{await p.evaluate(()=>closeSheet());await p.waitForSelector('#orderSheet.show',{state:'hidden'})};
    await p.waitForSelector('#sheetBody [data-related=clients]');
    await p.waitForFunction(()=>!_orderDetailLoading.size);
    assert.equal(await p.locator('#sheetBody .skel').count(),0);
    assert.match(await p.locator('#sheetBody').innerText(),/Onyx White/);
    const customer=await p.getAttribute('#sheetBody [data-related=clients]','data-key');
    await p.click('#sheetBody [data-related=clients]');
    await p.waitForSelector('#sideNav [data-company=clients][aria-current]');
    assert.equal(await p.getAttribute('#pane-deals .crm-left .ocard.sel','data-entity-id'),customer);
    assert.ok(await p.locator('#pane-deals .crm-left .ocard').count());
    await p.click('#topPrimaryAct button');
    await p.waitForSelector('#modal.show');
    await p.evaluate(()=>closeModal());
    await nav('reports');
    assert.equal(await p.locator('.company-summary tr[data-branch]').count(),5);
    await p.click('.ct-books [data-book=balashikha]');
    await p.waitForSelector('.company-ledger tbody tr[data-entity-id]');
    await shot('ledger');
    await p.fill('#cashSearch','поиск без совпадений');
    assert.equal(await p.locator('.company-ledger tbody tr[data-entity-id]').count(),0);
    await p.fill('#cashSearch','');
    await p.click('[data-cash-order="'+id+'"]');
    await p.waitForSelector('#orderSheet.show');
    assert.equal(await p.evaluate(()=>state.selectedOrderId),id);
    const cash=await p.getAttribute('#sheetBody [data-related=cash]','data-key');
    await p.click('#sheetBody [data-related=cash]');
    await p.waitForSelector('.ct-detail');
    assert.equal(await p.evaluate(()=>state.selectedCashId),cash);
    await p.click('[data-cash-action=order]');
    await p.click('#sheetBody [data-related=sale]');
    await p.click('[data-pay-at=balashikha]');
    assert.equal(await p.inputValue('#ceOrderId'),id);
    assert.ok(await p.isChecked('#ceRecordPay'));
    await p.evaluate(()=>closeModal());
    await close();
    const download=p.waitForEvent('download');
    await p.click('#companyCashCSV');
    assert.match((await download).suggestedFilename(),/\.csv$/);
    await nav('assembly');
    await p.fill('#pane-assembly [name=query]','1703');
    assert.equal(await p.locator('[data-job-order]').count(),1);
    assert.equal(await p.getAttribute('[data-job-order]','data-job-order'),id);
    await p.selectOption('#pane-assembly [name=step]','shipped');
    assert.equal(await p.locator('[data-job-order]').count(),0);
    await p.selectOption('#pane-assembly [name=step]','');
    await p.fill('#pane-assembly [name=query]','');
    await shot('assembly');
    await nav('map');
    assert.ok(await p.locator('[data-pin]').count()>=14);
    await p.selectOption('#atChannel','Авито');
    assert.ok(await p.locator('[data-pin]').count()<14);
    await p.fill('#atFind','1703');
    assert.equal(await p.locator('[data-pin]').count(),1);
    await p.click('[data-pin]');
    await p.click('#atCard button');
    await p.waitForSelector('#orderSheet.show');
    assert.equal(await p.evaluate(()=>state.selectedOrderId),id);
    await close();
    await p.click('#atBack');
    await p.click('#sideAccountBtn');
    assert.equal(await p.locator('[data-person]').count(),15);
    await p.click('[data-person=tel]');
    await p.waitForSelector('#sideNav [data-company=avito][aria-current]');
    await p.click('#topPrimaryAct button');
    await p.waitForSelector('#noChan');
    await p.locator('.co-point summary').click();
    await p.fill('#coLat','100');
    await p.click('#noSaveBtn');
    assert.match(await p.innerText('#toast'),/широту/);
    assert.deepEqual(await p.locator('#noChan option').allTextContents(),['Авито']);
    assert.equal(await p.inputValue('#noCoord'),await p.evaluate(()=>state.me.id));
    await p.evaluate(()=>closeModal());
    console.log('Shared order verified in Delivery, cash ledger and map. Profile picker and creation channels OK');
    const small={width:390,height:844};
    await p.setViewportSize(small);
    for(const [key] of actors){
      await profile(key);
      const info=await p.evaluate(()=>[state.tab,state.orders.length,state.rawShipments.length,state.rawJobs.length,
        Array.from(document.querySelectorAll('#sideNav [data-company]'),x=>x.dataset.company)]);
      const [start,orders,ships,jobs,tabs]=info;
      console.log(key,start,orders,ships,jobs,tabs.join(','));
      if(key.startsWith('warehouse')){assert.ok(jobs);assert.equal(orders,0);assert.ok(!tabs.includes('reports'))}
      if(key.startsWith('courier')){assert.ok(ships);assert.equal(orders,0);assert.ok(!tabs.includes('clients'))}
      if(key.startsWith('sales')){assert.ok(jobs>0);assert.equal(jobs,orders)}
      if(['warehouse','courier'].includes(start)){
        await p.waitForFunction(()=>!AlmalyViews.shipDetailLoading.size&&!AlmalyViews.jobDetailLoading.size);
        assert.equal(await p.locator('.pane.active .skel').count(),0);
      }
      if(key==='tel'||key==='yunus')assert.ok(!tabs.includes('dealers'));
      if(key==='director')await p.frameLocator('#pane-dispatch iframe').locator('[data-card]').first().waitFor();
      await shot('mobile-'+key);
      if(key==='director'){
        await p.click('#mobNav [data-section=crm]');
        await p.click('#quickSections [data-company=clients]');
        await shot('mobile-clients');
        await p.click('#mobNav [data-section=reporting]');
        await p.waitForSelector('.company-summary');
        await p.click('.ct-books [data-book=balashikha]');
        await p.waitForSelector('.company-ledger');
        await shot('mobile-book');
      }
      for(const k of tabs){
        await p.evaluate(k=>document.querySelector('#sideNav [data-company="'+k+'"]').click(),k);
        if(k==='analytics')await p.waitForFunction(()=>!AlmalyOps.reportLoading);
        const dims=await p.evaluate(()=>[document.documentElement.scrollWidth,innerWidth,document.querySelector('.pane.active')?.id]);
        if(dims[0]>dims[1]+1)failures.push(key+' '+k+' overflow '+dims[0]);
        if(!dims[2])failures.push(key+' '+k+' empty');
        if(k==='map') {
          assert.equal(await p.locator('[data-pin]').count(),ships);
          if(key==='director')await shot('mobile-map');
          await p.click('#atBack');
        }
      }
    }
    assert.deepEqual(failures,[]);
    console.log('All profiles OK');
    if(process.argv[3]){await workflow(p,profile,process.argv[3]);assert.deepEqual(failures,[])}
  }catch(e){await shot('failed');console.log(failures,await p.locator("#toast").innerText().catch(()=>{}));throw e}finally{await b.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1});

async function workflow(p,profile,pdf) {
  const save=async selector=>{
    await p.click(selector);
    await p.waitForSelector('#modal.show',{state:'hidden'});
    await p.waitForFunction(()=>!state.loading&&!_actionLocks.size);
  };
  await p.setViewportSize({width:1370,height:900});
  await profile('sales');
  await p.click('#topPrimaryAct button');
  await p.fill('#ncName','Тестовая компания');
  await p.fill('#ncCity','Москва');
  await p.fill('#ncPhone','+7 000 272 20 20');
  await save('#ncSave');
  const client=await p.evaluate(()=>state.rawClients.find(c=>c.name==='Тестовая компания').id);
  await p.click('#sideNav [data-company=deals]');
  await p.click('#topPrimaryAct button');
  await p.selectOption('#dlClient',client);
  await p.selectOption('#dlStage','confirmed');
  await p.fill('#dlSrc','Дилер');
  await p.fill('#dlReq','Плитка QA');
  await p.fill('#dlAmt','6000');
  await save('#modalBody button[onclick^="saveDeal"]');
  const deal=await p.evaluate(id=>state.rawDeals.find(d=>d.client_id===id).id,client);
  await p.evaluate(id=>openHandoffModal(id),deal);
  assert.deepEqual((await p.locator('#hoCoord option').allTextContents()).sort(),['Камила','Марьям']);
  await p.selectOption('#hoCoord',{label:'Камила'});
  await save('#modalBody button[onclick^=confirmSendHandoff]');
  await profile('coordinator');
  assert.ok(await p.evaluate(id=>state.rawHandoffs.some(h=>h.deal_id===id),deal));
  await p.evaluate(async id=>{await Api.acceptDeal(id);await syncFromLiveApi({silent:true});await openNewOrderModalFromDeal(id)},deal);
  assert.equal(await p.inputValue('#noClientId'),client);
  assert.equal(await p.inputValue('#noDealId'),deal);
  const wh=await p.evaluate(()=>state.warehouses.find(w=>w.code==='balashikha').id);
  await p.selectOption('#noWh',wh);
  await p.fill('#noItemsWrap [data-f=sku]','QA-TILE');
  await p.fill('#noItemsWrap [data-f=qty]','2');
  await p.fill('#noItemsWrap [data-f=price]','3000');
  await p.selectOption('#noCour',{label:'Рашад'});
  await p.fill('#noAddr','Москва, учебная точка');
  await p.click('.co-point summary');
  await p.fill('#coLat','55,751');
  await p.fill('#coLng','37,615');
  await save('#noSaveBtn');
  const id=await p.evaluate(d=>state.rawOrders.find(o=>o.deal_id===d).id,deal);
  const trip=await p.evaluate(id=>state.rawShipments.find(s=>s.order_id===id),id);
  assert.equal(+trip.lat,55.751);
  assert.equal(+trip.lng,37.615);
  await p.evaluate(id=>openUploadPdfModal(id),id);
  await p.fill('#pdfNum','ЦБ-98');
  await p.fill('#pdfPacks','2 уп.');
  await p.fill('#pdfWeight','60');
  await p.setInputFiles('#pdfFile',pdf);
  await save('#pdfSaveBtn');
  await p.evaluate(id=>AlmalyViews.openCreateWarehouseJobModal(id),id);
  await p.selectOption('#wjWh',wh);
  await save('#wjSaveBtn');
  const job=await p.evaluate(id=>state.rawJobs.find(j=>j.order_id===id).id,id);
  await profile('director');
  await p.evaluate(id=>openOrder(id),id);
  await p.click('#sheetBody [data-related=sale]');
  await p.click('[data-pay-at=balashikha]');
  await p.fill('#ceSum','6000');
  await save('#ceSaveBtn');
  await p.evaluate(()=>closeSheet());
  await p.click('#sideNav [data-company=reports]');
  await p.click('.ct-books [data-book=balashikha]');
  await p.waitForSelector('[data-cash-order="'+id+'"]');
  await profile('warehouse');
  await p.evaluate(async id=>{
    for(const step of ['accepted','picking','packed','shipped']){
      await AlmalyViews.transitionJob(id,step);
      if((await Api.getWarehouseJob(id)).state!==step)throw Error('warehouse '+step);
    }
  },job);
  await profile('courier');
  await p.evaluate(async id=>{
    await AlmalyViews.departShipment(id);
    if((await Api.getShipment(id)).state!=='in_transit')throw Error('depart');
    await AlmalyViews.submitReceiptFull(id);
  },trip.id);
  await profile('sales');
  const result=await p.evaluate(id=>{
    const o=state.orders.find(o=>o.id===id);
    return [o.clientId,o.dealId,o.shipments[0].state,o.picks[0].state,o.paid,o.remaining,o.payments.length];
  },id);
  assert.deepEqual(result,[client,deal,'delivered','shipped',6000,0,1]);
  console.log('Client → deal → handoff → order → PDF → payment → warehouse → courier → sales OK');
}
