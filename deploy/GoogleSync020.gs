/**
 * Standalone private Apps Script. No web deployment or bound spreadsheet.
 * Set CRM020_ORIGIN in script properties to the HTTPS service origin without a trailing slash.
 * Set CRM020_FBS_WAREHOUSE_ID for matching numeric warehouse IDs in delivery notes.
 * In Project settings → Script properties, add CRM020_PIN (one-time code)
 * or CRM020_CONFIG (JSON containing ids and secret). Then run setup020 once.
 * Only the owner should have editor access. Never put credentials in the code.
 */
const CASH020 = ['balashikha', 'office', 'tver'];
const BOOKS020 = ['delivery', 'portal', 'warehouse', 'tasks', 'clients', 'stock', ...CASH020];

function setup020() {
  run020_(true);
}

function sync020() {
  run020_(false);
}

function run020_(setup) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) throw new Error('CRM020 busy');
  try {
    const props = PropertiesService.getScriptProperties();
    if (setup && !props.getProperty('CRM020_CONFIG')) {
      enroll020(props.getProperty('CRM020_PIN'));
    }
    const config = config020_(props.getProperty('CRM020_CONFIG'));
    const raw = snapshot020_(config.ids);
    post020_('sheets020', config.secret, JSON.stringify(raw));
    if (setup) {
      // Only create a trigger once the server accepts the first snapshot.
      const existing = ScriptApp.getProjectTriggers().filter(t =>
        t.getHandlerFunction() === 'sync020' &&
        t.getTriggerSource() === ScriptApp.TriggerSource.CLOCK);
      if (!existing.length) ScriptApp.newTrigger('sync020').timeBased().everyMinutes(10).create();
      for (const duplicate of existing.slice(1)) ScriptApp.deleteTrigger(duplicate);
    }
  } finally {
    lock.releaseLock();
  }
}

function config020_(value) {
  try {
    const config = JSON.parse(value);
    if (typeof config.secret !== 'string' || !/^[A-Za-z0-9._~+\/-]{32,256}={0,2}$/.test(config.secret)) throw new Error();
    const ids = {};
    for (const key of BOOKS020) {
      const id = config.ids[key];
      if (typeof id !== 'string' || !/^[A-Za-z0-9_-]{30,100}$/.test(id)) throw new Error();
      ids[key] = id;
    }
    return {ids, secret: config.secret};
  } catch (_) {
    throw new Error('CRM020 invalid configuration');
  }
}

function enroll020(pin) {
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty('CRM020_CONFIG')) throw new Error('CRM020 already configured');
  if (typeof pin !== 'string' || !/^[a-fA-F0-9]{32}$/.test(pin)) throw new Error('CRM020 missing or invalid PIN');
  const response = post020_('enroll020', pin, '{}');
  try {
    const reply = JSON.parse(response.getContentText());
    if (reply.ok === false) throw new Error();
    const config = config020_(JSON.stringify(reply.config || reply));
    props.setProperty('CRM020_CONFIG', JSON.stringify(config));
    props.deleteProperty('CRM020_PIN');
  } catch (_) {
    throw new Error('CRM020 could not save enrollment');
  }
}

function post020_(action, credential, payload) {
  if (action !== 'enroll020' && action !== 'sheets020') throw new Error('CRM020 invalid endpoint');
  const origin = PropertiesService.getScriptProperties().getProperty('CRM020_ORIGIN');
  if (!/^https:\/\/[a-z0-9.-]+(:[0-9]{1,5})?$/i.test(origin)) throw new Error('CRM020 invalid origin');
  // Stay within the smaller Caddy limit, counting UTF-8 bytes.
  if (Utilities.newBlob(payload).getBytes().length >= 20000000) throw new Error('CRM020 payload too large');
  let response;
  try {
    response = UrlFetchApp.fetch(origin + '/service/' + action, {
      method: 'post',
      headers: {Authorization: 'Bearer ' + credential},
      contentType: 'application/json; charset=utf-8',
      payload,
      followRedirects: false,
      validateHttpsCertificates: true,
      muteHttpExceptions: true
    });
  } catch (_) {
    throw new Error('CRM020 HTTPS request failed');
  }
  const status = response.getResponseCode();
  if (status !== 200 && status !== 202) throw new Error('CRM020 ' + action + ' HTTP ' + status);
  return response;
}

function snapshot020_(ids) {
  const current = Utilities.formatDate(new Date(), 'Europe/Moscow', 'yyyy-MM');
  const month = current > '2026-12' ? '2026-12' : current;
  const months = 'Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь'.split(' ');
  const cashTab = months[Number(month.slice(5)) - 1] + ' ' + month.slice(0, 4);
  // Title, selected column pairs, key column, key offset after joining, leading rows to skip.
  const layout = {
    delivery: [['Доставки', ['AV'], 'C', 2, 0], ['_docs', ['AA', 'CE'], 'A', 0, 0]],
    portal: [['Заявки', ['AR'], 'A', 0, 0]],
    warehouse: [['Заказы', ['AE'], 'B', 1, 0]],
    tasks: [['Данные', ['AE'], 'B', 1, 0]],
    clients: [['БАЗА ДИЛЛЕРЫ', ['AC', 'EE', 'II'], 'A', 0, 1]],
    stock: ['60x60', '60x120'].map(name => [name, ['AD', 'HK'], 'A', 0, 0])
  };
  const raw = {month, versions: {}};
  for (const key of BOOKS020) {
    const cash = CASH020.includes(key);
    const tabs = cash ? [[cashTab, key === 'office' ? ['AD', 'FJ'] : ['AE', 'IP'], 'A', 0, 6]] : layout[key];
    // Fail closed on an edited workbook. Do not log cells, Drive IDs or Google errors.
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const {stamp, tables} = book020_(ids[key], tabs);
        raw.versions[key] = stamp + (cash ? month : '');
        raw[key] = key === 'stock' ? tables : tables[0];
        if (key === 'delivery') raw.docs = tables[1];
        break;
      } catch (_) {
        if (attempt) throw new Error('CRM020 workbook check failed: ' + key);
        Utilities.sleep(1500);
      }
    }
  }
  try {
    minimize020_(raw);
  } catch (_) {
    throw new Error('CRM020 invalid structured fields');
  }
  return raw;
}

function stamp020_(id) {
  const file = Drive.Files.get(id, {fields: 'id,modifiedTime,trashed', supportsAllDrives: true});
  if (file.id !== id || file.trashed || !file.modifiedTime) throw new Error();
  return new Date(file.modifiedTime).toISOString();
}

function book020_(id, tabs) {
  const stamp = stamp020_(id);
  const meta = Sheets.Spreadsheets.get(id, {
    fields: 'spreadsheetId,sheets(properties(title,gridProperties(rowCount)))'
  });
  if (meta.spreadsheetId !== id) throw new Error();
  const ranges = [];
  for (const [title, columns, key] of tabs) {
    const sheet = meta.sheets.find(s => s.properties.title === title);
    const size = sheet.properties.gridProperties.rowCount;
    if (!Number.isInteger(size) || size < 1 || size > 20000) throw new Error();
    for (const [a,b] of [key + key, ...columns]) {
      ranges.push("'" + title + "'!" + a + '1:' + b + size);
    }
  }
  const result = Sheets.Spreadsheets.Values.batchGet(id, {
    ranges, valueRenderOption: 'FORMATTED_VALUE', majorDimension: 'ROWS'
  });
  if (result.spreadsheetId !== id || result.valueRanges.length !== ranges.length || stamp020_(id) !== stamp) throw new Error();
  let next = 0;
  const tables = tabs.map(([, columns, , offset, skip]) => {
    const keys = result.valueRanges[next++].values || [];
    if (keys.length <= skip || keys.length > 20000) throw new Error();
    const blocks = columns.map(pair => ({
      values: result.valueRanges[next++].values || [],
      width: pair.charCodeAt(1) - pair.charCodeAt(0) + 1
    }));
    const rows = [];
    for (let i = skip; i < keys.length; i++) {
      const row = [];
      for (const {values, width} of blocks) {
        const cells = values[i] || [];
        if (cells.length > width) throw new Error();
        for (let j = 0; j < width; j++) row.push(cells[j] == null ? '' : String(cells[j]));
      }
      if (row[offset] !== String(keys[i][0] == null ? '' : keys[i][0])) throw new Error();
      rows.push(row);
    }
    return rows;
  });
  return {stamp, tables};
}

// Send only fields consumed by scripts/install019.prepare. Keep the original headers.
function trip024_(row) {
  // Select fields on the Google side. Do not copy raw metadata, credentials or whole JSON lines.
  const trip = {};
  function clean(s) {
    return String(s || '').split('\n').map(l=>l.trim()).filter(l => l &&
      !/[\[\]{}]|https?:|@|(?:token|secret|private|hidden|password|ключ|пароль|bearer|api.key|jwt|CRM-0\d+|Ozon:|Дилер:|Возврат:|CRM024:)/i.test(l)
    ).join('\n').slice(0,1200);
  }
  function put(key,v) {
    const t=clean(v);
    if(t) trip[key]=t;
  }
  function money(key,v) {
    const n=String(v||'').replace(/[\s₽]/g,'').replace(',','.');
    if(/^-?\d{1,12}(\.\d{1,2})?$/.test(n)) trip[key]=n;
  }
  if (/^\d{1,12}$/.test(row[8])) trip.ext=row[8];
  put('unload',row[10]);put('closedAt',row[16]);
  money('amount',row[11]);money('lift',row[12]);money('pay',row[13]);
  const notes=[],driver=[];
  for(const line of row[14].split('\n')){
    if(line.startsWith('Дилер: ')){
      try {
        const d=JSON.parse(line.slice(7));
        money('price',d.price);money('cash',d.cash);put('cashDone',d.cash_done);
      } catch(_) {}
    } else if (line.startsWith('Ozon: ')){
      try{notes.push(clean(JSON.parse(line.slice(6)).address_comment))}catch(_){}
    } else if(line.startsWith('Телефон прораба: '))put('foreman',line.slice(line.indexOf(':')+1));
    else if(!/^(Время доставки|CRM024|Возврат|CRM-0\d+)/.test(line))notes.push(line);
  }
  put('instruction',[...new Set(notes)].join('\n'));
  const keys={'Согласовано':'agreed','Принял':'ack','На месте':'onSite','В пути':'travel','Цена возврата':'returnPrice','Клиент предупреждён':'returnNote'};
  for(const line of row[15].split('\n')){
    const pos=line.indexOf(':'),k=line.slice(0,pos),v=line.slice(pos+1);
    if(/^Ozon закрыт до вручения(?::|$)/.test(line)){trip.early='1';continue;}
    if(k==='Запрос передачи'){
      try{const req=JSON.parse(v);put('transfer',[req.reason,req.note,req.at].filter(Boolean).join(' · '))}catch(_){}
    } else if (pos>0 && Object.prototype.hasOwnProperty.call(keys,k)) put(keys[k],v);
    else driver.push(line);
  }
  put('driverNote',driver.join('\n'));
  return Object.keys(trip).length ? '\nCRM024: '+JSON.stringify(trip) : '';
}

function minimize020_(raw) {
  function select(record, fields) {
    if (!record || typeof record !== 'object' || Array.isArray(record)) throw new Error();
    const data = {};
    for (const field of fields) if (Object.prototype.hasOwnProperty.call(record, field)) data[field] = record[field];
    return data;
  }
  const fbsWarehouse = PropertiesService.getScriptProperties().getProperty('CRM020_FBS_WAREHOUSE_ID');
  if (fbsWarehouse && !/^\d+$/.test(fbsWarehouse)) throw new Error('CRM020 invalid warehouse ID');
  for (const row of raw.delivery.slice(1)) {
    const fields024=trip024_(row);
    // Opaque dispatch metadata, never send credentials or the full driver note.
    row[19] = /^[a-z0-9_-]{1,20}$/.test(row[19]) ? row[19] : '';
    row[20] = /^\d{1,12}$/.test(row[20]) ? row[20] : '';
    const service = [row[6], row[10], row[14]].join(' ');
    row[10] = /ППЗ|FBS Алмалы/i.test(service) || (fbsWarehouse && service.includes(fbsWarehouse)) ? 'FBS' : '';
    for (const i of [8, 11, 12, 13, 15, 16]) row[i] = '';
    row[14] = row[14].split('\n').filter(line =>
      line.startsWith('Время доставки: ') || line.startsWith('Ozon: ') || /^CRM-021-[a-f0-9-]{36}$/.test(line)
    ).map(line => line.startsWith('Ozon: ')
      ? 'Ozon: ' + JSON.stringify(select(JSON.parse(line.slice(6)), ['customer', 'products', 'src', 'window']))
      : line).join('\n')+fields024;
  }
  for (const row of raw.portal.slice(1)) {
    for (const i of [5, 8, 14]) row[i] = '';
    if (row[17]) row[17] = JSON.stringify(JSON.parse(row[17]).map(item =>
      select(item, ['art', 'name', 'format', 'sqm', 'kg', 'packs', 'wh'])
    ));
  }
  for (const row of raw.warehouse.slice(1)) row[2] = '';
  for (const key of CASH020) {
    for (const row of raw[key].slice(1)) {
      for (const i of key === 'office' ? [4, 7] : [7, 10, 11]) row[i] = '';
    }
  }
}
