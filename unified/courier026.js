// The existing order card and map share the same board key.
(() => {
  const stages = {assigned:'Новый рейс',accepted:'Принят',agreed:'Согласован',departed:'В пути',arrived:'На месте',delivered:'Доставлен'};
  const stepLabels = {accept:'Принять',agree:'Согласовал',depart:'Выехал',arrive:'На месте',deliver:'Вручён'};
  const names = {accept:'Принять рейс',agree:'Согласовал с клиентом',depart:'Выехал',arrive:'Я на месте',deliver:'Подтвердить вручение',
    note:'Заметка',transfer:'Запросить передачу',decline:'Оставить курьеру'};
  const el=(tag,text,cls='')=>{
    const node=document.createElement(tag);
    node.className=cls;
    node.textContent=text;
    return node;
  };
  window.stage026 = c => c?.transfer ? 'Запрошена передача' : stages[c?.stage];
  const myRoutes=()=>['courier','courier2'].includes(state.me?.board?.profile);
  async function reload(key,epoch,box){
    const board=await Api.req('GET','/api/company/board');
    if(epoch!==Api.getSessionEpoch()||!state.live)return;
    const reopen=!box || (box.isConnected && box.closest('#modal.show'));
    state.me.board=board;
    if(!box && myRoutes()) window.companyNavigate('routes');
    else renderAll();
    if(!reopen)return;
    if(board.rows.some(r=>r.id===key&&(!myRoutes()||!r.pool||r.pool.scope==='mine'))) window.openFeedOrder020(key);
    else { if(box)closeModal();showToast('Рейс больше не назначен или недоступен'); }
  }

  window.courier026=(card,r)=>{
    const c=r.courier026, mine=myRoutes();
    if(mine&&r.pool&&r.pool.scope!=='mine')return;
    if(!c && !mine && !r.warehouseState)return;
    const tools=card.querySelector('.s20-actions');
    const box=el('section','','c26');
    box.dataset.orderId=r.id;
    const epoch=Api.getSessionEpoch();
    card.querySelector('.s20-note').after(box);
    if(mine){
      const phone=String(r.phone||'').replace(/\D/g,'');
      if(/^\d{10,15}$/.test(phone)){
        const link=el('a','Позвонить','btn');
        link.href='tel:+'+(phone.length===10?'7'+phone:phone.replace(/^8(?=\d{10}$)/,'7'));
        tools.prepend(link);
      }
      const address=el('strong',r.address||'Уточните адрес у менеджера');
      box.append(address);
      if(r.day||r.window)box.append(el('div',[r.day?.split('-').reverse().join('.'),r.window].filter(Boolean).join(' · ')));
      if(r.trip024?.cash && Number(r.trip024.cash)>0 && !r.trip024.cashDone)
        box.append(el('b','Получить наличными · '+Number(r.trip024.cash).toLocaleString('ru-RU')+' ₽'));
      box.append(tools);
      tools.querySelector('[data-pdf]')?.classList.remove('pri');
    }
    const whLabels = {
      new:'Склад · ожидает сборки',
      accepted:'Склад · принят в сборку',
      picking:'Склад · собирается',
      packed:'Склад · собран, можно забирать',
      shipped:'Склад · отгружен',
      issue:'Склад · проблема со сборкой',
      cancelled:'Склад · заказ отменён',
      returned:'Склад · оформлен возврат'
    };
    const whState = r.warehouseState || c?.warehouseState;
    if(!c){
      if(whState && whLabels[whState]) box.append(el('div',whLabels[whState],'c26-note'));
      if(r.active)box.append(el('p','Этапы недоступны. Уточните назначение у менеджера.'));
      return;
    }
    const progress=el('div','','c26-progress');
    progress.setAttribute('aria-hidden','true');
    const steps=Object.keys(stages);
    steps.forEach((s,i)=>progress.append(el('i','',i<=steps.indexOf(c.stage)?'past':'')));
    box.append(el('b','В CRM · '+stages[c.stage]),progress);
    if(whState && whLabels[whState]) box.append(el('div',whLabels[whState],'c26-note'));
    if(c.note)box.append(el('div',c.note,'c26-note'));
    if(c.transfer)box.append(el('div','Запрос на передачу · '+c.transfer),el('p',mine?'До решения менеджера рейс остаётся за вами.':'Для передачи назначьте другого курьера в этой карточке.'));
    if(c.hint)box.append(el('p',c.hint));
    if(c.stage==='delivered'){
      box.append(el('p','Доставлен'+(c.deliveredAt?' · '+c.deliveredAt:'')+'. Заказ перенесён в «Архив».'));
    }
    mountActions(box,r,mine,epoch,false);
  };
  window.courierPrimary026=(box,r)=>{
    if(!myRoutes()||!CourierShift.mine(r)||!r.courier026?.actions?.some(a=>['accept','agree','depart','arrive','deliver'].includes(a)&&
      (a!=='depart'||CourierShift.canDepart(r))))return;
    if(location.pathname==='/cabinet')return;
    mountActions(box,r,true,Api.getSessionEpoch(),true);
  };
  function mountActions(box,r,mine,epoch,quick){
    const c=r.courier026;
    const controls=el('div','','c26-controls');
    const feedback=el('p','');
    feedback.setAttribute('role','status');
    box.append(controls,feedback);
    let busy=false;
    const button=(label,fn,primary=false)=>{
      const btn=el('button',label,'btn'+(primary?' pri':''));
      btn.type='button';btn.onclick=fn;
      return btn;
    };
    async function send(command){
      if(busy||epoch!==Api.getSessionEpoch())return;
      busy=true;
      controls.querySelectorAll('button,textarea').forEach(n=>n.disabled=true);
      feedback.textContent='Сохраняем…';
      try {
        await Api.req('POST','/api/company/courier/'+encodeURIComponent(r.id),command);
        if(command.action==='deliver'){
          const board=await Api.req('GET','/api/company/board');
          if(epoch!==Api.getSessionEpoch()||!state.live)return;
          state.me.board=board;
          if(box.closest('#modal.show'))closeModal();
          renderAll();
          showToast('Доставлено ✓ Заказ перенесён в «Архив»');
          return;
        }
        await reload(r.id,epoch,box);
      } catch(err){
        if(!box.isConnected||epoch!==Api.getSessionEpoch())return;
        busy=false;
        const conflict=[403,404,409,422].includes(err.status);
        feedback.textContent=conflict?'Данные изменились. Обновите рейс.':'Нет подтверждения. Сверьте рейс или повторите тот же запрос.';
        controls.replaceChildren(button('Обновить',()=>reload(r.id,epoch,box).catch(()=>feedback.textContent='Проверьте соединение')));
        if(!conflict)controls.append(button('Проверить повторно',()=>send(command)));
      }
    }
    function choose(action){
      const cmd={action,request_id:Api.uuid(),revision:c.revision};
      // The named final step on the stop card is itself the courier's confirmation.
      if(quick&&action==='deliver')return send({...cmd,confirmed:true});
      if(!['note','transfer','deliver','decline'].includes(action))return send(cmd);
      controls.replaceChildren();
      const edit=action==='note'||action==='transfer';
      let field;
      if(edit){
        field=el('textarea','');
        field.maxLength=400;field.rows=2;
        field.placeholder=action==='note'?'Заметка для менеджера':'Причина передачи';
        field.setAttribute('aria-label',field.placeholder);
        if(action==='note')field.value=c.note||'';
        controls.append(field);
        field.focus();
      }else{
        feedback.textContent=action==='deliver'?'Получатель забрал заказ? Статус на площадке не изменится.':'Отклонить передачу и оставить прежнего курьера?';
      }
      const save=button(edit?'Отправить':action==='deliver'?'Да, заказ вручён':'Да, оставить',()=>{
        if(field){
          cmd.text=field.value.trim();
          if(!cmd.text){feedback.textContent='Введите текст';field.focus();return;}
        }
        if(action==='deliver')cmd.confirmed=true;
        send(cmd);
      },true);
      save.dataset.save26='';
      controls.append(save,button('Отмена',draw));
    }
    function draw(){
      controls.replaceChildren();feedback.textContent='';
      for(const action of c.actions){
        // The API may also allow an early delivery in details. Never make it the primary step.
        if(quick && action==='deliver' && c.stage!=='arrived')continue;
        if(mine&&action==='depart'&&!CourierShift.canDepart(r))continue;
        if(!Object.hasOwn(names,action)||quick&&['note','transfer','decline'].includes(action))continue;
        const btn=button(quick?stepLabels[action]:names[action],()=>choose(action),!['note','transfer','decline'].includes(action));
        if(action==='deliver')btn.classList.add('cs-deliver-btn');
        if(quick){
          btn.dataset.csAction=action;
          btn.setAttribute('aria-label',names[action]);
          controls.append(btn);
          break;
        }
        btn.dataset.c26=action;
        controls.append(btn);
      }
    }
    draw();
  }

  const notices=window.AlmalyNotifications;
  if(notices){
    const original=notices.navigateToNotice.bind(notices);
    notices.navigateToNotice=async notice=>{
      if(!notice?.kind?.startsWith('courier.'))return original(notice);
      const key=String(notice.entity_id||'').replaceAll('-','');
      if(!state.live||!/^[a-f0-9]{32}$/.test(key))return;
      try{await reload(key,Api.getSessionEpoch());}catch{showToast('Не удалось открыть рейс. Проверьте соединение.');}
    };
  }
})();
