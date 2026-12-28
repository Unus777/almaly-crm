/* node tests/google_sync020.js — synthetic fixture and in-memory Apps Script services. */
'use strict';
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'deploy/GoogleSync020.gs'), 'utf8');
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'deploy/google020/appsscript.json')));
assert.deepEqual(manifest.oauthScopes.map(s => s.split('/').pop()).sort(), [
  'drive.metadata.readonly', 'script.external_request', 'script.scriptapp', 'spreadsheets.readonly'
]);
assert.deepEqual(manifest.dependencies.enabledAdvancedServices.map(s => s.userSymbol), ['Sheets', 'Drive']);
const python = (code, input) => execFileSync(process.env.PYTHON || path.join(root, '.venv/bin/python'), ['-c', code],
  {cwd: root, encoding: 'utf8', input, stdio: ['pipe', 'pipe', 'pipe']});
const raw = JSON.parse(python('import json;from tests.test_google020 import fixture;print(json.dumps(fixture()))'));
const month = '2026-12';
const cash = ['office', 'balashikha', 'tver'];
const tables = {};
function add(key, title, rows, columns, skip = 0) {
  const values = Array.from({length: skip}, () => ['private']);
  for (const cells of rows) {
    const row = [];
    let index = 0;
    for (const col of columns) row[col.charCodeAt(0)-65] = cells[index++];
    if (title === '_docs') row[1] = 'private';
    values.push(row);
  }
  (tables[key] ||= {})[title] = values;
}
add('delivery', 'Доставки', raw.delivery, 'ABCDEFGHIJKLMNOPQRSTUV');
add('delivery', '_docs', raw.docs, 'ACDE');
add('portal', 'Заявки', raw.portal, 'ABCDEFGHIJKLMNOPQR');
add('warehouse', 'Заказы', raw.warehouse, 'ABCDE');
add('tasks', 'Данные', raw.tasks, 'ABCDE');
add('clients', 'БАЗА ДИЛЛЕРЫ', raw.clients, 'ABCEI', 1);
add('stock', '60x60', raw.stock[0], 'ABCDHIJK');
add('stock', '60x120', raw.stock[1], 'ABCDHIJK');
for (const key of cash) {
  add(key, 'Декабрь 2026', raw[key], key === 'office' ? 'ABCDFGHIJ' : 'ABCDEIJKLMNOP', 6);
}

function fixture() {
  const ids = Object.fromEntries(Object.keys(tables).map(k => [k, k.padEnd(40, '_')]));
  const pin = 'a'.repeat(32);
  const config = {ids, secret: 'Y'.repeat(40)};
  const props = new Map([['CRM020_PIN', pin], ['CRM020_ORIGIN', 'https://crm.example.test'], ['CRM020_FBS_WAREHOUSE_ID', '12345']]);
  const state = {props, triggers: [], requests: [], status: 202, readers: 0};
  const keyOf = id => id.replace(/_+$/, '');
  const api = {
    PropertiesService: {getScriptProperties: () => ({
      getProperty: k => props.get(k) || null,
      setProperty: (k,v) => props.set(k, v),
      deleteProperty: k => props.delete(k)
    })},
    ScriptApp: {
      TriggerSource: {CLOCK: 'clock'},
      getProjectTriggers: () => state.triggers,
      newTrigger: handler => ({timeBased: () => ({everyMinutes: n => ({create: () => {
        state.triggers.push({getHandlerFunction: () => handler, getTriggerSource: () => 'clock', minutes:n});
      }})})})
    },
    LockService: {getScriptLock: () => ({
      tryLock: () => { if (state.locked) return false; state.locked = true; return true; },
      releaseLock: () => { state.locked = false; }
    })},
    Utilities: {
      formatDate: () => '2027-01', sleep: () => {},
      newBlob: s => ({getBytes: () => ({length: state.oversize && s !== '{}' ? 20000000 : Buffer.byteLength(s)})})
    },
    Drive: {Files: {get: id => {
      const t = state.changed ? ++state.readers : 0;
      return {id, modifiedTime: new Date(Date.UTC(2026, 11, 1, 0, 0, t)).toISOString()};
    }}},
    Sheets: {Spreadsheets: {
      get: id => ({spreadsheetId: id, sheets: Object.keys(tables[keyOf(id)]).map(title =>
        ({properties: {title, gridProperties: {rowCount: state.unbounded ? 20001 : 100}}}))}),
      Values: {batchGet: (id, opts) => {
        assert.equal(opts.valueRenderOption, 'FORMATTED_VALUE');
        return {spreadsheetId:id, valueRanges: opts.ranges.map(range => {
          const [,title,a,b] = /^'(.+)'!([A-Z])1:([A-Z])100$/.exec(range);
          const values = tables[keyOf(id)][title].map(row => row.slice(a.charCodeAt(0)-65,b.charCodeAt(0)-64));
          if (state.badKey && title === 'Доставки' && a === 'C') values[1] = ['wrong'];
          return {values};
        })};
      }}
    }},
    UrlFetchApp: {fetch: (url, opts) => {
      state.requests.push({url, opts});
      const enrolling = url.endsWith('/enroll020');
      assert.equal(url, 'https://crm.example.test/service/' + (enrolling ? 'enroll020' : 'sheets020'));
      assert.equal(opts.method, 'post');
      assert.equal(opts.followRedirects, false);
      assert.equal(opts.validateHttpsCertificates, true);
      assert.equal(opts.headers.Authorization, 'Bearer ' + (enrolling ? pin : config.secret));
      assert.ok(!opts.payload.includes(pin) && !opts.payload.includes(config.secret));
      if (enrolling) assert.equal(opts.payload, '{}');
      return {getResponseCode: () => enrolling ? (state.enrollStatus || 200) : state.status,
        getContentText: () => JSON.stringify({ok:true, config})};
    }}
  };
  vm.runInNewContext(source, api);
  return Object.assign(state, {api});
}

for (const origin of ['', 'http://crm.example.test', 'https://crm.example.test/extra']) {
  const run = fixture();
  run.props.set('CRM020_ORIGIN', origin);
  assert.throws(() => run.api.setup020(), /invalid origin/);
  assert.equal(run.requests.length, 0);
  assert.equal(run.triggers.length, 0);
}
{
  const {api, props} = fixture();
  const delivery = ['warehouse 12345', 'warehouse 67890', 'FBS Алмалы', 'rFBS'].map(value => {
    const row = Array(22).fill('');
    row[14] = value;
    return row;
  });
  const input = {delivery:[[], ...delivery], portal:[], warehouse:[], office:[], balashikha:[], tver:[]};
  api.minimize020_(input);
  assert.deepEqual(delivery.map(row => row[10]), ['FBS', '', 'FBS', '']);
  props.set('CRM020_FBS_WAREHOUSE_ID', 'not-a-number');
  assert.throws(() => api.minimize020_(input), /invalid warehouse ID/);
}

const valid = fixture();
const trip = Array(22).fill('');
trip[8]='0042';trip[10]='Лифт';trip[11]='1 200 ₽';trip[13]='800';
trip[14]='Дилер: {"cash":1234,"price":500,"hidden":"forbidden"}\nПодъезд 1\nprivate token';
trip[15]='Принял: 12:00\nВ пути: 12:35\nЗапрос передачи: {"reason":"Другой район","password":"forbidden"}';
const encoded = valid.api.trip024_(trip);
assert.equal(encoded.includes('forbidden'),false);
assert.equal(encoded.includes('private'),false);
assert.deepEqual(JSON.parse(encoded.trim().slice('CRM024: '.length)),{
  ext:'0042',unload:'Лифт',amount:'1200',pay:'800',cash:'1234',price:'500',
  instruction:'Подъезд 1',ack:'12:00',travel:'12:35',transfer:'Другой район'
});
valid.api.setup020();
assert.equal(valid.props.has('CRM020_PIN'), false);
assert.equal(valid.props.has('CRM020_CONFIG'), true);
assert.equal(valid.triggers.length, 1);
assert.equal(valid.triggers[0].minutes, 10);
assert.equal(valid.triggers[0].getHandlerFunction(), 'sync020');
valid.status = 200;
valid.api.setup020();
valid.api.sync020();
assert.equal(valid.triggers.length, 1);
assert.equal(valid.requests.length, 4);
const payload = valid.requests[1].opts.payload;
for (const text of ['private', 'secret', 'hidden']) assert.equal(payload.includes(text), false);
const received = JSON.parse(payload);
assert.equal(received.month, month);
assert.equal(Object.keys(received.versions).length, 9);
for(const removed of ['lyublino','yauza'])assert.ok(!(removed in received));
for (const [k,v] of Object.entries(received.versions)) {
  assert.equal(v, '2026-12-01T00:00:00.000Z' + (cash.includes(k) ? month : ''));
}
// Verify actual Python import results, including the leading zero in the posting number.
python(`
import json,sys
from scripts.install019 import prepare
from tests.test_company_read import ozon
from tests.test_google020 import fixture
old = {"delivery":[],"portal":[]}
data=fixture()
for removed in ("lyublino","yauza"):
    data.pop(removed)
    data["versions"].pop(removed)
expected, actual = [prepare(x,old,ozon()) for x in (data,json.load(sys.stdin))]
for k in ("delivery","portal","clients","stock","books","tasks","warehouse","docs"):
    assert expected[k] == actual[k], k
`, payload);

for (const [mode, value, count] of [['changed', true, 1], ['badKey',true,1], ['unbounded',true,1],
  ['oversize',true,1], ['status',302,2], ['status',403,2], ['enrollStatus',307,1]]) {
  const run = fixture();
  run[mode] = value;
  assert.throws(() => run.api.setup020(), /CRM020/);
  assert.equal(run.requests.length, count, mode);
  assert.equal(run.triggers.length, 0, mode);
  assert.equal(run.locked, false, mode);
}
console.log('GoogleSync020: local enrollment, trigger, 9 workbook import and failure checks passed.');
