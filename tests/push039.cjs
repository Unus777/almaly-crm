/* Exercise the post-login prompt without enabling notifications or making API calls. */
const assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm');
const storage=new Map();
async function open(){
  let mounted,refresh;
  const body={classList:{contains:()=>false},dataset:{tab:'orders'},appendChild:n=>{mounted=n}};
  const document={body,readyState:'complete',visibilityState:'visible',addEventListener(){},
    getElementById:id=>({hidden:['loginOverlay','pwChangeOverlay'].includes(id)}),
    createElement:()=>({dataset:{},isConnected:true,setAttribute(){},remove(){mounted=null}})};
  const env={document,location:{pathname:'/'},getComputedStyle:()=>({display:'flex'}),
    navigator:{serviceWorker:{getRegistration:async()=>null}},Notification:{permission:'default'},PushManager:{},
    localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)},
    MutationObserver:class{observe(){}},addEventListener(){},setInterval(){},clearTimeout(){},
    setTimeout:fn=>{refresh=fn},AlmalyApi:{token:'fixture'},state:{me:{id:'local'}}};
  env.window=env;
  vm.runInNewContext(fs.readFileSync('unified/push-banner.js','utf8'),env);
  return async tab=>{body.dataset.tab=tab;env.AlmalyPushBanner.refresh();refresh();await new Promise(setImmediate);return mounted};
}
(async()=>{
  const visit=await open();
  assert.ok((await visit('orders'))?.innerHTML.includes('data-act="enable"'));
  assert.ok(await visit('orders'));
  assert.ok(!await visit('dispatch'));
  assert.ok(!await visit('orders'));
  assert.ok(!await (await open())('notes'));
  console.log('Notification opt-in shown once');
})();
