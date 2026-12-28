// Run through python -m tests.company_controls on a disposable DB.
// Count completed Playwright clicks only. Repeats use the same action key
// across profiles. Counts describe exercised paths, not all available controls.
// No changes are submitted, and no push, phone or navigation app is invoked.
const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const origin=process.argv[2];
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+\/$/);
const counts=new Map(), failures=[];
let fields=0,modals=0,sections=0;
function problem(message) {
  failures.push(message);
  console.error("ERROR",message);
}
async function runRole(browser,role) {
  const page=await browser.newPage({viewport:{width:1360,height:840},reducedMotion:"reduce",serviceWorkers:"block"});
  page.setDefaultTimeout(2800);
  let tab="start",step="load";
  const fail=text=>problem([role,tab,step,text].join(" | "));
  await page.context().route("**/*",route=>{
    const req=route.request(),url=req.url();
    if(url.startsWith(origin)){
      if(req.method()==="GET" || (req.method()==="POST"&&
          (url===origin+"training/enter/"+role || url===origin+"api/auth/logout")))return route.continue();
    }
    fail("Blocked "+req.method()+" "+new URL(url).pathname);
    return route.abort();
  });
  page.on("pageerror",err=>fail(err.message));
  page.on("response",r=>{if(r.status()>=400)fail(r.status()+" "+new URL(r.url()).pathname)});
  page.on("dialog",async d=>{fail("Unexpected "+d.type());await d.dismiss()});
  const get=selector=>typeof selector==="string"?page.locator(selector).first():selector;
  const click=async(selector,key)=>{
    step=key;
    await get(selector).click();
    counts.set(key,1+(counts.get(key)||0));
  };
  const select=async(selector,idx)=>{
    const el=get(selector);
    step="select "+selector;
    await el.selectOption({index:idx});
    fields++;
  };
  const type=async(selector,text)=>{
    step="search "+selector;
    await get(selector).fill(text);
    fields++;
  };
  async function saveFile(selector,key,format) {
    const [download]=await Promise.all([page.waitForEvent("download"),click(selector,key)]);
    assert.match(download.suggestedFilename(),format);
    assert.equal(await download.failure(),null);
  }
  async function search(selector,result){
    const cards=get(result);
    await cards.waitFor();
    await type(selector,"no_match_8293154");
    await cards.waitFor({state:"hidden"});
    await type(selector,"");
    await cards.waitFor();
  }
  async function switches(selector,key,attr="aria-pressed"){
    const buttons=page.locator(selector);
    const n=await buttons.count();
    assert.ok(n>0,"No buttons for "+selector);
    for(let i=1;i<=n;i++){
      const index=i%n;
      await click(buttons.nth(index),key+"/"+index);
      assert.equal(await buttons.nth(index).getAttribute(attr),"true",key+" selection");
    }
  }
  async function dialog(selector,key,inspect){
    await click(selector,key);
    await get("#modal.show #modalBody").waitFor();
    assert.ok((await get("#modalBody").innerText()).trim().length>4,"Empty modal");
    const width=await page.evaluate(()=>[modalBody.clientWidth,modalBody.scrollWidth]);
    if(width[0]+2<width[1])fail("Modal overflow "+width.join(" / "));
    if(inspect)await inspect();
    await click('#modalBody .xbtn[onclick*="closeModal"], #modalBody button[aria-label="Закрыть"]',"modal/close");
    await get("#modal.show").waitFor({state:"hidden"});
    modals++;
  }
  const go=async key=>{
    tab=key;
    const nav='#sideNav [data-company="'+key+'"]';
    await click(nav,"navigate/"+key);
    await get(nav+'[aria-current="page"]').waitFor({state:"attached"});
    await get("#pane-"+(key==="clients"?"deals":key)+".active").waitFor();
    sections++;
  };
  async function notificationPanel(){
    await click("[data-notif-bell]","notifications/show");
    await get("#notifPopover.show").waitFor();
    for(const i of [1,0]){
      const filter=page.locator("#notifPopover .nf-tabs button").nth(i);
      await click(filter,"notifications/filter/"+i);
      assert.equal(await filter.getAttribute("aria-selected"),"true");
      assert.ok(await get("#notifPopover.show").isVisible(),"notification panel closed unexpectedly");
    }
    await click("#notifPopover .nf-head .xbtn","notifications/close");
    await get("#notifPopover.show").waitFor({state:"hidden"});
  }
  async function dispatch(){
    const frame=page.frameLocator("#pane-dispatch iframe");
    const el=s=>frame.locator(s).first();
    await el("#otabs button").waitFor();
    for(const mode of ["fresh","ahead","archive","today"]){
      const target=el('[data-otab="'+mode+'"]');
      await click(target,"board/"+mode);
      assert.equal(await target.getAttribute("aria-selected"),"true");
      if(mode==="archive")for(const range of ["1","7","30","all"]){
        await click(el('[data-arch="'+range+'"]'),"board/archive/"+range);
      }
    }
    await select(el("#dispatchSource"),1);
    await select(el("#dispatchCourier"),1);
    await click(el("#dispatchClear"),"board/reset");
    await type(el("#find"),"1703");
    await click(el("[data-card] button"),"board/details");
    await get("#orderSheet.show").waitFor();
    await get('#sheetBody [data-related="clients"]').waitFor();
    await click("#sheetBody .xbtn","drawer/close");
    await type(el("#find"),"");
    await click(el("#dispatchMap"),"board/map");
    await click("#atBack","map/back");
    await get("#pane-dispatch.active").waitFor();
  }
  async function map(){
    await get(".zpin").waitFor();
    if(role==="director"||role==="courier"){
      for(const id of ["atPlus","atMinus","atFit"]){
        await click("#"+id,"map/"+id);
      }
      for(const expanded of ["false","true"]){
        await click("#atToggle","map/toggle");
        assert.equal(await get("#atToggle").getAttribute("aria-expanded"),expanded);
      }
      const all=await page.locator(".zpin").count();
      const criteria=role==="director"?["atDriver","atDay","atState","atChannel"]:["atDay","atState"];
      for(const key of criteria){
        const selector="#"+key;
        const options=await get(selector).locator("option").count();
        assert.ok(options>1,key);
        await select(selector,1);
        const filtered=await page.locator(".zpin").count();
        assert.ok(filtered>0&&filtered<=all,key);
        if(options>2)assert.ok(filtered<all,key);
        await click("#atReset","map/reset");
        assert.equal(await page.locator(".zpin").count(),all);
      }
      await search("#atFind",".zpin");
      await click("[data-focus]","map/list");
      await get("#atCard button").waitFor();
      await click("#atCard .at-close","map/close");
      await get("#atCard").waitFor({state:"hidden"});
      await click("#atFit","map/fit");
      if(role==="director"){
        await type("#atFind","1703");
        await click(".zpin","map/marker");
        await click("#atCard button","map/open-order");
        await click("#orderSheet.show .xbtn","drawer/close");
      }
    }
    await click("#atBack","map/back");
    await get("#pane-map.active").waitFor({state:"hidden"});
  }
  async function reports(){
    if(role==="director"){
      for(const location of ["office","lyublino","tver","yauza","balashikha"]){
        const item='.ct-books [data-book="'+location+'"]';
        await click(item,"cash/"+location);
        await get(item+'[aria-pressed="true"]').waitFor();
        await get(".company-ledger").waitFor();
      }
    }else if(role==="operations")return;
    for(const kind of ["sale","expense"])await dialog('[data-entry="'+kind+'"]',"cash/"+kind,async()=>{
      assert.equal(await get("#ceOp").inputValue(),kind==="sale"?"приход":"расход");
      if(role!=="tel"||kind!=="sale")return;
      assert.equal(await get("#ceCat").inputValue(),"Продажа");
      const index=await get("#ceOrderId").evaluate(el=>[...el.options].findIndex(x=>x.text.includes("1703")));
      assert.ok(index>0,"Avito order missing from cash form");
      await select("#ceOrderId",index);
      assert.equal(await get("#ceM2").inputValue(),"","m² must not be counted twice");
      assert.ok(await get("#ceRecordPay").isChecked());
      await type("#ceSum","99999999");
      await get(".ct-entry-hint.ct-caution").waitFor();
      await select("#ceCat",1);
      assert.equal(await get("#ceOrderId").inputValue(),"");
      assert.equal(await get("#ceClient").inputValue(),"");
      assert.equal(await get("#ceSum").inputValue(),"");
    });
    if(role==="office")assert.equal(await page.locator('[data-entry="inkass"]').count(),0);
    else await dialog('[data-entry="inkass"]',"cash/inkass");
    await click("[data-cash-detail]","cash/detail");
    await click('[data-cash-action="close"]',"cash/close");
    if(role==="director"){
      await saveFile("#companyCashCSV","cash/export",/\.csv$/i);
      for(const dir of ["-1","1"]){
        const before=await get("#ctMonth").inputValue();
        await click('[data-month-step="'+dir+'"]',"cash/step/"+dir);
        await page.waitForFunction(old=>document.querySelector("#ctMonth").value!==old,before);
      }
      await search("#cashSearch",".company-ledger tr[data-entity-id]");
      for(const key of ["#companyCashType","#companyCashMethod"]){
        await select(key,1);
        await click("[data-clear-cash]","cash/reset");
      }
    }
  }
  async function analytics(){
    await page.waitForFunction(()=>!AlmalyOps.reportLoading);
    const reports=page.locator("#pane-analytics .chip");
    assert.equal(await reports.count(),12);
    for(let i=0;i<12;i++){
      const item=reports.nth(i);
      await click(item,"analytics/report/"+i);
      await page.waitForFunction(()=>!AlmalyOps.reportLoading);
      assert.equal(await item.getAttribute("aria-pressed"),"true");
      assert.ok(await page.evaluate(()=>Array.isArray(AlmalyOps.reportRows)));
    }
    const presets=page.locator('#pane-analytics [onclick*="setReportPreset"]');
    for(let i=0;i<await presets.count();i++){
      await click(presets.nth(i),"analytics/period/"+i);
      await page.waitForFunction(()=>!AlmalyOps.reportLoading);
      assert.ok(await page.evaluate(()=>Array.isArray(AlmalyOps.reportRows)));
    }
    await saveFile('#pane-analytics [onclick*="exportReportCsv"]',"analytics/export",/\.csv$/i);
  }
  async function fieldStaff(root,key){
    const warehouse=key==="warehouse";
    await switches(root+" .chip[aria-pressed]",key+"/filter");
    const input=root+" input[type=search]";
    await type(input,"no_match_8293154");
    await click(root+" .field-clear",key+"/reset");
    assert.equal(await get(input).inputValue(),"");
    const choose=async number=>{
      const card=page.locator(root+" article.ocard").filter({hasText:number});
      await click(card,key+"/card");
      await get(root+" .detail-head h2").filter({hasText:number}).waitFor();
    };
    const cancel=async action=>{
      await click('[data-'+(warehouse?"wh":"cour")+'-act="'+action+'"]',key+"/"+action);
      await click('.field-confirm[open] [value="cancel"]',"confirm/cancel");
      await get(".field-confirm").waitFor({state:"detached"});
      modals++;
    };
    const number=role.endsWith("2")?"1704":"1703";
    await choose(number);
    if(warehouse){
      await click(root+" details summary","warehouse/history");
      await get(root+" details[open]").waitFor();
      await cancel("shipped");
      await saveFile(root+' .field-wh-pdf [onclick*="false"]',"warehouse/pdf",/\.pdf$/i);
    }else{
      await dialog('[data-cour-act="transfer"]',"courier/transfer");
      await click(".field-load","courier/load");
      await get(".field-pdf").filter({hasText:number}).waitFor();
      await saveFile(".field-save","courier/pdf",/\.pdf$/i);
      if(role==="courier"){
        // The only fixture in transit is the first driver's УУЦБ-1701.
        await choose("1701");
        await dialog('[data-cour-act="partial"]',"courier/partial");
        await cancel("delivered");
        await cancel("failed");
      }
      await click(".field-map","courier/map");
      await get("#atCard button").waitFor();
      await click("#atBack","map/back");
      await get(root+".active").waitFor();
    }
    await page.setViewportSize({width:390,height:844});
    const back=root+" .field-back";
    if(await get(back).isVisible())await click(back,key+"/back");
    await choose(number);
    await get(back).waitFor();
    assert.ok(!await get(root+" .crm-left").isVisible(),"List visible behind detail");
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),"Mobile detail overflow");
    await click(back,key+"/back");
    await get(root+" .crm-left").waitFor();
    await page.setViewportSize({width:1360,height:840});
  }
  async function checkSection(key){
    await go(key);
    await click(key==="map"?"#atHelp":".co-help","guide/"+key);
    await get("#coGuide[open]").waitFor();
    assert.equal(await get("#coTitle").innerText(),await get("#pageTitle").innerText());
    assert.equal(await page.locator("#coGuide li").count(),3);
    const destinations=await page.locator("#coGuide [data-jump]").evaluateAll(els=>els.map(e=>e.dataset.jump));
    const menu=await page.locator("#sideNav [data-company]:not([aria-current])").evaluateAll(els=>els.map(e=>e.dataset.company));
    assert.deepEqual(destinations,menu);
    await click("#coGuide [data-dismiss]","guide/close");
    if(key!=="analytics"&&await get("#topPrimaryAct button").isVisible()){
      await dialog("#topPrimaryAct button","create/"+key,async()=>{
        if(role==="tel"&&key==="avito"){
          assert.deepEqual(await page.locator("#noChan option").allTextContents(),["Авито"]);
          assert.equal(await get("#noNcKind").inputValue(),"Розница");
          const qty="#noItemsWrap [data-f=qty]";
          assert.equal(await get(qty).inputValue(),"");
          await type("#noItemsWrap [data-f=sku]","QA");
          await type(qty,"2");
          await click(".field:has(#noItemsWrap) button.btn.text","order/add-line");
          assert.equal(await page.locator(qty).count(),2);
          assert.equal(await page.locator(qty).nth(1).inputValue(),"");
          await type("#noItemsWrap .item-row-edit:last-child [data-f=sku]","QA2");
          await click("#noSaveBtn","order/check-line");
          await get("#modal.show").waitFor();
          assert.match(await get("#toast").innerText(),/Позиция 2/);
          await click("#noItemsWrap .item-row-edit:last-child button","order/remove-line");
          assert.equal(await get(qty).inputValue(),"2");
          await select("#noMethod",1);
          assert.ok(await get("#noCour").isDisabled());
        }
        if(role==="director"&&key==="tasks"){
          assert.equal(await get("#ntOwner").inputValue(),"");
          await click("#ntSaveBtn","task/check-owner");
          assert.match(await get("#toast").innerText(),/ответственного/);
          await select("#ntOwner",1);
          await click(".co-assist summary","task/assignees");
          assert.equal(await page.locator(".co-assist input:disabled").count(),1);
        }
      });
    }
    const root="#pane-"+(key==="clients"?"deals":key);
    if(key==="map")return map();
    if(key==="reports")return reports();
    if(key==="tasks"){
      await search("#taskSearch","#pane-tasks .ocard");
      if(["director","sales","courier"].includes(role)){
        await switches("#pane-tasks .chip[aria-pressed]","task/filter");
        const list=page.locator("#pane-tasks .bar select");
        for(let i=0;i<await list.count();i++){
          if(await list.nth(i).locator("option").count()>1){
            await select(list.nth(i),1);
            await select(list.nth(i),0);
          }
        }
      }
      await click("#pane-tasks article.ocard","task/card");
      if(role==="director"){
        await dialog('#pane-tasks [onclick^="openEditTaskModal"]',"task/edit");
        await dialog('#pane-tasks [onclick^="openNewTaskModal"]',"task/subtask");
      }
    }
    if(key==="dispatch"&&role==="director")return dispatch();
    if(key==="analytics"&&role==="director")return analytics();
    if(key==="dash"){
      if(!['coordinator','office'].includes(role)&&await get('#pane-dash [onclick^="acceptHandoff"]').isVisible())fail("Accept exposed to wrong role");
      await switches("#pane-dash .coord-q","coordinator/queue");
    }
    if(key==="warehouse"||key==="courier")return fieldStaff(root,key);
    if(role!=="director")return;
    if(["ozon","avito","orders","dealers"].includes(key)){
      await search(root+" input[type=search]",root+" .ocard");
      await switches(root+' .chip[onclick^="state.orderPayFilter="]',key+"/payment");
      await switches(root+' .chip[aria-pressed]:not([onclick^="state.orderPayFilter="])',key+"/filter");
      await click(key==="avito"?page.locator(root+" .ocard").filter({hasText:"1703"}):root+" .ocard",key+"/card");
      if(key==="avito"){
        for(const name of ["openUploadPdfModal","openCreateWarehouseJobModal","openCreateShipmentModal","openPaymentModal","openEditShipmentModal"]){
          await dialog(root+' [onclick*="'+name+'"]',"order/"+name);
        }
      }
    }
    if(key==="assembly"){
      await search(root+" input[type=search]",root+" [data-job-order]");
      for(const field of ["stock","step"]){
        await select(root+" select[name="+field+"]",1);
        await select(root+" select[name="+field+"]",0);
      }
      await click("[data-job-order]","assembly/details");
      await click("#orderSheet.show .xbtn","drawer/close");
    }
    if(key==="moves"){
      await search("#moveSearch",root+" .ocard");
      await switches('#pane-moves [onclick*="moveFilter="]',"move/filter","aria-selected");
      await click(root+" article.ocard","move/card");
    }
    if(key==="clients"){
      await search("#dealSearch","#pane-deals .ocard");
      await switches('#pane-deals [onclick^="state.clientKindFilter"]',"client/filter");
      await click("#pane-deals article.ocard","client/card");
      await switches("#pane-deals .cl-tab","client/tab","aria-selected");
      for(const name of ["openEditClientModal","openNewDealModal","openNewOrderModal","openMergeModal"]){
        await dialog(root+' [onclick*="'+name+'"]',"client/"+name);
      }
      await click(`#pane-deals [onclick*="clientTab='contacts'"]`,"client/contacts");
      await dialog('#pane-deals [onclick^=openClientContactModal]',"client/contact");
    }
    if(key==="deals"){
      await search("#dealSearch","#pane-deals .ocard");
      await click("#pane-deals article.ocard","deal/card");
      await dialog('#pane-deals [onclick^=openEditDealModal]',"deal/edit");
      await click(`#pane-deals [onclick*="dealsMode='kanban'"]`,"deal/kanban");
      await dialog(".kanban [onclick^=openHandoffModal]","deal/handoff");
      await click(`#pane-deals [onclick*="dealsMode='list'"]`,"deal/list");
    }
    if(key==="staff")await dialog('#pane-staff [onclick^=openStaffModal]',"staff/edit");
  }
  try{
    await page.goto(origin+"?profile="+role);
    await page.waitForFunction(()=>state.live&&!state.loading&&document.querySelector("#sideNav [aria-current]"));
    assert.equal(await page.getAttribute("body","data-training"),"1");
    assert.equal(await page.evaluate(()=>sessionStorage.getItem("training-actor")),role);
    const tabs=await page.locator("#sideNav [data-company]").evaluateAll(els=>els.map(e=>e.dataset.company));
    const forbidden=role.startsWith("courier")||role.startsWith("warehouse")?["clients","deals","orders","reports"]:["yunus","tel"].includes(role)?["dealers"]:[];
    for(const key of forbidden)assert.ok(!tabs.includes(key),"wrong role "+key);
    try{await notificationPanel()}catch(e){fail(e.message.slice(0,200));await page.keyboard.press("Escape")}
    for(const key of tabs){
      try{await checkSection(key)}
      catch(e){
        fail(e.message.slice(0,250));
        await page.keyboard.press("Escape");
        if(await get("#atBack").isVisible())await click("#atBack","map/back");
      }
    }
    tab="phone";
    await page.setViewportSize({width:390,height:844});
    if(role==="tel"||role==="director"){
      for(const section of ["clients","deals","tasks"]){
        await click(".co-help","phone/guide");
        await click("#coGuide summary","phone/sections");
        await click('#coGuide [data-jump="'+section+'"]',"phone/"+section);
        await click(".pane.active .crm-left article.ocard","phone/open/"+section);
        await get(".pane.active .co-return").waitFor();
        assert.equal(await get(".pane.active .crm-left").isVisible(),false);
        await click(".pane.active .co-return","phone/back");
        await get(".pane.active .crm-left").waitFor();
      }
    }
    const groups=page.locator("#mobNav [data-section]");
    for(let i=0;i<await groups.count();i++){
      const group=groups.nth(i);
      await click(group,"phone/"+await group.getAttribute("data-section"));
      assert.equal(await group.getAttribute("aria-pressed"),"true");
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),"page overflow");
    }
    await dialog("#mobAccountBtn","phone/profiles");
    if(role==="director"){
      const theme=await page.getAttribute("html","data-theme");
      await click("#topThemeBtn","phone/theme");
      assert.notEqual(await page.getAttribute("html","data-theme"),theme);
      await click("#topThemeBtn","phone/theme");
      await click(".co-refresh","phone/refresh");
      await page.waitForFunction(()=>!state.loading&&!state.syncError);
    }
    console.log("Profile",role,"sections",tabs.length);
  }catch(e){fail(e.message.slice(0,240))}
  finally{await page.close()}
}
async function run(){
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try{
    const roles=["director","coordinator","office","operations","sales","sales2","tel","yunus","warehouse","warehouse2","courier","courier2","lyublino","yauza","tver"];
    async function worker(queue){while(queue.length)await runRole(browser,queue.shift())}
    await Promise.all([worker(roles),worker(roles),worker(roles)]);
    const clicks=[...counts.values()].reduce((a,b)=>a+b,0);
    console.log(JSON.stringify({sections,modals,clicks,uniqueActionKeys:counts.size,repeatedClicks:clicks-counts.size,fieldChanges:fields,failures:failures.length},null,2));
    assert.equal(failures.length,0);
  }finally{await browser.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1});
