// Driven by acceptance_012.py with an isolated server and one-time credentials.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const host = process.argv[2], pass = process.env.QA_PASS;
assert.match(host, /^http:\/\/127\.0\.0\.1:\d+$/);

async function cash(page, loseReply) {
  const submitted = [];
  const path = "**/api/cashbooks/yauza/entries";
  const handler = async route => {
    submitted.push(route.request().postDataJSON());
    const response = await route.fetch();
    assert.equal(response.status(),201);
    if (loseReply && submitted.length === 1) return route.abort();
    return route.fulfill({response});
  };
  await page.route(path, handler);
  if (!loseReply) await page.route("**/api/cashbooks",route => route.abort(),{times:1});
  await page.evaluate(()=>openCashEntryModal("yauza","sale",state.rawOrders[0].id));
  await page.fill("#ceSum",loseReply?"70":"50");
  assert.ok(await page.isChecked("#ceRecordPay"));
  await page.evaluate(()=>{ const b=document.querySelector("#ceSaveBtn");b.click();b.click(); });
  if (loseReply) {
    await page.waitForFunction(()=>document.querySelector("#ceSaveBtn")?.textContent.includes("повторить"));
    await page.click("#ceSaveBtn");
  }
  await page.waitForFunction(()=>!document.querySelector("#modal.show") && !_actionLocks.has("cash-save"));
  assert.equal(submitted.length,loseReply?2:1);
  if (loseReply) assert.deepEqual(submitted[0],submitted[1]);
  else assert.match(await page.evaluate(()=>state.syncError),/сохранена/);
  await page.unroute(path,handler);
}
async function directPayment(page) {
  await page.evaluate(()=>{
    state.syncError=null;
    openPaymentModal(state.rawOrders[0].id);
  });
  await page.route(/\/api\/orders\?/,route=>route.abort(),{times:1});
  await page.fill("#pmSum","33");
  await page.evaluate(()=>{const b=document.querySelector("#pmSaveBtn");b.click();b.click();});
  await page.waitForFunction(()=>!document.querySelector("#modal.show") && !_actionLocks.size);
  assert.match(await page.evaluate(()=>state.syncError),/сохранена/);
  await page.evaluate(()=>refreshOrdersAndPayments());
  assert.equal(await page.evaluate(()=>state.rawPayments.filter(p=>Number(p.amount)===33).length),1);
}

async function run(){
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    const page=await browser.newPage({serviceWorkers:"block"});
    page.setDefaultTimeout(10000);
    const errors=[];
    await page.route("**/*",route=>route.request().url().startsWith(host+"/") ? route.continue() : route.abort());
    page.on("pageerror",err=>errors.push(err.message));
    page.on("response",r=>{
      if(r.url().includes("/api/") && r.status()>=400) errors.push([new URL(r.url()).pathname,r.status()]);
    });
    await page.goto(host);
    let handoff, orderForCourier, assignment;
    for(const user of ["director","warehouse","sales","courier","operations","sales2","coordinator","warehouse2","courier2","cashier","new"]){
      await page.fill("#lgUser",user);
      await page.fill("#lgPass",pass);
      await page.click("#lgSubmitBtn");
      if(user==="new"){
        await page.waitForSelector("#pwChangeOverlay:not([hidden])");
        assert.ok(await page.evaluate(()=>!state.live && !state.rawOrders.length));
        await page.fill("#pwCur",pass);
        await page.fill("#pwNew",pass+"-new");
        await page.fill("#pwNew2",pass+"-new");
        await page.click("#pwSubmitBtn");
      }
      await page.waitForFunction(u=>state.live && state.me?.login===u && !state.loading,user);
      const result=await page.evaluate(()=>{
        const caps=getCaps();
        for(const tab of caps.tabs) switchTab(tab);
        return {jobs:state.rawJobs.length,ships:state.rawShipments.length,orders:state.rawOrders.length,
          docs:state.rawDocs.length,payments:state.rawPayments.length,clients:state.rawClients.map(c=>c.name),
          tabs:caps.tabs,books:Cashbook.branches.map(b=>b.code),error:state.syncError};
      });
      console.log(user, result.orders,result.jobs,result.ships,result.tabs.join(","),errors);
      assert.equal(result.error,null);
      if(["director","operations","coordinator"].includes(user)){
        assert.deepEqual([result.jobs,result.ships,result.orders,result.docs,result.payments],[252,252,252,252,user==="director"?252:253]);
        assert.equal(result.tabs.includes("staff"),user==="director");
      }
      if(user.startsWith("warehouse")||user.startsWith("courier")){
        assert.equal(result.orders+result.payments+result.clients.length,0);
        assert.equal(user.startsWith("warehouse")?result.jobs:result.ships,user.endsWith("2")?1:251);
      }
      if(user.startsWith("sales")||user==="cashier"){
        assert.deepEqual(result.clients,[user]);
        assert.equal(result.orders,user==="sales"?250:1);
        assert.equal(result.tabs.includes("staff"),false);
      }
      if(user==="sales"){
        assert.equal(await page.evaluate(async id=>{
          for(const status of ["accepted","working","review"]) await Api.patchTask(id,status);
          return (await Api.getTask(id)).state;
        },assignment),"review");
        handoff=await page.evaluate(async()=>{
          const deal=await Api.createDeal({client_id:state.rawClients[0].id});
          await Api.patchDeal(deal.id,{stage:"confirmed"});
          await Api.handoffDeal(deal.id,state.staff.find(s=>s.roles.includes("coordinator")).id);
          return deal.id;
        });
      }
      if(user==="coordinator"){
        await directPayment(page);
        assert.equal(await page.evaluate(async id=>{
          const pending=await Api.listHandoffs(true);
          if(!pending.some(h=>h.deal_id===id))return false;
          await Api.acceptDeal(id);
          return !(await Api.listHandoffs(true)).some(h=>h.deal_id===id);
        },handoff),true);
      }
      if(user==="warehouse"){
        orderForCourier=await page.evaluate(async()=>{
          const job=state.rawJobs.at(-1);
          for(const next of ["accepted","picking","packed","shipped"]){
            await AlmalyViews.transitionJob(job.id,next);
            if((await Api.getWarehouseJob(job.id)).state!==next)throw Error(next);
          }
          return job.order_id;
        });
      }
      if(user==="courier"){
        assert.equal(await page.evaluate(async orderId=>{
          const trip=state.rawShipments.find(t=>t.order_id===orderId);
          await AlmalyViews.departShipment(trip.id);
          if((await Api.getShipment(trip.id)).state!=="in_transit")return "depart failed";
          await AlmalyViews.submitReceiptFull(trip.id);
          return (await Api.getShipment(trip.id)).state;
        },orderForCourier),"delivered");
      }
      if(user==="operations"){
        assert.equal(await page.evaluate(async id=>(await Api.patchTask(id,"done")).state,assignment),"done");
        const ok=await page.evaluate(async()=>{
          const period={start:"2025-01-01",end:"2099-12-31"};
          for(const kind of ["managers","customers","funnel","refusals","inactive","orders","departments","employees","transfers","active_clients","order_statuses","warehouse_times"]){
            const data=await Api.getAnalyticsReport(kind,period);
            const {blob}=await Api.downloadAnalyticsCsv(kind,period);
            if(!Array.isArray(data)||!blob.size)return false;
          }
          return true;
        });
        assert.ok(ok);
      }
      if(user==="director"){
        assignment=await page.evaluate(async()=>{
          const task=await Api.createTask({title:"Проверить заказ",department:"Продажи",owner_id:state.rawClients.find(c=>c.name==="sales").manager_id});
          await Api.editTask(task.id,{priority:1,expected_result:"Ответ"});
          return task.id;
        });
        await page.evaluate(()=>Api.addComment("orders",state.rawOrders[0].id,"Проверить окно"));
        await page.waitForFunction(()=>!_orderDetailLoading.size);
        await page.evaluate(()=>loadOrderDetail(state.rawOrders[0].id,{force:true}));
        await page.waitForFunction(()=>state.orderHistoryCache[state.rawOrders[0].id]?.history.some(h=>h.comment==="Проверить окно"));
        await cash(page,false);
        await page.evaluate(()=>refreshOrdersAndPayments());
        assert.equal(await page.evaluate(()=>state.rawOrders.length),252);
      }
      if(user==="cashier"){
        assert.deepEqual(result.books,["yauza"]);
        await cash(page,true);
      }
      await page.evaluate(()=>doLogout());
      assert.ok(await page.evaluate(()=>!state.live&&!state.rawOrders.length&&!state.rawPayments.length&&!state.rawJobs.length&&!state.rawShipments.length));
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
