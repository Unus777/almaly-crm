/* Shared by the company shell and its dispatch frame. Presentation only. */
(() => {
  'use strict';
  const moscow = new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Moscow'});
  const validDay = day => /^\d{4}-\d\d-\d\d$/.test(day) && Number.isFinite(Date.parse(day)) &&
    new Date(day).toISOString().slice(0,10)===day;
  // A marketplace can supply the first day of a multi-day delivery window.
  // Never treat the creation date or an invalid date as a promised deadline.
  function late(day,slot,today=moscow.format(new Date())) {
    if(!validDay(day))return false;
    const dates=String(slot||'').match(/\d\d\.\d\d\.\d{4}|\d{4}-\d\d-\d\d/g)||[];
    if(dates.length>1){
      const last=dates.at(-1).split('.').reverse().join('-');
      if(validDay(last)&&last>day)day=last;
    }
    return day<today;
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
    const day=r.delivery&&!r.fbs&&r.channel!=='Заявки'?r.day:null;
    const fresh=trip?.stage==='assigned'||/^(новый|новая|новое|новый рейс|ожидает сборки|ожидает отгрузки|без курьера|без статуса|new|awaiting_)/i.test(label);
    return step(fresh?'new':'route',label,day,r.window);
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
  globalThis.orderCue = {feed,order,step,validDay,late};
})();
