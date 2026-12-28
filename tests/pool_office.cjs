// Synthetic office board, no calls to the server or real couriers.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium, webkit} = require('playwright');
const read = file=>fs.readFileSync(path.join(__dirname,'..',file),'utf8');

(async()=>{
  const engine=process.env.WEBKIT ? webkit : chromium;
  const browser=await engine.launch(engine===chromium?{executablePath:process.env.CHROMIUM_PATH}:{});
  try{
    const page=await browser.newPage({viewport:{width:390,height:844}});
    const errors=[];
    page.on('pageerror',err=>errors.push(err.message));
    page.setDefaultTimeout(4000);
    await page.route('**/*',route=>route.fulfill({contentType:'text/html',body:
      '<main class="main"><section id="pane-ordersFeed"></section></main><div id="modal" class="modal"><div id="modalBody"></div></div>'}));
    await page.goto('http://127.0.0.1/');
    await page.emulateMedia({reducedMotion:'reduce'});
    for(const style of ['web/app.css','unified/shell.css','unified/sources.css','unified/order-cue.css','unified/order-drawer.css'])
      await page.addStyleTag({content:read(style)});
    await page.evaluate(()=>{
      const base={active:true,channel:'Ozon',delivery:true,status:'Новый',items:[{name:'Плитка',qty:1}],address:'Тестовый адрес'};
      const free={scope:'free',ownerName:null,canAssign:true,version:4,overdue:false};
      const rows=[
        {...base,id:'a',number:'1',pool:{...free,overdue:true},warehouseState:'packed',cb:'ЦБ-42',crmOrderId:'crm-a'},
        {...base,id:'b',number:'2',pool:free,channel:'Яндекс Маркет',warehouseState:'picking',cb:'УУЦБ-43'},
        {...base,id:'wait',number:'3',delivery:false},
        {...base,id:'legacy',number:'4',driver:'Рашад'},
        {...base,id:'dealer',number:'5',channel:'Дилеры'},
        {...base,id:'external',number:'6',fbs:true,delivery:false},
        {...base,id:'pending',number:'7',channel:'Яндекс Маркет',cb:'ЦБ-88'},
      ];
      window.state={live:true,orders:[{id:'crm-a'}],tab:'ordersFeed',
        me:{board:{profile:'director',rows,courierPoolEnabled:true,exchangeEnabled:true}}};
      window.getCaps=()=>({isLead:true,tabs:['orders']});
      window.esc=s=>String(s??'');
      window.allOrderRows023=()=>state.me.board.rows;
      window.renderAll=()=>renderFeed020('ordersFeed');
      window.closeModal=()=>document.getElementById('modal').classList.remove('show');
      window.showToast=msg=>window.toast=msg;
      window.calls=[];
      const interval=window.setInterval.bind(window);
      window.setInterval=(callback,delay,...args)=>delay===10000?(window.poll=callback,1):interval(callback,delay,...args);
      window.epoch=1;
      window.mountExchange021=(_,id)=>calls.push(['legacy',id]);
      window.openWarehouseDispatch027=()=>{};
      window.Api={getSessionEpoch:()=>window.epoch,uuid:()=>crypto.randomUUID(),async req(method,url,body){
        calls.push([method,url,body]);
        if(window.failOnce&&method==='POST'){window.failOnce=false;throw new Error('test network error')}
        if(url==='/api/company/courier-pool/peers') return {couriers:[{id:'id-1',name:'Рашад'},{id:'id-2',name:'Михаил'}]};
        if(url==='/api/company/board')return window.fresh;
        if(method==='POST'){
          const row=url.includes('/a/')?'a':'b';
          const ownerName=body.to_id==='id-1'||row==='b'?'Рашад':'Михаил';
          window.fresh={...state.me.board,rows:state.me.board.rows.map(r=>r.id!==row?r:
            {...r,pool:{scope:'other',canAssign:false,ownerName,version:body.version+1},driver:ownerName,courier026:null})};
          if(row==='b')throw {status:409};
          return {ok:true};
        }
        throw Error(url);
      }};
    });
    for(const file of ['order-cue','logistics024','courier026','sources','order-drawer'])
      await page.addScriptTag({content:read('unified/'+file+'.js')});
    await page.evaluate(()=>renderAll());
    const card=page.locator('#modalBody');
    const rows=page.locator('.s20-row');
    const open=async id=>page.evaluate(id=>openFeedOrder020(id),id);
    const close=()=>page.evaluate(()=>closeModal());
    await open('wait');
    if(process.env.POOL_SCREENSHOTS)await page.screenshot({path:process.env.POOL_SCREENSHOTS+'-wait.png'});
    assert.doesNotMatch(await card.innerText(),/Оформить в CRM/);
    assert.match(await card.innerText(),/Ждём накладную/);
    await close();
    await open('pending');
    assert.doesNotMatch(await card.innerText(),/Оформить в CRM|Накладная получена/);
    assert.match(await card.innerText(),/Ждём накладную/);
    await close();
    assert.match(await page.locator('[data-id="a"]').innerText(),/Собран/);
    assert.match(await page.locator('[data-id="b"]').innerText(),/В сборке/);
    await page.locator('[data-filters]').click();
    if(process.env.POOL_SCREENSHOTS)await page.screenshot({path:process.env.POOL_SCREENSHOTS+'-filters.png'});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.locator('[data-scope=pool]').click();
    assert.equal(await rows.count(),2);
    await page.locator('[data-field=mode]').selectOption('poolLate');
    assert.deepEqual(await rows.locator('b').allTextContents(),['1']);
    await page.locator('[data-results]').click();
    await rows.click();
    const select=card.getByRole('combobox',{name:'Курьер'});
    const assign=card.getByRole('button',{name:'Назначить',exact:true});
    assert.equal(await card.getByRole('button',{name:'Заказ и оплата'}).count(),1);
    assert.equal(await card.locator('[data-warehouse-upload]').count(),0);
    assert.ok(await assign.isDisabled());
    await select.selectOption('id-2');
    assert.equal(await select.inputValue(),'id-2');
    await card.evaluate(el=>Promise.all(el.getAnimations({subtree:true}).map(a=>a.finished.catch(()=>{}))));
    if(process.env.POOL_SCREENSHOTS)await page.screenshot({path:process.env.POOL_SCREENSHOTS+'-assign.png'});
    assert.ok(await card.evaluate(node=>node.scrollWidth<=node.clientWidth&&node.querySelector('.om-scroll').scrollWidth<=node.querySelector('.om-scroll').clientWidth));
    await page.evaluate(()=>window.failOnce=true);
    await assign.click();
    assert.match(await card.locator('[role=status]').innerText(),/Повторите/);
    await assign.click();
    await page.waitForFunction(()=>state.me.board.rows[0].pool.ownerName==='Михаил');
    await close();
    const [post,retry]=await page.evaluate(()=>calls.filter(c=>c[0]==='POST'));
    assert.deepEqual(retry,post);
    assert.equal(post[1],'/api/company/courier/a/claim');
    assert.equal(post[2].to_id,'id-2');
    assert.equal(post[2].version,4);
    assert.match(post[2].request_id,/^[0-9a-f-]{36}$/);
    await page.setViewportSize({width:1280,height:840});
    await page.locator('[data-scope=all]').click();
    if(process.env.POOL_SCREENSHOTS)await page.screenshot({path:process.env.POOL_SCREENSHOTS+'-desktop.png'});
    assert.match(await page.locator('[data-id="a"]').innerText(),/Михаил/);
    await open('a');
    assert.equal(await assign.count(),0);
    await close();
    await open('b');
    await select.selectOption('id-2');
    await assign.click();
    await page.waitForFunction(()=>state.me.board.rows[1].pool.ownerName==='Рашад');
    assert.equal(await assign.count(),0);
    assert.match(await page.locator('[data-id="b"]').innerText(),/Рашад/);
    await close();
    await open('dealer');
    await open('legacy');
    const calls=await page.evaluate(()=>window.calls);
    assert.equal(calls.filter(c=>c[0]==='POST').length,3);
    assert.deepEqual(calls.filter(c=>c[0]==='legacy'&&!['wait','pending'].includes(c[1])).map(c=>c[1]),['dealer','legacy']);
    await close();
    await page.evaluate(()=>{
      document.body.classList.add('cabinet-readonly');
      state.me.board.rows[0].pool={scope:'free',ownerName:null,canAssign:true,version:6};
    });
    await open('a');
    assert.equal(await assign.count(),0);
    await close();
    await page.evaluate(()=>{
      document.body.classList.remove('cabinet-readonly');
      state.me.board.profile='operations';
      state.me.board.rows[0].pool.canAssign=false;
    });
    await open('a');
    assert.equal(await assign.count(),0);
    await close();
    await page.evaluate(()=>{
      state.me.board.profile='yunus';
      state.me.board.rows[0].pool.canAssign=true;
    });
    await open('a');
    await select.selectOption('id-1');
    await page.evaluate(()=>window.epoch++);
    await assign.click();
    assert.equal(await page.evaluate(()=>window.calls.filter(c=>c[0]==='POST').length),3);
    await close();
    await page.evaluate(()=>{
      const row=state.me.board.rows[0];
      row.pool={scope:'other',ownerName:'Михаил',canAssign:true,version:7};
      row.courier026={stage:'accepted',actions:[]};
    });
    await open('a');
    assert.equal(await assign.count(),0);
    await close();
    await page.evaluate(()=>Object.assign(state.me.board.rows[0].courier026,{transfer:'Изменился маршрут',actions:['decline']}));
    await open('a');
    assert.equal(await card.locator('[data-c26=decline]').count(),1);
    await select.selectOption('id-1');
    assert.deepEqual(await select.locator('option').allTextContents(),['Выберите курьера','Рашад']);
    await card.locator('[data-c26=decline]').click();
    await assign.click();
    assert.equal(await page.evaluate(()=>window.calls.filter(c=>c[0]==='POST').length),3);
    await card.locator('.c26-controls').getByText('Отмена').click();
    await assign.click();
    await page.waitForFunction(()=>state.me.board.rows[0].pool.ownerName==='Рашад');
    assert.equal(await page.evaluate(()=>calls.filter(c=>c[0]==='POST').at(-1)[2].version),7);
    await close();
    await page.evaluate(()=>{
      state.me.board.profile='courier';
      state.me.board.rows[0].pool={scope:'free',version:9};
    });
    await open('a');
    assert.equal(await page.locator('#modal.show').count(),0);
    await page.evaluate(async()=>{
      const board=state.me.board;
      window.fresh={...board,rows:board.rows.map(r=>r.id!=='a'?r:
        {...r,pool:{scope:'other',ownerName:'Рашад',version:10}})};
      window.renderCount=0;
      window.renderAll=()=>window.renderCount++;
      document.getElementById('modal').classList.add('show');
      await window.poll();
      closeModal();
      document.activeElement?.blur();
    });
    assert.equal(await page.evaluate(()=>state.me.board.rows[0].pool.scope),'free');
    await page.evaluate(()=>window.poll());
    assert.equal(await page.evaluate(()=>state.me.board.rows[0].pool.scope),'other');
    assert.equal(await page.evaluate(()=>window.renderCount),1);
    await page.evaluate(()=>window.poll());
    assert.equal(await page.evaluate(()=>window.renderCount),1);
    assert.deepEqual(errors,[]);
    console.log('Office courier pool OK: filters, status, claim, 409, legacy routes, preview and access.');
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
