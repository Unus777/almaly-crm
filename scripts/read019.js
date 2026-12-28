// Run in the connected Codex workspace. Only metadata and bounded value reads.
// No model-visible cells, no links or credentials in logs or command arguments.
(async () => {
  const cmd = async command => {
    const r = await tools.exec_command({cmd:'cd almaly-crm && '+command});
    if (r.exit_code!==0) throw Error('local setup');
    return r.output.trim();
  };
  if (!force) {
    const ports=await cmd('/usr/sbin/lsof -nP -iTCP:8818 -iTCP:8820 -sTCP:LISTEN 2>/dev/null || true');
    if (!ports.includes('127.0.0.1:8818') && !ports.includes('127.0.0.1:8820')) return 'Просмотр выключен';
  }
  const config=JSON.parse(await cmd('cat .local/company-read/sources019.json'));
  // These five books are explicitly scoped to 2026. Preserve December when the year rolls over.
  const month=[await cmd('TZ=Europe/Moscow date +%Y-%m'),'2026-12'].sort()[0];
  const label='Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь'.split(' ')[Number(month.slice(5))-1]+' '+month.slice(0,4);
  const old=JSON.parse(await cmd(".venv/bin/python -c 'import json;print(json.dumps(json.load(open(\".local/company-read/sheets.json\")).get(\"versions\",{})))'"));
  const data={versions:{},month};
  async function read(key) {
    const spreadsheet_id=config[key];
    if(!/^[a-zA-Z0-9_-]{30,100}$/.test(spreadsheet_id)) throw Error('missing '+key);
    const meta=async()=> (await tools.mcp__codex_apps__google_drive_get_spreadsheet_metadata({spreadsheet_id})).structuredContent;
    const m=await meta();
    if(!m?.sheets?.length||!m.modified_time) throw Error('metadata '+key);
    const cash=!['delivery','portal','warehouse','tasks','clients','stock'].includes(key);
    const stamp=m.modified_time+(cash?month:'');
    data.versions[key]=stamp;
    if(!force && old[key]===stamp) return;
    async function cells(tab,cols,keys){
      const size=m.sheets.find(s=>s.properties.title===tab)?.properties.gridProperties?.rowCount;
      if(!size||size>20000) throw Error('grid '+key);
      const get=async ranges=>{
        const reply=(await tools.mcp__codex_apps__google_drive_get_spreadsheet_ranges({spreadsheet_id,ranges:ranges.map(range=>({sheet_name:tab,range}))})).structuredContent;
        if(!reply?.valueRanges||reply.valueRanges.length!==ranges.length) throw Error('range '+key);
        return reply.valueRanges.map(x=>x.values||[]);
      };
      const [ids]=await get([keys[0]+'1:'+keys[0]+size]);
      if(!ids.length) throw Error('empty '+key);
      const rows=[];
      const step=key==='delivery'?60:160;
      for(let start=1;start<=ids.length;start+=step){
        const end=Math.min(ids.length,start+step-1);
        const arrays=await get(cols.map(([a,b])=>a+start+':'+b+end));
        for(let i=0;i<=end-start;i++){
          const row=arrays.flatMap((a,n)=>Array.from({length:cols[n][1].charCodeAt(0)-cols[n][0].charCodeAt(0)+1},(_,j)=>a[i]?.[j]??''));
          if(String(ids[start+i-1]?.[0]??'')!==String(row[keys[1]])) throw Error('row check '+key);
          rows.push(row);
        }
      }
      return rows;
    }
    if(key==='delivery'){
      data.delivery=await cells('Доставки',['AV'],['C',2]);
      data.docs=await cells('_docs',['AA','CE'],['A',0]);
      for(const row of data.delivery.slice(1)){
        for(const i of [8,10,11,12,13,15,16,19,20]) row[i]='';
        row[14]=String(row[14]).split('\n').filter(l=>l.startsWith('Время доставки: ')||l.startsWith('Ozon: ')).join('\n');
      }
    } else if(key==='portal'){
      data.portal=await cells('Заявки',['AR'],['A',0]);
      for(const row of data.portal.slice(1)) for(const i of [5,8,14]) row[i]='';
    } else if(key==='clients'){
      const records=await cells('БАЗА ДИЛЛЕРЫ',['AC','EE','II'],['A',0]);
      data.clients=records.slice(1);
    } else if(key==='stock'){
      data.stock=[];
      for(const size of ['60x60','60x120']) data.stock.push(await cells(size,['AD','HK'],['A',0]));
    } else if(key==='warehouse') data.warehouse=await cells('Заказы',['AE'],['B',1]);
    else if(key==='tasks') data.tasks=await cells('Данные',['AE'],['B',1]);
    else {
      const office=key==='office';
      const rows=await cells(label,office?['AD','FJ']:['AE','IP'],['A',0]);
      data[key]=rows.slice(6);
    }
    if((await meta())?.modified_time!==m.modified_time) throw Error('changed during read '+key);
  }
  async function reliable(key) {
    for(let n=0;n<3;n++) {
      try { await read(key);return; }
      catch (e) {
        if(n===2) throw Error('Could not validate '+key);
        await new Promise(resolve=>setTimeout(resolve,3000*(n+1)));
      }
    }
  }
  const keys=['delivery','portal','warehouse','tasks','clients','stock','balashikha','office','lyublino','yauza','tver'];
  for(let n=0;n<keys.length;n+=3) await Promise.all(keys.slice(n,n+3).map(reliable));
  const source=JSON.stringify(data).replace(/[^\x20-\x7e]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
  const proc=await tools.exec_command({cmd:"cd almaly-crm && umask 077 && stty raw -echo && python3 -c 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read("+source.length+"))' | .venv/bin/python -m scripts.install019",tty:true,yield_time_ms:500});
  if(!proc.session_id)throw Error('stdin unavailable');
  let r;
  for(let i=0;i<source.length;i+=32000){
    r=await tools.write_stdin({session_id:proc.session_id,chars:source.slice(i,i+32000),yield_time_ms:i+32000<source.length?15:1000,max_output_tokens:100});
    if(r.exit_code!=null) break;
  }
  if(r.session_id) r=await tools.write_stdin({session_id:r.session_id,chars:'',yield_time_ms:10000});
  if(r.exit_code!==0 || !/^OK [0-9 ,]+$/.test(r.output.trim())) throw Error('snapshot validation');
  return r.output.trim();
})()
