/* Synthetic DOM tests for the unified order feed. No live sessions or requests. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium,webkit} = require('playwright');
const read = file=>fs.readFileSync(path.join(__dirname,'..',file),'utf8');

(async()=>{
  const engine=process.env.WEBKIT?webkit:chromium;
  const browser=await engine.launch(engine===chromium?{executablePath:process.env.CHROMIUM_PATH}:{});
  try{
    const page=await browser.newPage({viewport:{width:390,height:844}});
    const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    page.setDefaultTimeout(4000);
    await page.clock.setFixedTime(new Date('2026-03-16T21:05:00Z')); // 17 March in Moscow
    // WebKit's offline flag also blocks local PDF blobs. Intercept every network request instead.
    page.on('console',message=>{if(message.type()==='error')errors.push(message.text())});
    await page.route(/^https?:/,route=>{
      const url=new URL(route.request().url());
      if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:'<main></main>'});
      if(/^\/company\/tiles037\/V[A-Z]+\d{6}\.webp$/.test(url.pathname))return route.fulfill({contentType:'image/webp',body:fs.readFileSync(path.join(__dirname,'..',url.pathname.replace('/company','unified')))});
      return route.abort();
    });
    await page.goto('https://test.invalid/');
    await page.setContent('<main class="main"><section id="pane-ozonFeed"></section><section id="mixed"></section></main>'+
      '<div id="modal"><div id="modalBody"></div></div>');
    for (const style of ['web/app.css','unified/shell.css','unified/sources.css','unified/order-cue.css']) await page.addStyleTag({content:read(style)});
    await page.evaluate(()=>{
      const active={channel:'Ozon',active:true,status:'delivering',created:'2026-03-16'};
      const rows=[
        ...Array.from({length:53},(_,i)=>({...active,id:'archive-'+i,number:'AA-'+i,status:'delivered',active:false})),
        {...active,id:'run',number:'12345-0067-2',day:'2026-03-16',cb:'УУЦБ – 0027',delivery:true,
          name:'Мастерская',packs:'5 уп · Керамогранит | Всего упаковок: 5 | Вес 1С: 158,4 кг',driver:'Не назначен',address:'Тестовая область, улица Берёзовая, корп. 15, дополнительное описание места встречи у ворот',
          phone:'+7 (999) 000-12-34',items:[{name:'Плитка',offer:'ABC-001',sqm:'7.2'}]},
        {...active,id:'pending',number:'TEST-05',address:'Тестовая пристань',window:'09–11'},
        {...active,id:'coords',number:'TEST-06',pt:[37.2,55.8],address:'На карте'},
        {...active,id:'dealer',channel:'Дилеры',number:'DL-1',delivery:true,driver:'Курьер'},
        {...active,id:'portal',channel:'Заявки',number:'P-1'},
      ];
      window.state={live:true,orders:[{id:'own-1',amount:13000,remaining:3000,paid:10000,paymentState:'partial'}],tab:'ozonFeed',me:{board:{rows}},rawShipments:[]};
      window.esc=s=>String(s??'');
      window.getCaps=()=>({tabs:['ozonFeed','orders','freeOrders'],isLead:true,canSeeMap:true});
      window.allOrderRows023=()=>[...rows,{internalId:'own-1',channel:'Обычный',number:'IN-11',active:true,status:'В сборке'}];
      window.companyNavigate=key=>{
        state.tab=key;
        if(key==='orders')renderFeed020('ordersFeed',document.getElementById('mixed'));
        else if(key==='freeOrders')renderFeed020(key,document.getElementById('mixed'));else renderFeed020(key);
      };
      window.companyOpenOrder=id=>{window.opened=id};
      window.closeModal=()=>document.getElementById('modal').classList.remove('show');
      window.mountExchange021=()=>{throw Error('Marketplace-only posting has no writable exchange')};
    });
    await page.addScriptTag({content:read('unified/order-cue.js')});
    await page.addScriptTag({content:read('unified/sources.js')});
    await page.addScriptTag({content:read('unified/logistics024.js')});
    await page.evaluate(()=>openFeed020('ozonFeed'));
    const oz=page.locator('#pane-ozonFeed');
    const rows=oz.locator('.s20-row');
    assert.equal(await rows.count(),3);
    const tile = id => oz.locator('article').filter({has:page.locator('[data-id="'+id+'"]')});
    assert.equal(await tile('run').getAttribute('data-cue'),'problem');
    assert.match(await tile('run').locator('.oc-when').innerText(),/Просрочен/);
    assert.match(await tile('run').locator('.oc-stage').innerText(),/В пути/);
    assert.equal(await tile('pending').getAttribute('data-cue'),'route','creation date is not a deadline');
    assert.equal(await oz.locator('[data-cue=done]').count(),0);
    assert.equal(await tile('run').evaluate(el=>getComputedStyle(el,'::after').pointerEvents),'none');
    const filters=oz.locator('[data-filters]');
    assert.equal(await filters.getAttribute('aria-expanded'),'false');
    assert.equal(await oz.locator('select').first().isVisible(),false);
    assert.equal(await oz.locator('[data-scope=active]').isVisible(),true);
    assert.equal(await oz.locator('[data-scope=active]').getAttribute('aria-pressed'),'true');
    assert.deepEqual(await oz.locator('.s20-quick [data-scope] span').allTextContents(),['3','0','2','0','3']);
    assert.ok((await rows.first().boundingBox()).y<210);
    assert.equal(await rows.first().locator('.oc-action').innerText(),'Открыть заказ');
    await filters.click();
    assert.ok(await oz.locator('select').first().evaluate(el=>parseFloat(getComputedStyle(el).fontSize)>=16),'phone filter size');
    assert.equal(await oz.locator('article.oc-tile').count(),3);
    for(const text of ['Мастерская','Ozon','ABC-001','5 уп.','158,4 кг','7,2 м²','УУЦБ – 0027']){
      assert.ok((await rows.first().innerText()).includes(text),text);
    }
    assert.equal(await oz.locator('.oc-preview').isVisible(),false);
    assert.equal(await rows.first().locator('b').textContent(),'12345-0067-2');
    assert.equal(await rows.first().locator('strong').evaluate(el=>el.offsetHeight>24 && el.scrollWidth<=el.clientWidth),true);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true);
    assert.deepEqual(await oz.locator('.s20-panel [data-scope] span').allTextContents(),['56','53']);
    await oz.locator('[data-field=mode]').selectOption({label:'Требуют внимания'});
    assert.deepEqual(await rows.locator('b').allTextContents(),['12345-0067-2']);
    await oz.locator('[data-field=mode]').selectOption({label:'В пути'});
    assert.equal(await rows.count(),3);
    await oz.locator('[data-scope=all]').click();
    assert.equal(await oz.locator('[data-cue=done]').count(),47);
    await oz.locator('[data-step="1"]').click();
    assert.equal(await rows.count(),6);
    await oz.locator('[data-scope=archive]').click();
    assert.equal(await rows.count(),50);
    assert.match(await rows.first().innerText(),/архиве площадки нет адреса/);
    await oz.locator('[data-scope=active]').click();
    assert.equal(await rows.count(),3);
    await oz.locator('[data-field=mode]').selectOption('free');
    await oz.locator('[data-results]').click();
    assert.equal(await filters.getAttribute('aria-expanded'),'false');
    assert.equal(await oz.locator('[data-scope=free]').getAttribute('aria-pressed'),'true');
    assert.equal(await rows.count(),3);
    assert.equal(await oz.locator('[data-field=driver]').count(),0);
    for(const text of ['12345 0067 – 2','УУЦБ 27','8 999 000 12-34','березовая 15','ABC001','плитка']) {
      await oz.locator('input').fill(text);
      assert.deepEqual(await rows.locator('b').allTextContents(),['12345-0067-2'],text);
    }
    await oz.locator('input').fill('нет совпадений');
    await oz.locator('[data-show-all]').click();
    assert.equal(await rows.count(),50);
    await page.evaluate(()=>openFeed020('ozonFeed','пристань'));
    await rows.click();
    assert.match(await page.locator('#modalBody').innerText(),/Тестовая пристань/);
    const board=await page.evaluate(()=>external020());
    assert.deepEqual(board.shipments.map(s=>s.id),['ext-run','ext-pending','ext-coords','ext-dealer']);
    assert.equal(board.shipments[0].courier_id,null);
    assert.equal(board.shipments[1].marketOnly,true);
    assert.equal(board.shipments[1].delivery_window,'09–11');
    assert.equal(board.shipments[2].lng,37.2);
    assert.equal(board.orders[0].created,'2026-03-16');
    assert.equal(await page.evaluate(()=>state.rawShipments.length),0);
    await page.evaluate(()=>{
      const b=state.me.board;b.profile='yunus';
      Object.assign(b.rows.find(r=>r.id==='pending'),{fbs:true,unit024:[[3861,51]],fromPdf:true,
        items:[{offer:'VHP600813',name:'Плитка',qty:10}]});
      openFeed020('ozonFeed','пристань');
    });
    await filters.click();
    await oz.locator('[data-field=mode]').selectOption('fbs');
    assert.equal(await rows.count(),1);
    await rows.click();
    assert.equal(await page.evaluate(()=>external020().shipments.some(s=>s.id==='ext-pending')),false);
    assert.match(await page.locator('#modalBody').innerText(),/Состав и вес из PDF/);
    assert.equal(await page.getByText('Оформить в CRM').count(),0);
    await page.locator('.unit024 summary').click();
    // Unit Calc 5601d5c, 10 packs, 3 861 RUB, 51 percent.
    const total=page.locator('.unit024-result');
    assert.match(await total.innerText(),/927,49.*37,49/);
    await page.locator('.unit024 input').first().fill('');
    assert.match(await total.innerText(),/Без комиссии/);
    await page.evaluate(()=>closeModal());
    await page.setViewportSize({width:360,height:800});
    await page.evaluate(()=>openFeed020('ordersFeed','IN11'));
    const mixed=page.locator('#mixed');
    assert.match(await mixed.locator('.s20-row').innerText(),/В сборке/);
    assert.doesNotMatch(await mixed.locator('.s20-row').innerText(),/Нет рейса/);
    assert.match(await mixed.locator('.s20-row').innerText(),/Остаток.*3\s?000/);
    await mixed.locator('.s20-row').click();
    assert.equal(await page.evaluate(()=>window.opened),'own-1');
    await mixed.locator('[data-filters]').click();
    await mixed.locator('[data-reset]').click();
    assert.equal(await mixed.locator('.s20-row').count(),50);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true);
    await mixed.locator('[data-filters]').click();
    await mixed.locator('[data-field=channel]').selectOption('Дилеры');
    assert.deepEqual(await mixed.locator('.s20-row b').allTextContents(),['DL-1']);
    await mixed.locator('[data-scope=active]').click();
    assert.equal(await mixed.locator('.s20-row').count(),1);
    await page.setViewportSize({width:1180,height:840});
    await mixed.locator('[data-field=channel]').selectOption('Ozon');
    assert.equal(await mixed.locator('.s20-row').count(),3);
    await mixed.locator('[data-reset]').click();
    assert.equal(await mixed.locator('[data-field=channel]').inputValue(),'');
    assert.equal(await mixed.locator('.s20-row').count(),50);
    for(const width of [1280,1440]){
      await page.setViewportSize({width,height:900});
      assert.equal(await mixed.locator('.oc-preview').count(),0);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    }
    await page.evaluate(()=>{window.companyMap=ids=>{window.mapped=ids}});
    await mixed.locator('[data-id=coords]').click();
    await page.locator('#modalBody [data-location]').click();
    assert.deepEqual(await page.evaluate(()=>window.mapped),['ext-coords']);
    await page.evaluate(()=>openFeed020('freeOrders'));
    assert.deepEqual(await mixed.locator('.s20-row b').allTextContents(),['IN-11']);
    await page.evaluate(()=>{
      state.me.board.profile='courier';
      state.me.board.rows=[
        {id:'one',number:'1',channel:'Дилеры',active:true,items:[{kg:10,sqm:1,wh:'Тверь'},{kg:9,sqm:1,wh:'Тверь'}],trip024:{cash:500,amount:3950},courier026:{assembly:'packed'}},
        {id:'two',number:'2',channel:'Дилеры',active:true,packs:'1 шт · VHP600503 60*60 м2 1 сорт',items:[{kg:10,sqm:1,wh:'Тверь'},{sqm:1,wh:'Тверь'}],payment:'Скрыто'}
      ];
      window.getCaps=()=>({isPureCourier:true,tabs:['routes']});
      renderFeed020('routes',document.getElementById('mixed'));
    });
    assert.match(await mixed.locator('.oc-shift').textContent(),/В работе.*2.*4 м²/s);
    assert.match(await mixed.locator('.oc-shift').textContent(),/Тверь.*1 из 2/);
    assert.doesNotMatch(await mixed.locator('.oc-shift').textContent(),/29 кг/);
    assert.match(await mixed.locator('.s20-row').first().textContent(),/К получению · 500 ₽/);
    assert.doesNotMatch(await mixed.innerText(),/3\s?950|Скрыто/);
    await page.evaluate(()=>{
      const r=state.me.board.rows[0];
      r.delivery=true;
      r.doc={name:'packing.pdf'};
      r.packs=Array.from({length:35},(_,i)=>'1 уп · Позиция '+i).join('; ')+' (количество уточнить) | Всего упаковок: 35 | Вес 1С: 900 кг';
      r.items=Array.from({length:40},(_,i)=>({name:'Товар '+i}));
      state.me.board.exchangeEnabled=true;
      openFeedOrder020(r.id);
    });
    const packing=page.locator('#modalBody .x22-lines');
    assert.equal(await page.locator('#modalBody [data-preview-pdf]').count(),1);
    assert.equal(await page.locator('#modalBody [data-pdf]').count(),1);
    await page.evaluate(()=>{
      window.Api={getSessionEpoch:()=>1,token:'synthetic'};
      window.fetch=async(path,opts)=>{
        if(path!=='/api/company/documents/one'||opts.cache!=='no-store'||opts.mode!=='same-origin'||
            opts.redirect!=='error'||opts.headers.Authorization!=='Bearer synthetic')throw Error('wrong PDF request');
        return new Response('%PDF-1.6\n%%EOF',{headers:{'Content-Type':'application/pdf'}});
      };
    });
    const preview=page.locator('#modalBody [data-preview-pdf]');
    await preview.click();
    assert.match(await page.locator('#modalBody .oc-reader iframe').getAttribute('src'),/^blob:/);
    await preview.click();
    assert.equal(await page.locator('#modalBody .oc-reader iframe').count(),0);
    assert.match(await packing.innerText(),/900 кг/);
    assert.match(await packing.innerText(),/Уточнить количество/);
    assert.ok(await packing.evaluate(el=>el.offsetHeight<155));
    const goods=page.locator('#modalBody .s20-item');
    assert.equal(await goods.last().isVisible(),false);
    await page.locator('#modalBody summary').filter({hasText:'Товары заказа'}).click();
    assert.ok(await goods.last().isVisible());
    assert.match(await goods.last().innerText(),/Товар 39/);
    await packing.locator('summary').click();
    assert.match(await packing.innerText(),/Позиция 34/);
    await page.setViewportSize({width:375,height:812});
    await page.evaluate(()=>{
      closeModal();
      const line=['16.03','УУЦБ-9907','Продажа','Плитка','Дилер','7,2','Банковская карта','123 456,78','0','0'];
      state.me.board.books={'Тверь':[line],'Балашиха':[[...line.slice(0,7),'200','10','0']]};
      renderFeed020('journal',document.getElementById('mixed'));
    });
    for (const width of [360,390,650,1440]){
      await page.setViewportSize({width,height:800});
      const amounts=mixed.locator('.s20-table [data-label=Приход]');
      assert.equal(await amounts.textContent(),'123 456,78');
      assert.equal(await mixed.locator('tbody td').count(),10);
      assert.ok(await mixed.locator('.s20-table').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
      assert.equal(await amounts.evaluate(el=>getComputedStyle(el,'::before').content.includes('Приход')),width<=650);
    }
    await page.setViewportSize({width:375,height:812});
    await mixed.locator('[data-filters]').click();
    await mixed.locator('[data-field=branch]').selectOption('Балашиха');
    assert.equal(await mixed.locator('[data-label=Расход]').textContent(),'10');
    await mixed.locator('[data-results]').click();
    assert.match(await mixed.locator('.s20-applied').innerText(),/Балашиха/);
    await page.evaluate(()=>{
      closeModal();
      state.me.board.tasks=[['01.12','Задача '.repeat(60)+'Финиш','01.01','Пользователь','В работе']];
      renderFeed020('assignlog',document.getElementById('mixed'));
    });
    assert.ok(await mixed.locator('tbody tr').evaluate(el=>el.offsetHeight<240&&el.scrollWidth<=el.clientWidth+1));
    assert.ok(await mixed.locator('.s20-task').evaluate(el=>el.offsetHeight<100));
    await mixed.locator('summary').click();
    assert.match(await mixed.locator('tbody').innerText(),/Финиш/);
    await page.evaluate(()=>{state.tab='orders';openFeed020('dealerFeed');clearFeed020()});
    assert.equal(await page.evaluate(()=>state.tab),'orders');
    assert.equal(await page.locator('.s20-row').count(),0);
    await page.evaluate(()=>{
      state.tab='ozonFeed';
      state.me.board.rows=[{id:'extended',number:'№-123-'.repeat(48),status:'Проверяется статус '.repeat(35),active:true,channel:'Ozon'}];
      renderFeed020('ozonFeed');
    });
    for(const [width,theme] of [[390,'dark'],[390,'light'],[1280,'light'],[1440,'dark']]){
      await page.setViewportSize({width,height:844});
      await page.evaluate(t=>{document.documentElement.dataset.theme=t},theme);
      assert.ok(await rows.locator('.oc-number b').evaluate(b=>b.clientHeight<=48));
      assert.ok((await rows.boundingBox()).height<425);
    }
    await rows.click();
    assert.ok((await page.locator('#modal.show h2').textContent()).includes('№-123-'.repeat(48)));
    await page.evaluate(()=>closeModal());
    assert.deepEqual(await page.evaluate(()=>{
      state.me.board.profile='yunus';
      return [false,true].map(preview=>{
        document.body.classList.toggle('cabinet-readonly',preview);
        const panel=document.createElement('section');
        panel.innerHTML='<dl class="s20-fields"></dl><div class="s20-actions"></div>';
        logistics024(panel,{active:true,channel:'Ozon',items:[{}]});
        return panel.querySelectorAll('.s20-actions button').length;
      });
    }),[1,0]);
    assert.deepEqual(errors,[]);
    console.log('023 feeds OK — mixed list, archive, map, phone, product, role, reset, pagination and 390px');
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
