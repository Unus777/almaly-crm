// Real unified shell, local files only. The browser never reaches a company API.
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const {chromium,webkit,devices}=require('playwright');
const root=path.join(__dirname,'..');
const read=f=>fs.readFileSync(path.join(root,f),'utf8');
const shell=read('web/index.html').split('\n').filter(l=>!l.includes('unpkg.com')).join('\n')
  .replace('</head>',()=>read('unified/head.html')+'</head>')
  .replace('<script src="app.js">','<script src="/company/boot.js"></script><script src="app.js">')
  .replace('</body>',()=>read('unified/modules.html')+'</body>');
// Optional smoke test with the deployed MapLibre distribution (verified by the shell's SRI).
const gl=process.env.COURIER_GL_DIR;
async function check(engine,phone){
  const browser=await engine.launch(phone?{}:{executablePath:process.env.CHROMIUM_PATH,args:gl?['--enable-unsafe-swiftshader']:[]});
  try{
    const page=await browser.newPage({...(phone?devices['iPhone 13']:{viewport:{width:1440,height:875}}),
      locale:'ru-RU',serviceWorkers:'block',deviceScaleFactor:1,reducedMotion:'reduce'});
    page.setDefaultTimeout(3400);
    const errors=[],writes=[],roads=[];
    page.on('pageerror',err=>errors.push(err.message));
    await page.route('**/*',async r=>{
      const req=r.request(),{pathname,hostname}=new URL(req.url());
      if(req.method()!=='GET')writes.push(req.method());
      if(hostname==='router.project-osrm.org')roads.push(pathname);
      if(gl&&hostname==='unpkg.com'&&/^\/maplibre-gl@5\.24\.0\/dist\/maplibre-gl\.(css|js)$/.test(pathname)){
        return r.fulfill({path:path.join(gl,path.basename(pathname)),headers:{'Access-Control-Allow-Origin':'*'}});
      }
      if(gl&&hostname==='tiles.openfreemap.org'&&pathname.startsWith('/styles/')){
        return r.fulfill({json:{version:8,sources:{},layers:[{id:'floor',type:'background',paint:{'background-color':'#adc3cd'}}]},
          headers:{'Access-Control-Allow-Origin':'*'}});
      }
      if(hostname!=='127.0.0.1')return r.abort();
      if(pathname==='/')return r.fulfill({contentType:'text/html',body:shell});
      const file=path.join(root,pathname.startsWith('/company/')?pathname.replace('/company/','unified/'):'web'+pathname);
      if(file.startsWith(root+'/')&&/\.(js|css|svg|png|woff2?)$/.test(file)&&fs.existsSync(file))return r.fulfill({path:file});
      return r.abort();
    });
    const shot=async label=>{
      const dir=process.env.COURIER_SHOTS;
      if(dir)await page.screenshot({path:path.join(dir,label+'-'+page.viewportSize().width+'.png')});
    };
    const trigger=async sel=>{
      const loc=typeof sel==='string'?page.locator(sel).first():sel;
      if(phone)await loc.tap();else await loc.click();
      await page.evaluate(()=>new Promise(res=>requestAnimationFrame(()=>requestAnimationFrame(res))));
    };
    const narrow=async()=>{
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1&&
        [...document.querySelectorAll('.cs-card,.cs-sheet,.cs-nav,.cs-tools,.cs-owners')].every(e=>!e.clientWidth||e.scrollWidth<=e.clientWidth+1)),'horizontal overflow');
      assert.deepEqual(errors,[]);
    };
    await page.goto('http://127.0.0.1/');
    await page.addStyleTag({content:'#almalySplash,#entry020{display:none!important}'});
    await page.evaluate(()=>{
      document.documentElement.dataset.theme='dark';
      window.setupShift=(profile='courier',empty=false)=>{
        const local=offset=>new Date(Date.now()+86400000*offset).toLocaleDateString('sv-SE',{timeZone:'Europe/Moscow'});
        const driver=profile==='courier'?'Рашад':'Михаил';
        const row=(id,data={})=>({id,number:'DL-00'+id,cb:'ЦБ-000'+id,driver,channel:'Дилеры',day:local(0),
          window:'12:00–15:00',active:true,delivery:true,status:'Новый',pt:[37.64,55.77],address:'Москва, ул. Садовая, 12',
          phone:'+7 999 000-01-00',name:'Получатель',packs:'4 уп · Сатин 60×60 | Всего упаковок: 4 | Вес 1С: 144 кг',
          items:[{wh:'Балашиха',sqm:5.76}],courier026:{stage:'assigned',actions:['accept','note','transfer'],revision:'one',assembly:'packed'},...data});
        const rows=[row('1',{trip024:{cash:'3200',pay:'1200',foreman:'8 999 111 22 33'},doc:{name:'1.pdf',at:'1'}}),
          row('2',{channel:'Ozon',number:'123456789-0010-1',pt:[37.53,55.72],day:local(1),address:'Москва, ул. Полевая, 24'}),
          row('3',{day:local(-1),channel:'Яндекс Маркет',address:'Балашиха, проспект Ленина, 4',pt:[37.93,55.78],
            courier026:{stage:'departed',actions:['arrive','note','transfer'],revision:'three'}}),
          row('4',{day:'',pt:null,phone:'',address:'Уточнить подъезд '+('длинный адрес '.repeat(22)),packs:'1 уп · Плитка; '.repeat(50)+' | Всего упаковок: 50 | Вес 1С: 1800 кг'}),
          row('5',{active:false,day:local(-2),status:'Отменён',courier026:null}),
          row('6',{courier026:{stage:'delivered',actions:[]}}),row('7',{fbs:true}),
          row('8',{cb:'УУЦБ-00008',number:'DL-008-R1',phone:'',address:'Москва, ул. Садовая, 12',trip024:{pay:'900',returnNote:'да'}})];
        history.replaceState(null,'','/');
        state.live=true;state.mode='live';state.orders=[];state.rawShipments=[];state.staff=[];
        state.me={login:profile,id:profile,roles:['courier'],display_name:driver,channels:[],
          board:{profile,rows:empty?[]:rows,books:{},tasks:[],stock:[],warehouse:[]}};
        Api.req=async(method,url,body)=>{
          if(method==='GET'&&url==='/api/company/board')return structuredClone(state.me.board);
          if(method==='POST'&&url==='/api/company/courier/1'){
            window.commands.push(body);
            state.me.board.rows[0].courier026={stage:'accepted',actions:['agree','note','transfer'],revision:'two'};
            return {stage:'accepted'};
          }
          throw Error('Unexpected request');
        };
        window.commands=[];
        closeLoginScreen();renderAll();
      };
      window.setupShift('courier',true);
      state.rawShipments=[{id:'wh',courier_id:state.me.id,method:'courier',state:'planned',
        address:'Тестовый адрес',number_1c:'УУЦБ-9907',weight_kg:'144',m2:'7.2',
        packs_text:'4 уп · VHF600501 (60×60) | Всего: 4 уп · 7.2 м² · 144 кг'}];
      renderAll();
    });
    const warehouseTrip=page.locator('#pane-routes [data-stop-id="native-wh"]');
    assert.match(await warehouseTrip.innerText(),/УУЦБ-9907/);
    assert.equal(await warehouseTrip.locator('.cs-load').innerText(),'4 уп. · 144 кг · 7,2 м²');
    assert.equal(await warehouseTrip.locator('[data-cs-action=depart]').innerText(),'Выехал');
    await narrow();
    await page.evaluate(()=>window.setupShift());
    const tabs='.cs-nav:visible [data-cs-tab]';
    const tab=k=>trigger(tabs+'[data-cs-tab="'+k+'"]');
    assert.deepEqual(errors,[]);
    assert.deepEqual(await page.locator(tabs+' > span').allTextContents(),['Сегодня','Все','Карта','Архив']);
    assert.deepEqual(await page.locator(tabs+' > .cs-tab-cnt').allTextContents(),['4','2']);
    assert.equal(await page.locator('#sideNav [data-company=courier]').count(),0);
    const list='#pane-routes .cs-card';
    const ids=async()=>page.locator(list).evaluateAll(ns=>ns.map(n=>n.dataset.stopId));
    assert.deepEqual(await ids(),['1','8','3','4']);
    const current=page.locator('[data-stop-id="1"] .cs-actions');
    assert.equal(await current.locator('[data-cs-action]').innerText(),'Принять');
    assert.equal(await current.locator('[data-cs-pdf]').innerText(),'Лист 1С');
    assert.equal(await current.locator('a[href^="tel:"]').getAttribute('aria-label'),'Позвонить');
    assert.equal(await current.locator('button,a').count(),3);
    const sizes=await current.locator('button,a').evaluateAll(nodes=>nodes.map(n=>n.getBoundingClientRect()));
    assert.ok(sizes.every(r=>r.height>=44&&Math.abs(r.top-sizes[0].top)<1));
    assert.equal(await page.locator('[data-stop-id="3"] [data-cs-action]').innerText(),'На месте');
    await narrow();await shot('today');
    await tab('all');
    assert.equal((await ids()).length,5);
    await trigger('[data-stop-id="1"] [data-id]');
    await page.locator('#modal.show [data-c26=accept]').waitFor();
    assert.equal(await page.locator('#modal [data-pdf]').count(),1);
    assert.ok(await page.locator('#modal a[href="tel:+79991112233"]').count());
    assert.equal(await page.locator('#orderSheet.show').count(),0);
    await trigger('#modal .xbtn');
    await trigger('[data-stop-id="1"] [data-cs-action=accept]');
    await page.waitForFunction(()=>window.commands.length===1);
    assert.deepEqual(await page.evaluate(()=>commands.map(c=>[c.action,c.revision,!!c.request_id])),[['accept','one',true]]);
    await page.locator('[data-stop-id="1"] [data-cs-action=agree]').waitFor();
    await page.evaluate(()=>{
      state.me.board.rows[0].courier026={stage:'arrived',actions:['deliver','note','transfer'],revision:'finish'};
      renderAll();
    });
    const finalStep=page.locator('[data-stop-id="1"] [data-cs-action=deliver]');
    assert.equal(await finalStep.innerText(),'Вручён');
    await trigger(finalStep);
    await page.waitForFunction(()=>window.commands.length===2);
    assert.deepEqual(await page.evaluate(()=>[commands[1].action,commands[1].confirmed,commands[1].revision]),['deliver',true,'finish']);
    await tab('history');
    assert.deepEqual((await ids()).sort(),['5','6']);
    assert.equal(await page.locator(list+' [data-cs-action]').count(),0);
    await tab('all');
    await page.locator('#pane-routes input[type=search]').fill('цб 8');
    assert.deepEqual(await ids(),['8']);
    assert.equal(await page.locator('[data-stop-id="8"] .cs-num').first().textContent(),'2');
    await trigger('#pane-routes [data-cs-reset]');
    await trigger('#pane-routes [data-cs-filters]');
    await trigger('#pane-routes [data-choice=tomorrow]');
    assert.deepEqual(await ids(),['2']);
    await trigger('#pane-routes [data-cs-filters]');
    await narrow();
    await tab('map');
    const map=page.locator('#pane-map.active');
    await map.locator('[data-pin="2"]').waitFor();
    assert.equal(await map.locator('[data-pin]').count(),1);
    // Unit Calc courier.html: floating tabs, drop pins, "peek" stop tray and two map controls.
    assert.equal(await map.locator('#msheet').getAttribute('data-state'),'peek');
    assert.equal(await map.locator('.mtop .mbtn').count(),2);
    assert.equal(await map.locator('.pin-w .pin.st-n .pin-h').count(),1);
    assert.equal(await map.locator('#mapFilters #tripFind').count(),1);
    assert.equal(await map.locator('.tabbar .tabs button').count(),4);
    assert.ok((await map.locator('.tabbar').boundingBox()).y>page.viewportSize().height-104);
    assert.equal(await map.locator('.mleg span:visible').count(),2);
    assert.equal(await map.locator('.maplibregl-map').count(),gl?1:0,'wrong map layer');
    assert.equal(await map.locator('[data-pin="2"] b').textContent(),'3');
    assert.equal(await map.locator('[data-cs-route]').getAttribute('href'),'https://yandex.ru/maps/?rtext=~55.72,37.53&rtt=auto');
    const rect=await map.boundingBox();
    assert.equal(rect.width,page.viewportSize().width);
    assert.equal(rect.height,page.viewportSize().height);
    await trigger('[data-pin="2"]');
    assert.equal(await map.locator('.cs-card').count(),1);
    assert.equal(await map.locator('.cs-card').getAttribute('data-stop-id'),'2');
    assert.equal(await map.locator('#msheet').getAttribute('data-state'),'hide');
    assert.ok(await map.locator('.mcard.show .mc .facts').isVisible());
    await trigger('#pane-map [data-cs-close]');
    await trigger('#pane-map [data-cs-reset]');
    await page.waitForFunction(()=>document.querySelectorAll('#pane-map .zpin').length===4);
    await page.waitForTimeout(210);
    assert.equal(await map.locator('[data-pin="5"],[data-pin="6"],[data-pin="7"],[data-pin="4"]').count(),0);
    assert.equal(await map.locator('.pin.dl').count(),2);
    assert.equal(await map.locator('.pin.st-r').count(),1);
    await trigger('#pane-map [data-cs-filters]');
    await trigger('#pane-map [data-choice=return]');
    await trigger('#mapApply');
    assert.ok(await map.locator('[data-cs-toggle]').evaluate(b=>{
      const r=b.getBoundingClientRect();
      return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
    }),'collapsed stop list must be reachable after applying a filter');
    assert.equal(await map.locator('.pin-h b').allTextContents().then(s=>s.join()),'2');
    await trigger('#pane-map [data-cs-reset]');
    await page.waitForTimeout(100);
    const pins=await map.locator('[data-pin]').evaluateAll(ls=>ls.map(n=>{const r=n.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}));
    assert.ok(Math.hypot(pins[0][0]-pins[1][0],pins[0][1]-pins[1][1])>=30);
    assert.equal(await map.locator('[data-cs-route]').getAttribute('href'),'https://yandex.ru/maps/?rtext=~55.77,37.64~55.77,37.64~55.72,37.53~55.78,37.93&rtt=auto');
    await narrow();await shot(gl?'gl':'map');
    if(gl){
      if(await map.locator('#msheet').getAttribute('data-state')!=='open')await trigger('#pane-map [data-cs-toggle]');
      await page.waitForFunction(()=>document.querySelector('#atRoad024')?.getAttribute('aria-pressed')==='true');
      assert.ok(roads.includes('/route/v1/driving/37.640000,55.770000;37.640000,55.770000;37.530000,55.720000;37.930000,55.780000'));
      await trigger('#atRoad024');
      assert.equal(await map.locator('#atRoad024').getAttribute('aria-pressed'),'false');
      await trigger('#atRoad024');
      assert.equal(await map.locator('#atRoad024').getAttribute('aria-pressed'),'true');
      roads.length=0;
      await trigger('#pane-map [data-cs-toggle]');
    }
    await trigger('#pane-map [data-pin="8"]');
    assert.equal(await map.locator('.cs-card').getAttribute('data-stop-id'),'8');
    await narrow();await shot('selected');
    if(phone){
      const top=(await map.locator('#mcard').boundingBox()).y;
      const pin=await map.locator('[data-pin="8"]').boundingBox();
      assert.ok(pin.y+pin.height<top,'selected map pin is covered by the sheet');
    }
    await trigger('#pane-map [data-cs-close]');
    await trigger('#atFit');
    assert.ok(await map.locator('[data-pin]').evaluateAll(ls=>ls.length===4&&ls.every(b=>{
      const r=b.getBoundingClientRect();
      return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
    })),'all four stops must be reachable after restoring full route');
    const handle=map.locator('[data-cs-toggle]');
    if(!phone){
      const rect=await handle.boundingBox();
      await page.mouse.move(rect.x+rect.width/2,rect.y+14);
      await page.mouse.down();
      await page.mouse.move(rect.x+rect.width/2,rect.y-72,{steps:6});
      await page.mouse.up();
      assert.equal(await handle.getAttribute('aria-expanded'),'true','swipe opens tray');
    }else if(await handle.getAttribute('aria-expanded')!=='true')await trigger(handle);
    assert.equal(await map.locator('#msheet').getAttribute('data-state'),'open');
    await map.locator('[data-cs-stop="4"]').waitFor();
    await narrow();await shot('stops');
    await trigger('#pane-map [data-cs-stop="4"]');
    await page.locator('#modal.show .oc-heading').waitFor();
    assert.equal(await page.locator('#modal [data-location]').count(),0);
    await trigger('#modal .xbtn');
    await trigger('#pane-map [data-cs-stop="1"]');
    assert.equal(await map.locator('.cs-card').getAttribute('data-stop-id'),'1');
    await page.evaluate(()=>{
      state.me.board.rows[0].courier026={stage:'accepted',actions:['note','transfer'],revision:'updated-by-supervisor'};
      renderAll();
    });
    assert.equal(await map.locator('[data-cs-action]').count(),0,'refresh removes revoked actions');
    assert.equal(await map.locator('.cs-card a[href^="yandexnavi:"]').count(),1);
    assert.equal(await map.locator('.cs-card a[href^="https://yandex.ru/maps/"]').count(),1);
    if(phone)assert.equal(await map.locator('.cs-card a[href^="https://maps.apple.com/"]').count(),1);
    await trigger('#pane-map [data-id="1"]');
    await page.locator('#modal.show .oc-heading').waitFor();
    assert.equal(await page.locator('#orderSheet.show').count(),0);
    await trigger('#modal .xbtn');
    await trigger('#pane-map [data-cs-close]');
    await map.locator('input').fill('НЕТ-ТАКОГО');
    assert.equal(await map.locator('[data-pin]').count(),0);
    assert.equal(await map.locator('[data-cs-route][href]').count(),0);
    await trigger('#pane-map [data-cs-reset]');
    await trigger('#pane-map [data-cs-theme]');
    assert.equal(await page.evaluate(()=>document.documentElement.dataset.theme),'light');
    await page.waitForTimeout(180);
    await shot('light-map');
    await page.evaluate(()=>{
      window.positionCalls=0;
      Object.defineProperty(navigator,'geolocation',{configurable:true,value:{getCurrentPosition:function(success,error){
        window.positionCalls++;
        if(window.positionCalls===1)error({code:1});
        else success({coords:{longitude:37.93,latitude:55.78,accuracy:6}});
      }}});
    });
    await trigger('#atLocate');
    assert.match(await map.locator('.cs-map-message').innerText(),/доступ/);
    await trigger('#atLocate');
    assert.equal(await map.locator('[data-pin="3"] b').textContent(),'1');
    assert.equal(await page.evaluate(()=>window.positionCalls),2);
    await tab('all');
    assert.equal((await ids())[0],'3');
    await page.evaluate(()=>{window.setupShift('courier2');window.setupShift()});
    await tab('today');
    await trigger('[data-stop-id="3"] [data-cs-locate]');
    await map.locator('[data-stop-id="3"]').waitFor();
    await tab('today');
    assert.deepEqual(await ids(),['1','8','3','4']);
    await narrow();await shot('light');
    assert.equal((await page.locator('#sideNav [data-company=routes] .cnt').textContent()).trim(),'5');
    await page.evaluate(()=>{window.companyNavigate('tasks');});
    assert.ok(await page.isVisible('#pane-tasks'));
    await page.evaluate(()=>window.companyNavigate('routes'));
    await narrow();
    await tab('map');
    await trigger('[data-pin="3"]');
    await page.evaluate(()=>{state.me.board.rows=state.me.board.rows.filter(r=>r.id!=='3');renderAll()});
    assert.equal(await map.locator('[data-pin="3"],[data-stop-id="3"]').count(),0);
    await tab('all');
    await trigger('[data-stop-id="1"] [data-id]');
    await trigger('#modal.show [data-location]');
    await map.locator('[data-stop-id="1"]').waitFor();
    assert.equal(await page.locator('#modal.show').count(),0);
    await page.evaluate(()=>{
      state.me.board.rows=state.me.board.rows.filter(r=>r.id==='4');renderAll();
    });
    assert.equal(await map.locator('[data-pin]').count(),0);
    assert.ok((await map.locator('.cs-stats').textContent()).includes('Нет точек на карте'));
    assert.equal(await map.locator('a[data-cs-route][href]').count(),0);
    await trigger('#pane-map [data-cs-toggle]');
    await trigger('#pane-map [data-cs-stop="4"]');
    await page.locator('#modal.show .oc-heading').waitFor();
    assert.ok(await page.locator('#modal.show a[href^="https://yandex.ru/maps/?text="]').count());
    await trigger('#modal .xbtn');
    await page.evaluate(()=>window.setupShift('courier2',true));
    assert.deepEqual(await ids(),[]);
    assert.equal(await page.locator('.zpin').count(),0);
    assert.equal(await page.locator('.cs-card').count(),0);
    // The automatic road toggle may have recalculated the original synthetic route.
    const originalStops=['37.640000,55.770000','37.530000,55.720000','37.930000,55.780000'];
    assert.ok(roads.every(p=>gl&&p.split('/').pop().split(';').every(stop=>originalStops.includes(stop))));
    roads.length=0;
    // Both couriers see a projected address. Only the owner sees private details and actions.
    await page.evaluate(()=>{
      window.setupShift('courier');
      const mine=state.me.board.rows[0];
      mine.pool={scope:'mine',ownerName:'Рашад',canClaim:false,version:1};
      mine.warehouseState='picking';
      mine.courier026={...mine.courier026,stage:'agreed',actions:['depart','note']};
      const shared=(id,x,scope,ownerName,address)=>({...mine,id,channel:'Ozon',number:'12345-'+id,cb:'ЦБ-24'+id,
        pt:[x,55.78],address,driver:ownerName,weight:260,warehouseState:'packed',
        pool:{scope,ownerName,canClaim:scope==='free',version:7}});
      const first=shared('21',37.94,'free',null,'Москва, ул. Цветочная, 7');
      const second=shared('22',37.98,'free',null,'Москва, ул. Луговая, 14');
      const peer=shared('23',37.76,'other','Михаил','Москва, ул. Лесная, 18');
      const board=state.me.board;
      board.courierPoolEnabled=true;
      board.rows=[mine,first,second,peer];
      window.claims=[];
      const server=structuredClone(board);
      Api.req=async(method,url,body)=>{
        if(method==='GET'&&url==='/api/company/board')return structuredClone(server);
        if(method==='GET'&&url==='/api/company/courier-peers')return {couriers:[{id:'m',name:'Михаил'}]};
        if(method==='POST'&&url==='/api/company/courier/22/handoff'){
          if(body.to_id!=='m'||!body.request_id)throw Error('Missing target');
          server.rows[2].pool={scope:'other',ownerName:'Михаил',canClaim:false,version:9};
          return {ok:true};
        }
        const key=url.match(/^\/api\/company\/courier\/(21|22)\/claim$/)?.[1];
        if(!key||method!=='POST')throw Error('Unexpected request');
        claims.push([key,body.version,!!body.request_id]);
        const order=server.rows.find(r=>r.id===key);
        const lost=key==='21';
        order.pool={scope:lost?'other':'mine',ownerName:lost?'Михаил':'Рашад',canClaim:false,version:8};
        order.driver=order.pool.ownerName;
        if(lost)throw Object.assign(Error('conflict'),{status:409});
        return {ok:true};
      };
      companyNavigate('routes');
    });
    await tab('today');
    assert.deepEqual(await ids(),['1']);
    assert.equal(await page.evaluate(()=>countFeed020('routes')),1);
    assert.deepEqual(await page.evaluate(()=>external020().shipments.map(r=>r.id)),['ext-1']);
    await page.evaluate(()=>{openFeedOrder020('21');openFeedOrder020('ext-23')});
    assert.equal(await page.locator('#modal.show').count(),0);
    assert.match(await page.locator('.cs-metrics').innerText(),/0 из 1/);
    assert.equal(await page.locator('[data-cs-action=depart]').count(),0);
    assert.match(await page.locator(list).innerText(),/Собирают/);
    await trigger('[data-stop-id="1"] [data-id]');
    assert.equal(await page.locator('#modal [data-c26=depart]').count(),0);
    await trigger('#modal .xbtn');
    const owner=key=>trigger('[data-cs-owner="'+key+'"]:visible');
    assert.match(await page.locator('[data-cs-owner="free"]:visible').innerText(),/2/);
    await owner('free');
    assert.deepEqual(await ids(),['21','22']);
    const unsafe='[data-cs-pdf],[data-id],[data-cs-hand],a,[data-cs-action]';
    assert.equal(await page.locator(list).locator(unsafe).count(),0);
    assert.match(await page.locator(list).first().innerText(),/260 кг/);
    assert.match(await page.locator(list).first().innerText(),/Можно забирать/);
    await narrow();await shot('pool-free');
    await trigger('[data-stop-id="21"] [data-cs-claim]');
    await page.waitForFunction(()=>window.claims.length===1);
    assert.deepEqual(await ids(),['22']);
    await owner('all');
    assert.match(await page.locator('[data-stop-id="21"]').innerText(),/Михаил/);
    assert.equal(await page.locator('[data-stop-id="21"]').locator(unsafe).count(),0);
    await tab('map');
    await map.locator('[data-pin="23"]').waitFor();
    assert.equal(await map.locator('[data-pin]').count(),4);
    assert.equal(await map.locator('[data-cs-owner="all"]').getAttribute('aria-pressed'),'true');
    assert.notEqual(...await map.locator('[data-cs-owner="mine"],[data-cs-owner="all"]').evaluateAll(buttons=>buttons.map(b=>getComputedStyle(b).backgroundColor)));
    assert.equal(await map.locator('[data-cs-route]').getAttribute('href'),'https://yandex.ru/maps/?rtext=~55.77,37.64&rtt=auto');
    assert.ok(await map.locator('#atRouteMeta').isHidden());
    await narrow();await shot('pool-map');
    await trigger('[data-pin="23"]');
    assert.equal(await map.locator('#mcard').locator(unsafe+', [data-cs-claim]').count(),0);
    assert.match(await map.locator('#mcard').innerText(),/Михаил/);
    await trigger('#pane-map [data-cs-close]');
    await owner('free');
    assert.equal(await map.locator('[data-cs-route][href]').count(),0);
    await trigger('[data-pin="22"]');
    assert.equal(await map.locator('#mcard').locator(unsafe).count(),0);
    await narrow();await shot('pool-stop');
    assert.deepEqual(roads,[],'shared coordinates must never enter a personal route');
    await trigger('#mcard [data-cs-claim]');
    await page.waitForFunction(()=>window.claims.length===2);
    assert.deepEqual(await page.evaluate(()=>claims),[['21',7,true],['22',7,true]]);
    await owner('mine');
    await tab('today');
    assert.deepEqual(await ids(),['1','22']);
    assert.ok(await page.locator('[data-stop-id="22"] [data-cs-hand]').count());
    assert.match(await page.locator('.cs-metrics').innerText(),/1 из 2/);
    await page.evaluate(()=>{state.me.board.rows[2].warehouseState='shipped';renderAll()});
    assert.equal(await page.locator('[data-stop-id="22"] [data-cs-action=depart]').count(),1);
    await narrow();await shot('pool-today');
    await page.evaluate(()=>{
      const peer=state.me.board.rows[3];
      peer.pool={scope:'free',ownerName:null,canClaim:true,version:9};
      peer.pt=null;
      renderAll();
    });
    await owner('free');
    assert.deepEqual(await ids(),['23']);
    await tab('map');
    await trigger('#pane-map [data-cs-toggle]');
    await trigger('#pane-map [data-cs-stop="23"]');
    assert.equal(await map.locator('#mcard [data-cs-claim]').count(),1);
    await page.evaluate(()=>{
      state.me.board.rows[3].pool={scope:'other',ownerName:'Михаил',canClaim:false,version:10};
      renderAll();
    });
    assert.equal(await map.locator('#mcard [data-cs-claim]').count(),0);
    assert.equal(await map.locator('[data-cs-stop="23"]').count(),0);
    await tab('today');
    await owner('mine');
    await trigger('[data-stop-id="22"] [data-id]');
    await trigger('#modal .cs-hand-detail[data-cs-hand="22"]');
    await trigger('[data-hand-go]');
    await page.waitForFunction(()=>state.me.board.rows[2].pool.scope==='other');
    assert.equal(await page.locator('#modalBody .c26').count(),0);
    assert.deepEqual(await ids(),['1']);
    await owner('all');
    assert.equal(await page.locator('[data-stop-id="22"]').locator(unsafe+', [data-cs-claim]').count(),0);
    assert.match(await page.locator('[data-stop-id="22"]').innerText(),/Михаил/);
    // Installed PWA. Check the existing profile path without contacting a push service.
    await page.evaluate(()=>{
      window.requests=0;
      Object.defineProperty(navigator,'standalone',{configurable:true,value:true});
      Object.defineProperty(navigator,'serviceWorker',{configurable:true,value:{ready:Promise.resolve({pushManager:{getSubscription:async()=>null}})}});
      Object.defineProperty(window,'PushManager',{configurable:true,value:class PushManager{}});
      Object.defineProperty(window,'Notification',{configurable:true,value:{permission:'default',
        requestPermission:async()=>{requests++;return 'denied'}}});
      Api.getVapidPublicKey=async()=>({enabled:true,public_key:'synthetic'});
      AlmalyNotifications.push.swReg=null;
    });
    await trigger(phone?'#mobAccountBtn':'#sideAccountBtn');
    await shot('pool-push');
    assert.deepEqual(errors,[]);
    const toggle=page.getByRole('switch',{name:'Уведомления на этом устройстве'});
    await toggle.waitFor();
    assert.ok(await toggle.isEnabled());
    assert.equal(await page.evaluate(()=>requests),0);
    await trigger(toggle);
    assert.equal(await page.evaluate(()=>requests),1);
    await trigger('#modal .xbtn');
    await narrow();
    assert.deepEqual(writes,[]);
    // Only the two accepted stops may be routed, and only after the successful claim.
    assert.ok(roads.every(p=>gl&&p==='/route/v1/driving/37.640000,55.770000;37.980000,55.780000'));
    console.log(engine.name(),'verified courier workspace');
  }finally{await browser.close()}
}
(async()=>{await check(chromium,false);if(!gl)await check(webkit,true)})().catch(err=>{console.error(err);process.exitCode=1});
