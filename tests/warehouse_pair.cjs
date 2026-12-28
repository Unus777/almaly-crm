// Exercise both upload dialogs offline. Same name and size do not imply the same PDF.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium, webkit } = require('playwright');
const source = name => path.join(__dirname, '..', name);
const pdf = text => ({ name:'лист.pdf', mimeType:'application/pdf', buffer:Buffer.from('%PDF-'+text) });

async function check(browser, width) {
  const page = await browser.newPage({offline:true,viewport:{width,height:844},isMobile:width===390,hasTouch:width===390});
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  page.setDefaultTimeout(4000);
  await page.setContent('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">');
  for (const name of ['web/app.css','unified/shell.css','unified/warehouse-upload.css'])
    await page.addStyleTag({path:source(name)});
  await page.evaluate(() => {
    window.state = {live:true,me:{roles:['coordinator']},warehouses:[{id:'w',name:'Склад'}],rawJobs:[{id:'job',warehouse_id:'w'}]};
    window.meta = {job_id:'job',cb_number:'ЦБ-1',customer:'Клиент',
      parsed:{total_packs:4,total_m2:7.2,total_weight_kg:144,items:[{sku:'SKU',packs:4}]},
      files:[{id:'a',filename:'лист.pdf',mime:'application/pdf',size_bytes:6}]};
    window.AlmalyApi = {token:'test',req:async () => ({items:{job:meta}}),friendlyError:()=>'Общая ошибка'};
    window.showToast = text => window.toast=text;
    window.sent = [];
    window.fetch = async (url,{body}) => {
      sent.push({url,cb:body.get('cb_number'),customer:body.get('customer'),files:body.getAll('files').length,
        packs:body.get('total_packs'),sqm:body.get('total_m2'),kg:body.get('total_weight_kg')});
      return {ok:!window.detail,status:detail==='warehouse_upload_exists'?409:422,
        json:async () => ({detail,job:{id:'job'},meta,parsed:meta.parsed,changed:false})};
    };
  });
  await page.addScriptTag({path:source('unified/warehouse-upload.js')});
  const submit = (selector, code='') => page.evaluate(([selector,code]) => {
    window.detail=code;
    const b=document.querySelector(selector);
    const before=sent.length;
    b.click();
    b.dispatchEvent(new MouseEvent('click',{bubbles:true}));
    if (sent.length!==before+1) throw Error('Expected exactly one request');
    return sent.at(-1);
  },[selector,code]);
  const checkErrors = async selector => {
    for(const [code,re] of [
      ['warehouse_upload_exists',/уже создан/i],
      ['warehouse_documents_mismatch',/номер.*разн|разн.*номер|номер.*не совпад/i],
      ['warehouse_totals_conflict',/сначала сохраните/i]
    ]) {
      const request=await submit(selector,code);
      assert.equal(request.files,2);
      assert.equal(request.cb,null);
      assert.equal(request.customer,null);
      assert.match(await page.locator('[data-wu-err]').innerText(),re);
      assert.ok(await page.locator(selector).isEnabled());
      assert.ok(await page.locator('.wu-modal').evaluate(el=>el.scrollWidth<=el.clientWidth+1&&el.getBoundingClientRect().right<=innerWidth+1));
    }
  };
  await page.evaluate(()=>openWarehouseUploadOrder());
  await page.locator('[data-wu-input]').setInputFiles([pdf('a'),pdf('b')]);
  await checkErrors('[data-wu-submit]');
  assert.match(await page.locator('.wu-dropzone').innerText(),/накладную и упаковочный лист/i);
  await submit('[data-wu-submit]');
  await page.waitForSelector('.wu-modal',{state:'detached'});
  await page.evaluate(()=>openWarehouseEditOrder('job'));
  await page.locator('[data-wu-edit-input]').setInputFiles([pdf('a'),pdf('b')]);
  await checkErrors('[data-wu-edit-save]');
  assert.match(await page.locator('.wu-dropzone').innerText(),/накладную и упаковочный лист/i);
  await submit('[data-wu-edit-save]');
  await page.waitForSelector('.wu-modal',{state:'detached'});
  assert.match(await page.evaluate(()=>window.toast),/уже прикрепл/i);
  await page.evaluate(()=>{meta.packs_review='Сверьте состав';openWarehouseEditOrder('job')});
  await page.locator('#wuEditCb').fill('УУЦБ-2');
  await page.locator('#wuEditCustomer').fill('Получатель');
  await page.locator('#wuConfirmPacks').check();
  const req=await submit('[data-wu-edit-save]');
  assert.deepEqual([req.cb,req.customer,req.packs,req.sqm,req.kg],['УУЦБ-2','Получатель','4','7.2','144']);
  assert.deepEqual(errors,[]);
  await page.close();
}
(async()=>{
  for(const engine of [chromium,webkit]){
    const browser=await engine.launch(engine===chromium?{executablePath:process.env.CHROMIUM_PATH}:{});
    try {
      for(const width of [1280,390]) await check(browser,width);
      console.log('Warehouse pair OK',engine.name(),'1280, 390');
    } finally {await browser.close()}
  }
})().catch(err=>{console.error(err);process.exitCode=1});
