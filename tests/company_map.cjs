// Input and rendering regression checks. Must use the isolated company training server.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const host=process.argv[2]||'http://127.0.0.1:8801/';
assert.match(host,/^http:\/\/127\.0\.0\.1:\d+\/$/);
(async()=>{
  const b=await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  const p=await b.newPage({viewport:{width:1370,height:840},hasTouch:true});
  p.setDefaultTimeout(5000);
  const errors=[];
  p.on('pageerror',err=>errors.push(err.message));
  p.on('response',r=>{if(r.status()>=400)errors.push(r.status())});
  await p.route('**/*',r=>{
    const req=r.request();
    if(req.url().startsWith(host)&&(req.method()==='GET'||req.url().includes('training/enter/')||req.url().includes('auth/logout')))return r.continue();
    errors.push('Unexpected request');return r.abort();
  });
  const point=()=>p.locator('[data-pin]').first().evaluate(el=>{
    const r=el.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];
  });
  const near=([x,y],[a,b],t=.3)=>assert.ok(Math.hypot(x-a,y-b)<t,`Expected ${a}, ${b}, got ${x}, ${y}`);
  const afterFrame=()=>p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))));
  const wheel=async(dx,dy,ctrl=false,n=1,mode=0)=>{
    await p.evaluate(([dx,dy,ctrl,n,mode])=>{
      for(let i=0;i<n;i++)if(document.querySelector('.gmap').dispatchEvent(new WheelEvent('wheel',{
        clientX:640,clientY:360,deltaX:dx,deltaY:dy,ctrlKey:ctrl,deltaMode:mode,bubbles:true,cancelable:true
      })))throw Error('wheel leaked to page');
    },[dx,dy,ctrl,n,mode]);
    await afterFrame();
  };
  const zoomed=([x,y],k)=>[640+(x-640)*k,360+(y-360)*k];
  try{
    await p.addInitScript(()=>{
      window.paints=0;
      const fill=CanvasRenderingContext2D.prototype.fillRect;
      CanvasRenderingContext2D.prototype.fillRect=function(...args){
        if(this.canvas.classList.contains('gstatic'))window.paints++;
        return fill.apply(this,args);
      };
    });
    await p.goto(host+'?profile=director');
    await p.waitForFunction(()=>state.live&&!state.loading&&document.body.dataset.training==='1');
    const board=p.frameLocator('#pane-dispatch iframe');
    await board.locator('#find').fill('1703');
    await board.locator('#dispatchMap').click();
    await p.waitForSelector('[data-pin]');
    assert.equal(await p.locator('[data-pin]').count(),1);
    const origin=await point();
    await p.mouse.move(640,360);
    await p.mouse.wheel(27,18);
    await p.waitForTimeout(100);
    near(await point(),[origin[0]-27,origin[1]-18]);
    await wheel(-.75,-.5,false,36);
    near(await point(),origin);
    assert.equal(await p.evaluate(()=>window.paints),1,'streets redrawn during short pan');
    await wheel(0,-2,true,10);
    near(await point(),zoomed(origin,2**.28));
    await wheel(0,2,true,10);near(await point(),origin);
    await p.evaluate(()=>{
      for(const [type,scale] of [['gesturestart',1],['gesturechange',1.25],['gestureend',1.25]]){
        const e=new Event(type,{cancelable:true});
        Object.assign(e,{scale,clientX:640,clientY:360});
        document.querySelector('.gmap').dispatchEvent(e);
      }
    });
    await afterFrame();near(await point(),zoomed(origin,1.25));
    await p.click('#atFit');await p.waitForTimeout(340);near(await point(),origin);
    await wheel(0,-3,false,1,1);
    await p.waitForTimeout(235);near(await point(),zoomed(origin,2**.36));
    await p.click('#atPlus');await wheel(9,3);
    const interrupted=await point();await p.waitForTimeout(300);near(await point(),interrupted);
    await p.click('[data-pin]');await p.waitForSelector('#atCard:not([hidden])');
    await p.waitForTimeout(320);near(await point(),interrupted);
    await p.click('#atCard .at-close');assert.equal(await p.locator('.zpin.focused').count(),0);
    await p.emulateMedia({reducedMotion:'reduce'});
    await p.click('#atFit');await afterFrame();near(await point(),origin);
    const cdp=await p.context().newCDPSession(p);
    for(const [type,pts] of [['touchStart',[590,690]],['touchMove',[565,715]],['touchEnd',[]]]){
      await cdp.send('Input.dispatchTouchEvent',{type,touchPoints:pts.map((x,id)=>({x,y:360,id}))});
    }
    await afterFrame();near(await point(),zoomed(origin,1.5),2);
    console.log('Mouse, 36 fractional deltas, anchored pinch, Safari gesture events, touch, interruption and reduced motion OK');
    await p.click('#atReset');await afterFrame();
    assert.ok(await p.locator('[data-pin]').count()>=14);
    await p.setViewportSize({width:390,height:844});await afterFrame();
    assert.equal(await p.getAttribute('#atToggle','aria-expanded'),'false');
    const centers=()=>p.locator('[data-pin]').evaluateAll(nodes=>nodes.map(el=>{
      const r=el.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];
    }));
    const pins=await centers();
    assert.ok(await p.evaluate(()=>[...document.querySelectorAll('[data-pin]')].every(el=>{
      const r=el.getBoundingClientRect();
      return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===el;
    })),'At least one stop is covered by the dock, a filter, or another stop');
    await wheel(17.25,8.5);
    (await centers()).forEach((pos,i)=>near(pos,[pins[i][0]-17.25,pins[i][1]-8.5]));
    await p.click('#atHelp');await p.waitForSelector('#coGuide[open]');
    await p.keyboard.press('Escape');
    await p.click('#atBack');assert.equal(await board.locator('#find').inputValue(),'1703');
    await p.goto(host+'?profile=courier#map');await p.waitForSelector('[data-pin]');
    await p.click('#atToggle');await p.click('[data-focus]');await p.click('#atCard button');
    await p.waitForSelector('#pane-courier.active');
    assert.deepEqual(errors,[]);
    console.log('Filtered delivery → map → delivery, responsive controls and courier return OK');
  }finally{await b.close()}
})();
