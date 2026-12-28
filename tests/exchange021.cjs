/* Offline synthetic test. No CRM instance, credentials or customer data. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');
const source = name => fs.readFileSync(path.resolve(__dirname,'..',name),'utf8');

(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    const page = await browser.newPage({viewport:{width:360,height:720},offline:true});
    const errors = [];
    page.on('pageerror',err=>errors.push(err.message));
    page.setDefaultTimeout(3000);
    // A synthetic secure origin is needed for crypto.randomUUID.
    await page.route('**/*',route=>route.fulfill({contentType:'text/html',body:`
      <section id="pane-orders" class="pane active"><div class="crm-right"></div></section>
      <section id="pane-courier" hidden></section>
      <section id="pane-routes" hidden></section>
      <div id="orderSheet" class="sheet"><div id="sheetBody" class="sheet-panel"></div></div>
      <div id="modal" class="modal"><div id="modalBody" class="modal-card"></div></div>`}));
    await page.goto('https://test.invalid/');
    for (const style of ['web/app.css','unified/shell.css','unified/sources.css','unified/exchange021.css']) {
      await page.addStyleTag({content:source(style)});
    }
    await page.evaluate(()=>{
      window.epoch=1;
      window.state={live:true, me:{board:{exchangeEnabled:true,rows:[
        {id:'portal-a',number:'TEST-1',channel:'Заявки',status:'new'},
        {id:'delivery-b',number:'DL-TEST',channel:'Дилеры',delivery:true},
        {id:'other',number:'TEST-3',channel:'Заявки'}
      ]}},orders:[{id:'o',channel:'Дилер',number:14,shipments:[{id:'s1'},{id:'s2'}]}],selectedOrderId:'o'};
      window.esc=value=>String(value);
      window.AlmalyViews={renderCourier(){
        document.getElementById('pane-courier').innerHTML='<div class="ocard sel" data-entity-id="s2"></div>'+
          '<div class="detail-card"><div class="facts"></div></div>';
      }};
      window.closeModal=()=>document.getElementById('modal').classList.remove('show');
      window.renderOrderSheet=()=>{document.getElementById('sheetBody').innerHTML=
        '<div class="detail-box" data-shipment-id="s1"></div><div class="detail-box" data-shipment-id="s2"></div>'};
      window.renderOrders=()=>{document.querySelector('.crm-right').innerHTML=
        '<div class="detail-box" data-shipment-id="s2"></div>'};
      window.defaults={cb:'ЦБ-1234',packs:'5 уп',address:'Тестовая улица',phone:'+70000000000'};
      window.data={
        'portal-a':{revision:'r1',actions:['draft','take','unsupported'],defaults},
        'delivery-b':{revision:'r2',actions:['assign'],couriers:[{id:'a',name:'Первый'},{id:'b',name:'Второй'}],current:'a'},
        other:{error:403},s1:{error:404},s2:{revision:'r3',actions:['draft'],defaults}
      };
      window.posts=[];
      window.calls=[];
      window.saved=[];
      window.submitUploadPdf=async order=>{
        saved.push([order,...['pdfNum','pdfPacks','pdfWeight'].map(id=>document.getElementById(id).value)]);
        closeModal();
      };
      window.viaPdf=[];
      window.inspections=[];
      window.info={
        cb:'УУЦБ-710', count:5, pallets:1, pieces:0, kg:158.4,sha256:'c'.repeat(64),
        packs:'1 палл. + 2 уп · Аляска; 3 уп · Миррор Вайт; Клей (количество уточнить) | Всего упаковок: 5 | Вес 1С: 158,4 кг',
        items:[{name:'Аляска',packs:2,pallets:1,kg:60},{name:'Миррор Вайт',packs:3,kg:98.4},
          {name:'Клей',packs:0,kg:0,extra:true}]
      };
      window.fetch=async(path,opts)=>{
        if (opts.headers.Authorization!=='Bearer synthetic' || opts.mode!=='same-origin' ||
            opts.redirect!=='error') throw Error('origin');
        if (path.endsWith('/packing') && !opts.method) {
          window.download=path;
          return new Response('%PDF-saved',{headers:{'Content-Type':'application/pdf'}});
        }
        if (opts.method!=='POST' || !(opts.body instanceof File) || opts.headers['Content-Type']!=='application/pdf') throw Error('pdf');
        const content=await opts.body.text();
        if (path==='/api/company/packing/inspect') {
          inspections.push(content);
          if (content==='%PDF-slow') {
            await new Promise(resolve=>{window.finishPdf=resolve});
            return Response.json({...info,cb:'ЦБ-999'});
          }
          if (content==='%PDF-bad') return Response.json({detail:'packing_incomplete',cb:'ЦБ-222'},{status:422});
          if (content==='%PDF-short') return Response.json({...info,count:4});
          if (content==='%PDF-pieces') return Response.json({...info,count:0,pieces:41,pallets:0,kg:130,
            packs:'41 шт · Позиция | Всего упаковок: 0 | Вес 1С: 130 кг',items:[{name:'Позиция',packs:0,pieces:41,kg:130}]});
          return Response.json(info);
        }
        const command=JSON.parse(decodeURIComponent(opts.headers['X-CRM-Command']));
        viaPdf.push({path,command,content});
        const key=path.split('/').at(-2);
        data[key].last={id:'pdf',state:'queued',action:data[key].packing==='attach'?'packing':'draft'};
        return Response.json(data[key].last,{status:202});
      };
      window.Api={
        token:'synthetic',
        getSessionEpoch:()=>epoch,
        async req(method,url,body) {
          const key=url.split('/').pop();
          calls.push([method,url]);
          if (method==='POST') {
            posts.push({url,body});
            if (window.fail) throw {status:window.fail};
            data[key].last={id:'operation',state:'queued',action:body.action};
            return {...data[key].last};
          }
          if (key===window.delay) await new Promise(resolve=>{window.resume=resolve});
          if (data[key].error) throw {status:data[key].error};
          return structuredClone(data[key]);
        }
      };
    });
    const app=source('web/app.js');
    await page.addScriptTag({content:app.slice(app.indexOf('function openUploadPdfModal('),app.indexOf('async function submitUploadPdf('))});
    for (const script of ['unified/order-cue.js','unified/sources.js','unified/exchange021.js']) {
      await page.addScriptTag({content:source(script)});
    }
    const show = key=>page.evaluate(key=>openFeedOrder020(key),key);
    const click = name=>page.locator('#modal.show, #orderSheet.show').getByRole('button',{name,exact:true}).click();
    const posts = ()=>page.evaluate(()=>posts);
    const reply = kind=>page.once('dialog',dialog=>dialog[kind]());
    const modal = page.locator('#modal .x21');
    const noOverflow = async()=>assert.equal(await page.evaluate(()=>[...document.querySelectorAll('.x21,.x21-form,#modalBody')].some(n=>n.scrollWidth>n.clientWidth+1)),false);
    await page.evaluate(()=>{state.me.board.exchangeEnabled=false});
    await show('portal-a');
    assert.equal(await page.evaluate(()=>calls.length),0);
    await page.evaluate(()=>{state.me.board.exchangeEnabled=true});
    await show('other');
    assert.equal(await modal.count(),0);
    await page.evaluate(()=>{window.delay='portal-a'});
    await show('ext-portal-a');
    await show('delivery-b');
    await page.evaluate(()=>{window.delay=null;resume()});
    assert.equal(await modal.getByText('В работу').count(),0);
    await click('Назначить / сменить курьера');
    assert.deepEqual(await modal.locator('option').allTextContents(),['Выберите курьера','Второй']);
    await modal.locator('select').selectOption('b');
    reply('dismiss');
    await click('Назначить курьера');
    assert.equal((await posts()).length,0);
    reply('accept');
    await click('Назначить курьера');
    await modal.getByText(/В очереди/).waitFor();
    assert.equal(await modal.locator('select').count(),0);
    const assigned=(await posts())[0];
    assert.equal(assigned.url,'/api/company/exchange/delivery-b');
    assert.deepEqual(assigned.body,{action:'assign',revision:'r2',confirmed:true,courier_id:'b',request_id:assigned.body.request_id});
    assert.match(assigned.body.request_id,/^[\da-f-]{36}$/);
    await page.evaluate(()=>{data['delivery-b'].last.state='confirmed';data['delivery-b'].actions=[]});
    await click('Обновить');
    await modal.getByText(/Подтверждено/).waitFor();

    await show('ext-portal-a');
    await click('Создать в доставке');
    assert.equal(await modal.locator('select').count(),0);
    assert.equal(await modal.locator('input').count(),5);
    await noOverflow();
    await modal.locator('[name=address]').fill('Изменённый адрес');
    await modal.locator('[name=packs]').fill('0 уп');
    await click('Создать рейс без курьера');
    assert.equal((await posts()).length,1);
    await modal.locator('[name=packs]').fill('5');
    await click('Обновить');
    assert.equal(await modal.locator('[name=address]').inputValue(),'Изменённый адрес');
    await page.evaluate(()=>{window.fail=409});
    reply('accept');
    await click('Создать рейс без курьера');
    await modal.getByText(/предыдущая операция/).waitFor();
    assert.equal(await modal.locator('form').count(),0);
    await page.evaluate(()=>{window.fail=null;data['portal-a'].revision='r4'});
    await click('Обновить');
    await modal.getByText(/Сверьте сохранённые поля/).waitFor();
    assert.equal(await modal.locator('[name=address]').inputValue(),'Изменённый адрес');
    await modal.locator('[name=day]').fill('2027-01-03');
    reply('accept');
    await click('Создать рейс без курьера');
    const drafted=(await posts()).at(-1);
    assert.equal(drafted.url,'/api/company/exchange/portal-a');
    assert.deepEqual(drafted.body,{action:'draft',revision:'r4',confirmed:true,cb:'ЦБ-1234',
      address:'Изменённый адрес',phone:'+70000000000',packs:'5 уп',day:'2027-01-03',request_id:drafted.body.request_id});
    assert.equal(await modal.locator('form').count(),0);
    await page.evaluate(()=>{data['portal-a'].last={action:'draft',state:'confirmed',posting:'DL-TEST'};data['portal-a'].actions=['take']});
    await click('Обновить');
    assert.equal(await modal.getByText(/DL-TEST/).count(),1);
    reply('accept');
    await click('В работу');
    const taken=(await posts()).at(-1).body;
    assert.deepEqual(taken,{action:'take',confirmed:true,revision:'r4',request_id:taken.request_id});
    await page.evaluate(()=>{
      window.originalTimeout=window.setTimeout;
      window.setTimeout=(fn,ms,...rest)=>window.originalTimeout(fn,ms>=3000?0:ms,...rest);
      window.beforePoll=calls.length;
    });
    await click('Обновить');
    await modal.getByText(/Автопроверка приостановлена/).waitFor();
    assert.equal(await page.evaluate(()=>calls.length-beforePoll),9);
    assert.equal((await posts()).length,4);
    await page.evaluate(()=>{window.setTimeout=window.originalTimeout});
    await page.evaluate(()=>{data['portal-a'].last.state='confirmed';data['portal-a'].actions=['ship']});
    await click('Обновить');
    reply('accept');
    await click('Отметить отгруженной');
    assert.equal((await posts()).at(-1).body.action,'ship');

    await page.evaluate(()=>{closeModal();renderOrderSheet();document.getElementById('orderSheet').classList.add('show')});
    const sheet=page.locator('#sheetBody .x21');
    await sheet.getByText('Создать в доставке').waitFor();
    assert.equal(await sheet.count(),1);
    await click('Создать в доставке');
    await sheet.locator('[name=cb]').fill('УУЦБ-4567');
    await page.evaluate(()=>renderOrderSheet());
    assert.equal(await sheet.locator('[name=cb]').inputValue(),'УУЦБ-4567');
    await noOverflow();
    reply('accept');
    await click('Создать рейс без курьера');
    const shipment=(await posts()).at(-1);
    assert.equal(shipment.url,'/api/company/exchange/s2');
    assert.equal('day' in shipment.body,false);
    await page.setViewportSize({width:1150,height:800});
    await page.evaluate(()=>{document.getElementById('orderSheet').classList.remove('show');renderOrders()});
    await page.locator('#pane-orders .x21').getByText(/В очереди/).waitFor();
    await page.evaluate(()=>{state.orders[0].channel='Ozon';renderOrders()});
    assert.equal(await page.locator('#pane-orders .x21').count(),0);
    await page.evaluate(()=>{data['portal-a'].last=null;data['portal-a'].actions=['take'];window.fail=-1});
    await show('portal-a');
    reply('accept');
    await click('В работу');
    await modal.getByText(/Ответ не получен/).waitFor();
    const lost=(await posts()).at(-1).body.request_id;
    await page.evaluate(()=>{window.fail=null});
    await click('Обновить');
    reply('accept');
    await click('В работу');
    assert.equal((await posts()).at(-1).body.request_id,lost);
    await page.evaluate(()=>{window.delay='portal-a'});
    await show('portal-a');
    await page.evaluate(()=>{epoch++;resume()});
    assert.equal(await modal.isVisible(),false);
    await page.evaluate(()=>clearFeed020());
    assert.equal(await page.locator('.x21').count(),0);
    await page.setViewportSize({width:360,height:720});
    const pdf=(content)=>({name:'Накладная.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-'+content)});
    await page.evaluate(()=>{
      window.delay=null;
      state.me.board.rows[1].packs=info.packs;
      state.rawShipments=[{id:'s2',packs_text:'41 шт · Позиция | Всего упаковок: 0 | Вес 1С: 130 кг'}];
      AlmalyViews.renderCourier();
      renderFeed020('routes');
      data['delivery-b']={revision:'p1',packing:'attach',driver:'Второй',actions:[]};
    });
    assert.match(await page.locator('#pane-courier .x22-lines').textContent(),/41 шт. · 130 кг/);
    assert.match(await page.locator('#pane-routes .x22-total').textContent(),/5 уп. · 1 палл. · 158,4 кг/);
    await show('delivery-b');
    const file=modal.locator('input[type=file]');
    const attach=modal.getByRole('button',{name:'Прикрепить PDF'});
    await modal.getByText(/Второй увидит этот PDF/).waitFor();
    assert.match(await page.locator('#modal .x22-lines').innerText(),/5 уп. · 1 палл. · 158,4 кг/);
    assert.equal(await page.locator('#modal .x22-lines li').count(),3);
    assert.equal(await attach.isDisabled(),true);
    await file.evaluate(input=>{
      const transfer=new DataTransfer();
      transfer.items.add(new File([new Uint8Array(8*1024*1024+1)],'large.pdf',{type:'application/pdf'}));
      input.files=transfer.files;
      input.dispatchEvent(new Event('change'));
    });
    await modal.getByText(/Выберите PDF размером/).waitFor();
    assert.equal(await page.evaluate(()=>inspections.length),0);
    for (const variant of ['bad','short']) {
      await file.setInputFiles(pdf(variant));
      await modal.getByText(/Не удалось разобрать/).waitFor();
      assert.equal(await attach.isDisabled(),true);
    }
    await file.setInputFiles(pdf('slow'));
    await page.waitForFunction(()=>window.finishPdf);
    await file.setInputFiles(pdf('good'));
    await modal.getByText(/УУЦБ-710 · 5 уп/).waitFor();
    await page.evaluate(()=>finishPdf());
    assert.equal(await modal.getByText(/ЦБ-999/).count(),0);
    assert.equal(await modal.locator('.x22-preview li').count(),3);
    await modal.getByText('Сверьте с PDF').waitFor();
    await noOverflow();
    reply('dismiss');
    await attach.click();
    assert.equal(await page.evaluate(()=>viaPdf.length),0);
    let prompt;
    page.once('dialog',async dialog=>{prompt=dialog.message();await dialog.accept()});
    await attach.evaluate(btn=>{btn.click();btn.click()});
    await modal.getByText(/В очереди/).waitFor();
    assert.match(prompt,/Второй увидит этот PDF/);
    const [sent]=await page.evaluate(()=>viaPdf);
    assert.equal(await page.evaluate(()=>viaPdf.length),1);
    assert.equal(sent.content,'%PDF-good');
    assert.equal(sent.path,'/api/company/exchange/delivery-b/packing');
    assert.deepEqual(sent.command,{request_id:sent.command.request_id,revision:'p1',sha256:'c'.repeat(64),confirmed:true});

    await page.evaluate(()=>{data['portal-a']={actions:['draft'],packing:'draft',revision:'p2',defaults}});
    await show('portal-a');
    await click('Создать в доставке');
    await file.setInputFiles(pdf('pieces'));
    await modal.getByText(/УУЦБ-710 · 41 шт. · 130 кг/).waitFor();
    assert.equal(await modal.locator('[name=cb]').inputValue(),'УУЦБ-710');
    assert.match(await modal.locator('[name=packs]').inputValue(),/41 шт · Позиция/);
    await modal.locator('[name=address]').fill('Новая улица, дом 1');
    await modal.locator('[name=day]').fill('2027-01-03');
    reply('accept');
    await click('Создать рейс с PDF');
    await modal.getByText(/В очереди/).waitFor();
    const draft=(await page.evaluate(()=>viaPdf.at(-1)));
    assert.equal(draft.path,'/api/company/exchange/portal-a/packing');
    assert.deepEqual(draft.command,{request_id:draft.command.request_id,revision:'p2',sha256:'c'.repeat(64),confirmed:true,
      address:'Новая улица, дом 1',phone:'+70000000000',day:'2027-01-03'});
    await page.evaluate(()=>{
      closeModal();
      data.s2={actions:['draft'],packing:'draft',saved_packing:true,revision:'p3',defaults};
      state.orders[0].channel='Дилер';
      renderOrderSheet();document.getElementById('orderSheet').classList.add('show');
    });
    await click('Создать в доставке');
    await click('Взять PDF из заказа CRM');
    await sheet.getByText(/УУЦБ-710 · 5 уп/).waitFor();
    assert.equal(await page.evaluate(()=>window.download),'/api/company/exchange/s2/packing');
    assert.equal(await page.evaluate(()=>inspections.at(-1)),'%PDF-saved');
    await click('Убрать PDF');
    assert.equal(await sheet.locator('[name=cb]').inputValue(),'ЦБ-1234');
    assert.equal(await sheet.locator('[name=packs]').inputValue(),'5 уп');
    await sheet.locator('[name=cb]').fill('ЦБ-122');
    reply('accept');
    await click('Создать рейс без курьера');
    assert.equal((await posts()).at(-1).body.cb,'ЦБ-122');

    await page.evaluate(()=>{document.getElementById('orderSheet').classList.remove('show');openUploadPdfModal('o')});
    const local=page.locator('#pdfFile');
    await local.setInputFiles(pdf('good'));
    await page.locator('#modal .x22-preview strong').waitFor();
    assert.equal(await page.inputValue('#pdfNum'),'УУЦБ-710');
    assert.equal(await page.inputValue('#pdfPacks'),await page.evaluate(()=>info.packs));
    assert.equal(await page.inputValue('#pdfWeight'),'158.4');
    await noOverflow();
    reply('accept');
    await page.click('#pdfSaveBtn');
    assert.equal(await page.evaluate(()=>saved.length),1);
    await page.evaluate(()=>openUploadPdfModal('o'));
    await local.setInputFiles(pdf('bad'));
    await click('Ввести данные вручную');
    assert.equal(await page.inputValue('#pdfNum'),'ЦБ-222');
    await page.fill('#pdfPacks','2 уп.');
    await page.fill('#pdfWeight','60');
    reply('accept');
    await page.click('#pdfSaveBtn');
    assert.deepEqual(await page.evaluate(()=>saved.at(-1)),['o','ЦБ-222','2 уп.','60']);
    await page.evaluate(()=>{window.finishPdf=null;openUploadPdfModal('o')});
    await local.setInputFiles(pdf('slow'));
    await page.waitForFunction(()=>window.finishPdf);
    await page.evaluate(()=>{epoch++;finishPdf()});
    assert.equal(await page.inputValue('#pdfNum'),'');
    assert.equal(await page.locator('#pdfSaveBtn').isDisabled(),true);
    await page.setViewportSize({width:360,height:740});
    await page.evaluate(()=>{
      state.me.board.exchangeEnabled=true;state.live=true;
      state.me.board.rows.push({id:'m25',number:'YM-1234',channel:'Яндекс Маркет',active:true,delivery:false});
      data.m25={revision:'m1',actions:['dispatch'],packing:'dispatch',couriers:[{id:'a',name:'Первый'}],
        route:{phone:'+79990000001',address:'Тестовая улица',day:'2027-01-03',delivery_rub:1200,lift_rub:0}};
      data['delivery-b']={revision:'m2',actions:['auto','tariff','reschedule','cancel'],route:{delivery_rub:1400,lift_rub:55}};
    });
    await show('m25');
    await click('Создать рейс с PDF');
    await noOverflow();
    const create=modal.locator('form button[type=submit]');
    assert.equal(await create.isDisabled(),true);
    await modal.locator('input[type=file]').setInputFiles(pdf('good'));
    await modal.locator('.x22-preview strong').waitFor();
    await modal.locator('[name=courier_id]').selectOption('auto');
    reply('accept');
    await create.click();
    await modal.getByText(/В очереди/).waitFor();
    const m25=await page.evaluate(()=>viaPdf.at(-1).command);
    assert.equal(m25.courier_id,'auto');
    assert.equal(m25.delivery_rub,1200);
    assert.equal(m25.lift_rub,0);
    assert.equal(m25.address,undefined);
    assert.equal(m25.day,'2027-01-03');
    await show('delivery-b');
    await click('Изменить ставку');
    await modal.locator('[name=delivery_rub]').fill('2000');
    await noOverflow();
    reply('accept');
    await create.click();
    await modal.getByText(/В очереди/).waitFor();
    const changed=(await posts()).at(-1).body;
    assert.equal(changed.delivery_rub,2000);
    assert.equal(changed.lift_rub,55);
    assert.equal(changed.action,'tariff');
    assert.deepEqual(errors,[]);
    console.log('021/022/025 OK — portal, delivery, CRM, role, epoch, revision, draft, mobile, PDF');
  } finally {await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
