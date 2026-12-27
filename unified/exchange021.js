/* One explicit command at a time. Never use displayed order numbers as API keys. */
(() => {
  'use strict';
  const labels = {
    dispatch:'Создать рейс с PDF',auto:'Авто по маршруту',unassign:'Снять курьера',
    reschedule:'Перенести дату',tariff:'Изменить ставку',cancel:'Запросить отмену',
    take:'В работу', ship:'Отметить отгруженной', draft:'Создать в доставке',
    assign:'Назначить / сменить курьера', packing:'Прикрепить PDF'
  };
  const stages = {
    queued:'В очереди', sending:'Отправляем', verifying:'Сверяем с источником',
    confirmed:'Подтверждено', conflict:'Данные изменились', review:'Нужна проверка',
    rejected:'Отклонено'
  };
  const pending = new Set(['queued','sending','verifying']);
  const delays = [3000,5000,8000,13000,21000,30000,30000,30000];
  const fields = [
    ['cb','Накладная','ЦБ-1234 или УУЦБ-1234'],
    ['packs','Всего упаковок','12 уп'],
    ['address','Адрес доставки','Улица, дом, город'],
    ['phone','Телефон получателя','+7…','tel'],
    ['day','Дата, если известна','','date']
  ];
  const draftNote = 'Новый рейс DL создаётся один раз, без курьера. Для назначения нужна накладная PDF. Отметка об оплате не изменится.';
  const records = new Map();

  function element(tag, text, css) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (css) node.className = css;
    return node;
  }
  function button(text, fn, primary=false) {
    const node = element('button', text, primary ? 'btn pri sm' : 'btn sm');
    node.type = 'button';
    node.onclick = fn;
    return node;
  }
  function description(last) {
    return [stages[last.state] || 'Статус уточняется', labels[last.action],
      last.posting, last.detail].filter(Boolean).join(' · ');
  }
  const maxPdf = 8*1024*1024;
  const kg = n => Number(n).toLocaleString('ru-RU',{maximumFractionDigits:3})+' кг';
  const units = (row,count) => [+count && count+' уп.', +row.pallets && row.pallets+' палл.',
    +row.pieces && row.pieces+' шт.', +row.kg && kg(row.kg)].filter(Boolean);
  const summary = p => [p.cb,...units(p,p.count)].join(' · ');
  const pdfError = status => ({
    401:'Войдите снова.',403:'Нет доступа к накладной.',413:'Выберите PDF размером до 8 МБ.',
    415:'Нужен файл PDF.',422:'Не удалось разобрать накладную полностью. Выберите другой PDF.',
    503:'Проверка накладных временно недоступна.'
  })[status] || 'Не удалось проверить накладную. Выберите файл ещё раз.';
  async function pdfPost(path,file,command,controller=new AbortController()) {
    if (!Api.token) throw {status:401};
    if (file.size>maxPdf) throw {status:413};
    if (!file.size || (file.type && file.type!=='application/pdf')) throw {status:415};
    const headers={'Authorization':'Bearer '+Api.token,'Content-Type':'application/pdf'};
    if (command) headers['X-CRM-Command']=encodeURIComponent(JSON.stringify(command));
    const timer=setTimeout(()=>controller.abort(),45000);
    try {
      const response=await fetch(path,{method:'POST',headers,body:file,mode:'same-origin',
        credentials:'same-origin',cache:'no-store',redirect:'error',signal:controller.signal});
      if (!response.ok) {
        const error={status:response.status};
        if (error.status===422 && !command) {
          const x=await response.json().catch(()=>null);
          if (x?.detail==='packing_incomplete' && /^(?:УУ)?ЦБ-\d+$/.test(x.cb)) error.cb=x.cb;
        }
        throw error;
      }
      return await response.json();
    } finally {clearTimeout(timer)}
  }
  function complete(p) {
    if (!/^(?:УУ)?ЦБ-\d+$/.test(p?.cb) || typeof p.packs!=='string' || !p.packs.trim() ||
        !/^[a-f0-9]{64}$/.test(p.sha256) || !Array.isArray(p.items) || !p.items.length ||
        !Number.isFinite(+p.kg) || +p.kg<=0 || p.count==null) return false;
    const quantities=(row,count)=>[+count,Number(row.pallets??0),Number(row.pieces??0)];
    const total=quantities(p,p.count);
    if (!total.some(n=>n>0)) return false;
    let weight=0;
    const sums=[0,0,0];
    for (const i of p.items) {
      if (!i || typeof i.name!=='string' || !i.name.trim() || i.packs==null || i.kg==null ||
          !Number.isFinite(+i.kg) || +i.kg<0) return false;
      const amounts=quantities(i,i.packs);
      if (amounts.some(n=>!Number.isSafeInteger(n)||n<0) ||
          ((!amounts.some(Boolean) || !+i.kg) && i.extra!==true)) return false;
      amounts.forEach((n,j)=>sums[j]+=n);
      weight+=Number(i.kg);
    }
    // Same 5 g rounding allowance as the 1C parser, plus floating-point noise.
    return sums.every((n,j)=>n===total[j]) && Math.abs(+p.kg-weight)<=0.0050001;
  }
  function showPacking(preview,p) {
    preview.replaceChildren(element('strong',summary(p)));
    const list=element('ul');
    for (const i of p.items) {
      const row=element('li');
      const facts=units(i,i.packs);
      if (i.extra) facts.push('Сверьте с PDF');
      row.append(element('span',i.name),element('b',facts.join(' · '),i.extra?'warn':''));
      list.append(row);
    }
    preview.append(list);
  }

  // Only the latest selection in the current card may fill or enable the form.
  function inspectOnChange(input,preview,active,update) {
    let controller, checked;
    input.onchange=async()=>{
      controller?.abort();
      const request=controller=new AbortController();
      const file=input.files[0];
      checked=null;
      preview.replaceChildren();
      if (!active()) return;
      update(file,null);
      if (!file) return;
      const current=()=>active() && input.isConnected && request===controller && input.files[0]===file;
      preview.textContent='Проверяем накладную…';
      try {
        const info=await pdfPost('/api/company/packing/inspect',file,null,request);
        if (!current()) return;
        if (!complete(info)) throw {status:422};
        checked={file,info};
        showPacking(preview,info);
        update(file,info);
      } catch(e) {
        if (!current()) return;
        preview.replaceChildren(element('p',pdfError(e.status),'warn'));
        update(file,null,e);
      }
    };
    return ()=>checked && checked.file===input.files[0] ? checked : null;
  }

  // The internal order keeps its own versioned document flow and manual entry.
  const uploadModal=openUploadPdfModal;
  openUploadPdfModal=orderId=>{
    uploadModal(orderId);
    if (!state.live || state.me?.board?.exchangeEnabled !== true) return;
    const epoch=Api.getSessionEpoch();
    const byId=id=>document.getElementById(id);
    const input=byId('pdfFile'), save=byId('pdfSaveBtn');
    const fields=[byId('pdfNum'),byId('pdfPacks'),byId('pdfWeight')];
    const active=()=>state.live && epoch===Api.getSessionEpoch() && input.isConnected && input.closest('#modal.show');
    const preview=element('div',null,'x22-preview');
    preview.setAttribute('aria-live','polite');
    input.closest('.f2').after(preview);
    fields[2].step='any';
    const manual=fields.map(field=>field.value);
    let auto=false, saving=false, manualFile=null;
    fields.forEach((field,i)=>field.oninput=()=>{if(!auto)manual[i]=field.value});
    const selection=inspectOnChange(input,preview,active,(file,info,error)=>{
      manualFile=null;
      save.disabled=true;
      if (auto) fields.forEach((field,i)=>field.value=manual[i]);
      auto=Boolean(info);
      if (info) {
        [fields[0].value,fields[1].value,fields[2].value]=[info.cb,info.packs,info.kg];
        save.disabled=false;
      } else if (error && ![401,413,415].includes(error.status)) {
        if (error.cb) preview.append(element('p','Распознан номер '+error.cb+'. Сверьте его с документом.'));
        preview.append(button('Ввести данные вручную',()=>{
          if (!active() || input.files[0]!==file) return;
          manualFile=file;
          if (error.cb) fields[0].value=error.cb;
          save.disabled=false;
          preview.textContent='Сверьте номер, упаковки и вес с PDF. Файл сохранится только в заказе CRM.';
          fields[0].focus();
        }));
      }
    });
    save.disabled=true;
    save.onclick=async()=>{
      const file=input.files[0];
      if (!active() || saving || !file || save.disabled || (!selection() && manualFile!==file)) return;
      if (!confirm(['Сохранить накладную в заказе CRM?',file.name,fields[0].value,
          fields[1].value,fields[2].value && kg(fields[2].value)].filter(Boolean).join('\n')) || !active()) return;
      saving=true;
      input.disabled=save.disabled=true;
      try {await submitUploadPdf(orderId)}
      finally {saving=false;if(active())input.disabled=save.disabled=false}
    };
  };
  const assignedWarning = driver => driver && driver!=='Не назначен' ?
    'Назначенный курьер '+driver+' увидит этот PDF.' : '';
  function question(action, name, extra, courier, pdf, driver) {
    if(action==='dispatch')return ['Создать один рейс '+name+' в действующей доставке?',summary(pdf.info),courier,extra.day,
      'Ставка '+extra.delivery_rub+' ₽ · подъём '+extra.lift_rub+' ₽',
      'Курьер увидит заказ сразу. Файл загружается вторым шагом.'].join('\n');
    if(action==='auto')return 'Вернуть '+name+' в автоназначение? Доставка снимет ручную фиксацию и выберет курьера по маршруту и загрузке.';
    if(action==='unassign')return 'Снять курьера с рейса '+name+'? Доставка уведомит его о снятии. Рейс сохранится.';
    if(action==='cancel')return 'Запросить отмену '+name+'? До подтверждения в старой Доставке рейс остаётся активным. Статус на площадке не меняется.';
    if(action==='reschedule'||action==='tariff'){
      const change=action==='tariff'?'Ставка '+extra.delivery_rub+' ₽ · подъём '+extra.lift_rub+' ₽':'Новая дата '+extra.day;
      return [name,change,driver&&driver!=='Не назначен'?'Доставка закрепит курьера вручную. Сообщите ему об изменении.':'Рейс останется без курьера.','Подтвердить изменение?'].join('\n');
    }
    if (action === 'take') return 'Взять заявку '+name+' в работу на портале?';
    if (action === 'ship') return 'Отметить заявку '+name+' отгруженной на портале?';
    if (action === 'assign') return 'Назначить курьера «'+courier+'» на рейс '+name+' в действующей «Доставке»?';
    if (action==='packing') return ['Прикрепить PDF к рейсу '+name+'?',summary(pdf.info),
      assignedWarning(driver),'Отметка об оплате не изменится.'].filter(Boolean).join('\n');
    return [pdf?'Создать новый рейс DL с PDF без курьера?':'Создать новый рейс DL без курьера?',name,
      pdf?summary(pdf.info):extra.cb+' · '+extra.packs,
      extra.address,extra.phone,extra.day?.split('-').reverse().join('.'),
      'Повторное создание исключено. Отметка об оплате не изменится.'].filter(Boolean).join('\n');
  }

  // Keep edits only in this tab, across redraws of the same CRM shipment.
  window.clearExchange021 = () => {
    records.clear();
    document.querySelectorAll('.x21').forEach(node=>{clearTimeout(node.timer);node.remove()});
  };
  window.mountExchange021 = (host, key, name, portal=false) => {
    if (!key || !state.live || state.me?.board?.exchangeEnabled!==true || host.querySelector('.x21')) return;
    const epoch = Api.getSessionEpoch();
    const path = '/api/company/exchange/'+encodeURIComponent(key);
    const dealer=portal || host.dataset.shipmentId || state.me.board.rows?.some(r=>r.id===key && r.channel==='Дилеры');
    const afterSync='PDF появится в CRM после синхронизации.'+(dealer?' Курьера можно назначить в «Дилерах».':'');
    let record = records.get(key);
    if (!record || record.epoch !== epoch) {
      record = {epoch, edits:{}, attempt:0};
      records.set(key,record);
    }
    const panel = element('section',null,'x21');
    panel.hidden = true;
    panel.dataset.key = key;
    host.append(panel);
    const active = () => state.live && state.me?.board?.exchangeEnabled===true && epoch === Api.getSessionEpoch() && panel.isConnected &&
      panel.closest('#modal.show, #orderSheet.show, #pane-orders.active');
    let reads = 0, busy = false;
    const refresh = () => {reads = 0; read()};
    panel.addEventListener('exchange-refresh',refresh);
    function header() {
      const row = element('div',null,'x21-head');
      row.append(element('strong',portal?'Портал и доставка':'Рабочая доставка'),button('Обновить',refresh));
      panel.replaceChildren(row);
      panel.hidden = false;
    }
    function notice(text, tone='') {
      const p = element('p',text,'x21-note '+tone);
      p.setAttribute('role','status');
      panel.append(p);
    }
    function error(e, posting, pdf=false) {
      if ([401,403,404].includes(e.status)) {
        panel.remove();
        if (e.status===401) openLoginScreen('Войдите снова');
        return;
      }
      header();
      const message = {
        409:pdf?'Обновите данные. Сверьте номер накладной, файл и рейс. Возможно, накладная уже привязана.':
          'Заказ или предыдущая операция изменились. Обновите данные и сверьте их перед отправкой.',
        413:pdfError(413),415:pdfError(415),
        422:pdf?'Сверьте накладную и данные рейса, затем нажмите «Обновить».':
          'Проверьте заполнение полей. Нажмите «Обновить», чтобы вернуться к форме.',
        503:'Обмен временно приостановлен. Обновите данные позже.'
      }[e.status];
      notice(message || (posting?'Ответ не получен. Перед повтором обновите статус операции.':
        'Не удалось получить статус. Обновите данные.'),'warn');
    }
    function wait(last) {
      header();
      notice(description(last),last.state);
      if(last.state==='queued' && ['dispatch','auto','unassign','tariff','reschedule','assign'].includes(last.action) ||
          last.action==='cancel' && last.state==='verifying'){
        const cancel=last.action==='cancel';
        panel.append(button(cancel?'Отозвать запрос':'Отозвать до отправки',async()=>{
          if(busy||!active()||!confirm('Отозвать запрос '+name+'?'))return;
          clearTimeout(panel.timer);busy=true;
          try{
            await Api.req('POST',path+'/withdraw',{job_id:last.id,confirmed:true});
            record.payload=null;record.open=null;
          }catch{if(active())notice('Статус изменился. Сверяем результат.','warn')}
          finally{busy=false;if(active())refresh()}
        }));
      }
      if (reads < delays.length) panel.timer = setTimeout(read,delays[reads++]);
      else notice('Автопроверка приостановлена. Нажмите «Обновить», чтобы узнать результат.');
    }
    async function read() {
      if (!active() || busy) return;
      clearTimeout(panel.timer);
      busy = true;
      panel.querySelectorAll('button,input,select').forEach(el=>el.disabled=true);
      try {
        if (record.post) await record.post;
        if (!active()) return;
        const attempt = record.attempt;
        const data = await Api.req('GET',path);
        if (!active()) return;
        if (record.attempt!==attempt) {panel.timer=setTimeout(read,0);return}
        if (pending.has(data.last?.state)) return wait(data.last);
        draw(data,attempt);
      } catch (e) {
        if (active()) error(e,false);
      } finally {busy = false}
    }
    function draw(data, attempt) {
      const actions = [...new Set(data.actions)].filter(a=>a!=='packing' && Object.hasOwn(labels,a));
      if (data.packing==='attach') actions.push('packing');
      if (!actions.length && !data.last && !data.hint) {panel.hidden=true;panel.replaceChildren();return}
      if (record.resultId && data.last?.id===record.resultId && ['confirmed','rejected','conflict'].includes(data.last.state)) {
        record.payload=null;
        if (data.last.action==='draft' && data.last.state==='confirmed') {
          record.edits={};
          record.editedAt=null;
        }
      }
      header();
      if (data.last) notice(description(data.last),data.last.state);
      if (data.hint) notice(data.hint);
      if (data.last?.action==='packing' && data.last.state==='confirmed') {
        notice(afterSync);
      }
      if (!data.revision || !actions.length) return;
      const controls = element('div',null,'x21-actions');
      panel.append(controls);
      const forms=['draft','assign','dispatch','reschedule','tariff','cancel'];
      const choose = action => {
        if (forms.includes(action)) {
          record.open = record.open===action ? null : action;
          draw(data,attempt);
        } else send(action,{});
      };
      for (const action of actions) {
        if (action==='packing') continue;
        const node = button(labels[action],()=>choose(action),actions.length===1);
        if (forms.includes(action)) node.setAttribute('aria-expanded',String(record.open===action));
        controls.append(node);
      }
      if (!controls.children.length) controls.remove();
      async function send(action, extra, courier, pdf) {
        if (!active() || busy || record.post || !actions.includes(action)) return;
        if (attempt!==record.attempt) return refresh();
        if (!confirm(question(action,name,extra,courier,pdf,data.driver)) || !active()) return;
        const body = {revision:data.revision,confirmed:true,...(pdf?{sha256:pdf.info.sha256}:{action}),...extra};
        // Reuse the same key if the response was lost and the operator retries unchanged fields.
        const payload = JSON.stringify(body);
        if (record.payload!==payload) {
          record.requestId = crypto.randomUUID();
          record.payload = payload;
          record.resultId = null;
        }
        record.attempt++;
        busy = true;
        clearTimeout(panel.timer);
        panel.replaceChildren();
        notice('Отправляем запрос…');
        try {
          const command={...body,request_id:record.requestId};
          record.post = pdf ? pdfPost(path+'/packing',pdf.file,command) : Api.req('POST',path,command);
          // On desktop the sheet can cover a second copy of this shipment.
          for (const other of document.querySelectorAll('.x21')) {
            if (other!==panel && other.dataset.key===key) other.dispatchEvent(new Event('exchange-refresh'));
          }
          const last = await record.post;
          record.resultId = last.id;
          record.open = null;
          record.courier = null;
          record.expectPdf=false;
          if (!active()) return;
          reads = 0;
          if (pending.has(last.state)) wait(last);
          else {header();notice(description(last),last.state);panel.timer=setTimeout(read,1000)}
        } catch(e) {
          if (active()) error(e,true,!!pdf);
        } finally {
          record.post=null;
          busy=false;
        }
      }
      const action = actions.includes(record.open)?record.open:(data.packing==='attach'?'packing':null);
      if (!actions.includes(action)) return;
      const form = element('form',null,'x21-form');
      form.autocomplete = 'off';
      panel.append(form);
      const route=data.route||{};
      if(action==='dispatch'){
        form.append(element('p',[route.address,route.phone,route.ext&&'доб. '+route.ext,route.window,route.unload,route.note].filter(Boolean).join(' · ')));
        form.append(element('p','Сверьте контакт, дату, получателя и состав с PDF. Ставка и подъём — сумма курьеру. Цены на площадке не изменятся.'));
      }
      if(action==='cancel'){
        form.append(element('p','CRM остановит дальнейшие изменения этого рейса. Для завершения отмените доставку в прежней программе и дождитесь синхронизации. Заказ на площадке останется без изменений.'));
        const label=element('label','Причина','field');
        const select=element('select');select.name='reason';select.required=true;
        select.append(new Option('Укажите причину',''),new Option('Клиент отказался','client'),new Option('Отмена на площадке','market'),new Option('Ошибка оформления','mistake'),new Option('Другое','other'));
        label.append(select);form.append(label);
      }
      const addInput=(key,text,type)=>{
        const label=element('label',text,'field'),input=element('input');
        input.type=type;input.name=key;input.required=true;
        if(type==='number'){input.min='0';input.max='999999';input.step='1';input.inputMode='numeric'}
        input.value=route[key]??'';
        label.append(input);form.append(label);
      };
      if(['dispatch','reschedule'].includes(action))addInput('day','Дата доставки','date');
      if(['dispatch','tariff'].includes(action)){
        addInput('delivery_rub','Ставка курьеру, ₽','number');
        addInput('lift_rub','Подъём, ₽','number');
        form.append(element('p','Укажите целые рубли. Если подъёма нет, укажите 0. Суммы начисления на кассу не влияют.'));
      }
      if (action==='draft') {
        form.append(element('p',draftNote));
        if (record.editedAt && record.editedAt!==data.revision) {
          form.append(element('p','Заказ изменился. Сверьте сохранённые поля перед отправкой.','warn'));
        }
        for (const [field,title,placeholder,type='text'] of fields) {
          const label=element('label',title,'field');
          const input=element('input');
          input.type=type;
          input.name=field;
          input.value=record.edits[field] ?? data.defaults?.[field] ?? '';
          input.required=field!=='day';
          input.placeholder=placeholder;
          input.oninput=()=>{
            input.setCustomValidity('');
            record.edits[field]=input.value;
            record.editedAt=data.revision;
          };
          label.append(input);
          form.append(label);
        }
      } else if (action==='assign'||action==='dispatch') {
        const current=data.couriers.find(c=>c.id===data.current);
        const label=element('label',current?'Сменить курьера · сейчас '+current.name:'Курьер','field');
        const select=element('select');
        select.name='courier_id';
        select.required=true;
        select.append(new Option('Выберите курьера',''));
        if(action==='dispatch')select.append(new Option('Авто по маршруту и загрузке','auto'));
        for (const c of data.couriers) {
          if (c.id!==data.current) select.append(new Option(c.name,c.id,false,c.id===record.courier));
        }
        select.onchange=()=>{record.courier=select.value};
        label.append(select);
        form.append(label);
      }
      const submit=element('button',action==='packing'?'Прикрепить PDF':action==='draft'?'Создать рейс без курьера':'Назначить курьера','btn pri sm');
      if(['dispatch','cancel','tariff','reschedule'].includes(action))submit.textContent=labels[action];
      submit.type='submit';
      form.append(submit);
      let selected=()=>null;
      if (action==='packing' || action==='dispatch' || (action==='draft' && data.packing==='draft')) {
        const draft=action==='draft';
        const group=element('div',null,'x22-select');
        const label=element('label',draft?'Накладная PDF · до 8 МБ, по желанию':'Накладная PDF · до 8 МБ','field');
        const input=element('input');
        input.type='file';input.accept='application/pdf,.pdf';
        input.required=!draft;
        label.append(input);
        const preview=element('div',null,'x22-preview');
        preview.setAttribute('aria-live','polite');
        const reset=button('Убрать PDF',()=>{
          input.value='';
          input.dispatchEvent(new Event('change'));
        });
        const warning=assignedWarning(data.driver);
        if (!draft && warning) group.append(element('p',warning,'x22-driver'));
        group.append(label,reset,preview);
        group.append(element('p',afterSync));
        if (draft) form.querySelector('p').after(group);
        else form.prepend(group);
        reset.hidden=!(draft && record.expectPdf);
        submit.disabled=!draft || !!record.expectPdf;
        if (!reset.hidden) preview.textContent='Выберите PDF заново или уберите его для создания рейса без файла.';
        const valid=()=>active() && form.isConnected && attempt===record.attempt;
        let version=0;
        const fill=(file,info)=>{
          version++;
          record.expectPdf=!!file;
          reset.hidden=!file;
          submit.disabled=!info && (!!file || !draft);
          if (!draft) return;
          submit.textContent=file?'Создать рейс с PDF':'Создать рейс без курьера';
          for (const field of ['cb','packs']) {
            const el=form.elements.namedItem(field);
            el.setCustomValidity('');
            el.readOnly=!!file;
            el.value=file?info?.[field]||'':record.edits[field]??data.defaults?.[field]??'';
          }
        };
        selected=inspectOnChange(input,preview,valid,fill);
        if (draft && data.saved_packing===true) {
          label.before(element('p','В заказе уже есть накладная. Для отправки подходит только сохранённая версия PDF.'));
          const saved=button('Взять PDF из заказа CRM',async()=>{
            if (!valid() || busy || saved.disabled) return;
            input.value='';
            input.dispatchEvent(new Event('change'));
            const readVersion=version;
            submit.disabled=saved.disabled=true;
            preview.textContent='Получаем накладную из заказа…';
            try {
              const response=await fetch(path+'/packing',{headers:{Authorization:'Bearer '+Api.token},
                mode:'same-origin',credentials:'same-origin',cache:'no-store',redirect:'error'});
              if (!response.ok || !response.headers.get('content-type')?.includes('application/pdf')) throw Error();
              const file=new File([await response.blob()],'Накладная CRM.pdf',{type:'application/pdf'});
              if (!valid() || readVersion!==version) return;
              const transfer=new DataTransfer();
              transfer.items.add(file);
              input.files=transfer.files;
              input.dispatchEvent(new Event('change'));
            } catch {
              if (!valid() || readVersion!==version) return;
              record.expectPdf=true;
              reset.hidden=false;
              preview.textContent='Не удалось получить PDF. Выберите файл или уберите PDF для создания рейса без него.';
            } finally {saved.disabled=false}
          });
          reset.before(saved);
        }
      }
      form.onsubmit=e=>{
        e.preventDefault();
        if (submit.disabled || !form.isConnected) return;
        const pdf=selected();
        if (action==='dispatch' && !pdf)return;
        if (action==='packing') return pdf && send(action,{},null,pdf);
        if (action==='draft' && !pdf && form.querySelector('input[type=file]')?.files.length) return;
        const extra={};
        for (const input of form.elements) {
          if (!input.name || (pdf && ['cb','packs'].includes(input.name))) continue;
          let value=input.value.trim();
          let invalid='';
          if (input.name==='cb') {
            value=value.toUpperCase();
            if (!/^(?:УУ)?ЦБ-\d+$/.test(value)) invalid='Укажите номер в формате ЦБ-1234 или УУЦБ-1234';
          }
          if (input.name==='packs') {
            const count=/^([1-9]\d*)(?: *уп\.?)?$/i.exec(value);
            if (count) value=count[1]+' уп';
            else invalid='Укажите общее число упаковок, например 12 уп';
          }
          if (invalid || (input.required && !value)) {
            input.setCustomValidity(invalid || 'Заполните поле');
            return input.reportValidity();
          }
          if (value) extra[input.name]=input.type==='number'?Number(value):value;
        }
        if(action==='dispatch'){
          const courier=extra.courier_id==='auto'?'Авто по маршруту':data.couriers.find(c=>c.id===extra.courier_id)?.name;
          if(courier)send(action,extra,courier,pdf);
        } else if (action==='assign') {
          const courier=data.couriers.find(c=>c.id===extra.courier_id && c.id!==data.current);
          if (courier) send(action,extra,courier.name);
        } else send(action,extra,null,pdf);
      };
    }
    read();
  };

  function attach(scope) {
    if (!state.live) return;
    const order=state.orders.find(o=>o.id===state.selectedOrderId);
    if (order?.channel!=='Дилер') return;
    for (const box of document.querySelectorAll(scope+' .detail-box[data-shipment-id]')) {
      const key=box.dataset.shipmentId;
      const index=order.shipments.findIndex(s=>s.id===key);
      if (index>=0) window.mountExchange021(box,key,'Заказ № '+order.number+' · рейс № '+(index+1));
    }
  }
  // The shell paints the sheet before making it visible. Wait until both are done.
  const sheet=renderOrderSheet, orders=renderOrders;
  renderOrderSheet=()=>{sheet();queueMicrotask(()=>attach('#orderSheet.show #sheetBody'))};
  renderOrders=()=>{orders();queueMicrotask(()=>attach('#pane-orders.active .crm-right'))};
})();
