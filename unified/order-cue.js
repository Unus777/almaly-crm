/* Shared by the company shell and its dispatch frame. Presentation only. */
(() => {
  'use strict';
  const moscow = new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Moscow'});
  const validDay = day => /^\d{4}-\d\d-\d\d$/.test(day) && Number.isFinite(Date.parse(day)) &&
    new Date(day).toISOString().slice(0,10)===day;
  // A marketplace can supply the first day of a multi-day delivery window.
  // Never treat the creation date or an invalid date as a promised deadline.
  function bucket(day,slot,today=moscow.format(new Date())) {
    const dates=(String(slot||'').match(/\d\d\.\d\d\.\d{4}|\d{4}-\d\d-\d\d/g)||[])
      .map(value=>value.split('.').reverse().join('-')).filter(validDay);
    const start=validDay(day)?day:dates[0];
    if(!start)return 'none';
    const end=start===dates[0]&&dates.at(-1)>start?dates.at(-1):start;
    return end<today?'overdue':start>today?'other':'today';
  }
  const late=(day,slot,today)=>bucket(day,slot,today)==='overdue';
  function shortWindow(value){
    const parts=String(value||'').trim().match(/^(\d\d\.\d\d)\.(\d{4})(?:,?\s+(\d\d:\d\d))?\s*[-–—]\s*(\d\d\.\d\d)\.(\d{4})(?:,?\s+(\d\d:\d\d))?$/);
    if(!parts)return value;
    const [,from,y1,t1,to,y2,t2]=parts;
    const timed=t1&&t2&&!(t1==='00:00'&&t2==='23:59');
    if(y1!==y2)return from+'.'+y1.slice(2)+'–'+to+'.'+y2.slice(2);
    if(from===to)return timed?from+' · '+t1+'–'+t2:from;
    if(timed)return from+' '+t1+'–'+to+' '+t2;
    return (from.slice(3)===to.slice(3)?from.slice(0,2):from)+'–'+to;
  }
  const cue = (tone,label) => ({tone,label});
  const problem = label => cue('problem',label);
  const completed = label => cue('done',label);
  const neutral = label => cue('quiet',label);
  function step(state,label,day,slot) {
    if(state==='cancelled'||state==='closed')return neutral(label);
    if(state==='delivered'||state==='shipped')return completed(label);
    if(['issue','failed','partial','transfer'].includes(state))return problem(label);
    if(late(day,slot))return problem('Просрочен · '+label);
    if(['new','unassigned'].includes(state))return cue('new',label);
    return cue('route',label);
  }
  function feed(r,label) {
    const trip = r.courier026;
    if(r.different)return problem(label);
    if(trip?.stage==='delivered')return completed('Вручён в CRM');
    if(r.early)return problem('Нужно вручить');
    if(/^(отмен[её]н|cancel(?:led)?|возвращён|частичный возврат|returned|partially_returned)$/i.test(label))return neutral(label);
    if(/^(доставлен|вруч[её]н|заверш[её]н|delivered|done)$/i.test(label))return completed(label);
    if(r.active===false)return neutral(label);
    if(r.invoiceReview)return problem('Проверить накладную');
    if(trip?.transfer)return problem('Запрошена передача');
    if(/спор|отказ|не доставлен|проблем|ошибк|arbitration|failed/i.test(label))return problem(label);
    const delivery=r.delivery&&!r.fbs&&r.channel!=='Заявки';
    const fresh=trip?.stage==='assigned'||/^(новый|новая|новое|новый рейс|ожидает сборки|ожидает отгрузки|без курьера|без статуса|new|awaiting_)/i.test(label);
    return step(fresh?'new':'route',label,delivery?r.day:null,delivery?r.window:null);
  }

  // The first shipment in a split order may already be finished.
  function order(o) {
    if(o.state==='cancelled')return neutral('Отменён');
    if(o.state==='closed')return completed('Завершён');
    const jobs=o.picks||[], runs=o.shipments||[];
    if(jobs.some(j=>j.state==='issue'))return problem('Проблема на складе');
    if(runs.some(r=>r.pendingTransfer))return problem('Запрос передачи');
    const openJobs=jobs.filter(j=>j.state!=='shipped');
    const active=runs.filter(r=>!['cancelled','delivered'].includes(r.state));
    const failed=active.find(r=>['failed','partial'].includes(r.state));
    if(failed)return problem(failed.state==='failed'?'Не доставлен':'Частично вручён');
    if(openJobs.some(j=>late(j.shipOn)))return problem('Просрочена сборка');
    const run=active.find(r=>late(r.scheduled_on,r.delivery_window))||active[0];
    if(run){
      const label=globalThis.AlmalyViews?.SHIP_STATES?.[run.state]?.label ||
        (run.state==='in_transit'?'В пути':o.stageLabel);
      return step(run.state,label,run.scheduled_on,run.delivery_window);
    }
    if(openJobs.length){
      const job=openJobs[0];
      return step(job.state,globalThis.AlmalyViews?.WH_STATES?.[job.state]?.label||o.stageLabel,job.shipOn);
    }
    if(runs.some(r=>r.state==='delivered'))return completed('Вручён');
    if(runs.length)return neutral('Рейс отменён');
    if(jobs.length)return completed('Отгружено');
    return step(o.stageLabel==='Новый'?'new':'route',o.stageLabel||'Новый',o.scheduledOn);
  }
  // The format under the photo is also a fallback if a cached image goes missing.
  globalThis.document?.addEventListener('error',event=>{
    if(event.target.matches?.('.oc-sample > img.oc-swatch'))event.target.remove();
  },true);
  globalThis.orderCue = {feed,order,step,validDay,late,bucket,shortWindow};
})();
