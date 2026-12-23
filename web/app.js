'use strict';
if (window.frameElement?.matches('#frame-container > iframe[data-app="quicklook"]')) {
  document.documentElement.classList.add('planhub-embedded');
}

const $=s=>document.querySelector(s);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num=v=>{if(v===null||v===undefined||v==='')return null;const s=String(v).trim().replace(/[,，]/g,'');if(!s)return null;const n=Number(s.replace(/%$/,''));return Number.isFinite(n)?n/(s.endsWith('%')?100:1):null;};
const fmt=n=>n===null||n===undefined?'—':typeof n==='number'?n.toLocaleString('zh-CN',{maximumFractionDigits:3}):String(n);
const colors=['#2859f5','#25804a','#b6661d','#7656c3','#197c92','#bb4770'];
const chartGrid='#e5e7ed';
const state={tables:[],page:'home',file:'',query:'',basket:[],cache:new Map(),charts:[],chartType:'auto',axisSwapped:false,limit:'全部',baseline:false};
const AUTO_REFRESH_INTERVAL=5*60*1000;
let renderToken=0, searchTimer, syncProgressTimer, pollBusy=false, lastStamp='';
function toast(message){$('#toast').textContent=message;$('#toast').style.display='block';if(typeof uiFeedback==='function')uiFeedback($('#toast'),'toast');clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('#toast').style.display='none',4200);}
function apiUrl(path){
  const base=$('meta[name="quicklook-base"]')?.content || '';
  return base+'api/'+path;
}
async function api(path,body){
  let response;
  try{
    response=await fetch(apiUrl(path),body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  }catch{
    throw Error('连接数据速查服务失败，请重试。');
  }
  let data;
  try{data=await response.json();}catch{
    if([502,503,504].includes(response.status)){
      throw Error(`数据速查后端暂不可用（HTTP ${response.status}）。若重试仍失败，请检查门户主机上的数据速查服务。`);
    }
    throw Error(`数据接口返回异常（HTTP ${response.status}），请重试。`);
  }
  if(!response.ok)throw Error(data?.error||`请求失败（HTTP ${response.status}）`);
  return data;
}
async function tableData(id){
  if(state.cache.has(id))return state.cache.get(id);
  const version=state.catalogVersion||0;
  const pending=state.tableRequests??=new Map();
  const current=pending.get(id);
  if(current?.version===version)return current.promise;
  const request={version};
  request.promise=api('table?id='+encodeURIComponent(id)).then(data=>{
    if(version!==(state.catalogVersion||0))return tableData(id);
    state.cache.set(id,data);
    return data;
  }).finally(()=>{
    if(pending.get(id)===request)pending.delete(id);
  });
  pending.set(id,request);
  return request.promise;
}
function tableById(id){return state.tables.find(t=>t.id===id);}
function activeTables(){return state.tables.filter(t=>!t.archived);}
function dispose(){state.charts.forEach(c=>c.dispose());state.charts=[];}
function chart(element,option){if(!element)return;const instance=echarts.init(element);instance.setOption({color:colors,textStyle:{color:'#606775',fontFamily:'"Noto Sans SC","Source Han Sans SC","PingFang SC","Microsoft YaHei UI","Segoe UI",sans-serif'},animation:false,...option,tooltip:{backgroundColor:'#fff',borderColor:chartGrid,borderWidth:1,padding:[8,12],textStyle:{color:'#0b0d17',fontSize:12},extraCssText:'box-shadow:0 8px 20px rgba(15,23,42,.1);border-radius:8px;',...option.tooltip}});state.charts.push(instance);return instance;}
window.addEventListener('resize',()=>state.charts.forEach(c=>c.resize()));
if(typeof MutationObserver==='function')new MutationObserver(()=>{if($('#dialog').open&&typeof uiFeedback==='function')uiFeedback($('#dialog'),'dialog');}).observe($('#dialog'),{attributes:true,attributeFilter:['open']});
$('.skip-link').onclick=e=>{e.preventDefault();$('#main').focus();};
$('.brand').onclick=e=>{e.preventDefault();go('home');};
function tabHeading(title){return `<h1 class="tab-heading">${esc(title)}</h1>`;}
function header(title){return `<div class="pagehead"><h1>${esc(title)}</h1></div>`;}
function options(values,selected){
  if(values.includes('有效数值计数')&&!values.includes('非空计数'))values=[...values,'非空计数'];
  const stale=selected!=null&&selected!==''&&!values.includes(selected)?`<option value="${esc(selected)}" selected>[已失效] ${esc(selected)}</option>`:'';
  return stale+values.map(v=>`<option value="${esc(v)}" ${v===selected?'selected':''}>${esc(v)}</option>`).join('');
}
function empty(title,subtitle,actionHtml=''){return `<div class="panel empty"><h2>${esc(title)}</h2><p>${esc(subtitle)}</p>${actionHtml}</div>`;}
function grid(rows,columns,display=(row,key)=>fmt(row[key])){
  const head=columns.map(c=>`<th>${esc(c)}</th>`).join('');
  const body=rows.map(row=>{
    const cells=columns.map(c=>{
      const text=esc(display(row,c));
      return `<td class="${typeof row[c]==='number'?'num':''}" title="${text}">${text}</td>`;
    });
    return `<tr>${cells.join('')}</tr>`;
  });
  return `<div class="tablewrap"><table><thead><tr>${head}</tr></thead><tbody>${body.join('')}</tbody></table></div>`;
}
function csvCell(value){
  let text=String(value??'');
  if(typeof value==='string'){
    const leading=text.match(/^[\s\p{Cc}\p{Cf}]*/u)[0];
    const formulaPrefix=/^[=+@＝＋－＠-]/u.test(text.slice(leading.length));
    const signedNumber=/^[+-](?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?%?$/.test(text.trim());
    // Quoting protects CSV boundaries, and the tab keeps formula-like text literal in Excel.
    if(/[\p{Cc}\p{Cf}]/u.test(leading)||(formulaPrefix&&!signedNumber))text='\t'+text;
  }
  return '"'+text.replace(/"/g,'""')+'"';
}
function exportCSV(rows,columns,name){
  const records=[columns,...rows.map(row=>columns.map(column=>row[column]))];
  const text='\ufeff'+records.map(record=>record.map(csvCell).join(',')).join('\r\n');
  const url=URL.createObjectURL(new Blob([text],{type:'text/csv;charset=utf-8'}));
  const link=document.createElement('a');
  link.href=url;
  link.download=name;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function persistBasket(){try{localStorage.setItem('shujian-basket',JSON.stringify(state.basket));}catch{}$('#basketCount').textContent=state.basket.length;}
function catalogStamp(result){return JSON.stringify([result.tables.map(t=>[t.id,t.scanned_at,t.archived]),(result.files||[]).map(f=>[f.id,f.signature]),result.config?.folders||[result.config?.folder].filter(Boolean)]);}
function catalogStatus(result){
  state.status=result.status;
  $('#tableCount').textContent=activeTables().length;
  const syncEl=$('#syncStatus');
  syncEl.textContent=state.catalogPending?'新数据待加载':result.status.busy?'正在同步…':result.status.errors.length?`${result.status.errors.length} 个文件需检查`:'已同步 · '+(result.status.last_sync?.slice(11)||'本地数据');
  if(syncEl.dataset)syncEl.dataset.state=state.catalogPending?'pending':result.status.busy?'busy':result.status.errors.length?'error':'ok';
  $('#syncButton').disabled=result.status.busy;
  if(typeof renderCatalogUpdateNotice==='function')renderCatalogUpdateNotice();
}
function installCatalog(result){
  const stamp=catalogStamp(result),changed=stamp!==lastStamp;
  state.tables=result.tables;state.files=result.files||[];state.config=result.config;
  if(changed){state.cache.clear();state.catalogVersion=(state.catalogVersion||0)+1;}
  lastStamp=stamp;state.pendingCatalog=null;state.pendingCatalogPage=null;state.catalogPending=false;catalogStatus(result);
  return changed;
}
async function refreshCatalog({force=false}={}){
  const result=await api('catalog'),changed=catalogStamp(result)!==lastStamp;
  const protectedInput=!!$('#dialog')?.open||(state.page==='compare'&&typeof draft!=='undefined'&&!!draft.previewActive);
  const pendingOnPage=state.catalogPending&&state.pendingCatalogPage===state.page;
  if(changed&&lastStamp&&!force&&(pendingOnPage||protectedInput)){
    state.pendingCatalog=result;state.pendingCatalogPage=state.page;state.catalogPending=true;catalogStatus(result);return false;
  }
  if(!changed&&state.catalogPending){state.pendingCatalog=null;state.pendingCatalogPage=null;state.catalogPending=false;}
  return installCatalog(result);
}
function applyPendingCatalog(){
  if(!state.pendingCatalog)return Promise.resolve(false);
  if($('#dialog')?.open){toast('请先关闭当前弹窗，再加载新数据。');return Promise.resolve(false);}
  installCatalog(state.pendingCatalog);
  return go(state.page,{background:true}).then(()=>true);
}
function trackRequestedSync(){
  clearTimeout(syncProgressTimer);
  $('#syncButton').disabled=true;
  const syncEl=$('#syncStatus');syncEl.textContent='正在同步…';if(syncEl.dataset)syncEl.dataset.state='busy';
  syncProgressTimer=setTimeout(refreshSyncProgress,1000);
}
async function refreshSyncProgress(){
  syncProgressTimer=null;
  try{
    const changed=await refreshCatalog();
    if(changed)await go(state.page,{background:true});
    // Only a user-requested sync needs short-lived completion checks.
    if(state.status?.busy)syncProgressTimer=setTimeout(refreshSyncProgress,5000);
  }catch(e){
    $('#syncButton').disabled=false;
    const syncEl=$('#syncStatus');syncEl.textContent='同步状态获取失败，请重试';if(syncEl.dataset)syncEl.dataset.state='error';toast(e.message);
  }
}
function go(page,{background=false}={}){
  if(page==='raw'||page==='health')page='explore';
  if(page!=='search')state.lastNonSearchPage=page;
  if(page!=='saved')state.savedUndo=null;
  const moved=state.page!==page;state.page=page;location.hash=page;
  if(page==='search')history.replaceState({...history.state,quicklookQuery:state.query},'');
  $('#nav').querySelectorAll('button').forEach(b=>{const active=b.dataset.page===page;b.classList.toggle('active',active);if(active)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');});
  const rendering=render(),token=renderToken;
  return rendering.then(()=>{if(!background&&moved&&token===renderToken&&!$('#dialog')?.open){const main=$('#main');main.setAttribute('tabindex','-1');main.focus({preventScroll:true});}}).catch(e=>{if(token!==renderToken)return;console.error('页面加载失败',e);toast(e.message);$('#main').innerHTML=empty('页面暂时无法加载',e.message,'<button id="reloadPage">重新加载</button>');$('#reloadPage').onclick=()=>location.reload();});
}
function syncComparisonTableVisibility(){if(state.chartType==='table'){const details=$('.numeric-details');if(details)details.open=true;}}
async function render(){const token=++renderToken;dispose();const main=$('#main');if(state.page==='home')await home(token);else if(state.page==='explore')await dataPage(token);else if(state.page==='compare')await chartStudio(token);else if(state.page==='saved')saved();else if(state.page==='search')await search(token);else await home(token);if(token===renderToken){syncComparisonTableVisibility();if(typeof renderCatalogUpdateNotice==='function')renderCatalogUpdateNotice();}}
function metricScore(name){return (/销量|订单数|小订数|大定量|净大定|锁单|交付|销售额|金额|收入|当日退订/.test(name)?10:0)+(/率|占比|比例/.test(name)?3:0)-(/累计/.test(name)?2:0);}
function metricFields(t){return t.fields.filter(f=>f.type==='number'&&!/日期|时间|天数|年份|编码|序号|排名|小时/.test(f.name)).sort((a,b)=>metricScore(b.name)-metricScore(a.name));}
function chooseDimension(t){return t.fields.find(f=>/^(车型|版本|区域|门店|配置|地理区域)$/.test(f.name))?.name||t.fields.find(f=>/月份|日期|年月/.test(f.name)&&f.type!=='number')?.name||t.fields.find(f=>f.type==='text')?.name||t.fields[0]?.name;}
function recommend(){const candidates=activeTables().filter(t=>metricFields(t).length&&t.row_count>4&&t.fields.some(f=>f.type==='text'||f.type==='date'));const score=t=>metricScore(metricFields(t)[0].name)*3+(/^(车型|版本|区域|门店)$/.test(chooseDimension(t))?12:0)+(t.row_count>10?2:0)-(/说明|图表|预测/.test(t.sheet_name)?8:0)-t.issues.length*5;const seen=new Set();return candidates.sort((a,b)=>score(b)-score(a)).filter(t=>{const signature=t.file_path+'|'+t.table_name;if(seen.has(signature))return false;seen.add(signature);return true;}).slice(0,6);}
function aggregateRows(data,series,indexes){
  if(series.wide){
    if(!series.periods?.length)throw Error('请至少选择一个作为横轴的数值列');
    if(series.axisMode!=='category'){const error=periodSelectionError(series.periods,{minPeriods:1});if(error)throw Error(error);}
  }
  if(series.operation==='总体比例'&&(series.wide||!series.numerator||!series.denominator))throw Error('总体比例需要选择明细表中的分子和分母字段');
  const metadata=(typeof tableById==='function'?tableById(series.id)?.fields:null)||data.fields||[];
  const names=data.columns||Object.keys(data.rows[0]||{});
  const descriptive=name=>/备注|说明|注释|描述|note|remark|comment|description/i.test(name);
  const businessDimension=name=>/车型|车系|版本|区域|门店|配置|分类|类别|指标|项目|统计类型|渠道|部门|产品|省份|城市|品牌|model|store|region|category|version|channel|product|brand/i.test(name);
  const typedDimensions=metadata.filter(f=>typeof f==='object'&&f.type==='text'&&f.name!==series.metric).map(f=>f.name);
  const totalFields=[...new Set([series.dimension,series.vehicleField,series.filterField,...(series.seriesFields||[]),...(series.filters||[]).map(f=>f.field),...typedDimensions,...names.filter(businessDimension)].filter(f=>f&&!descriptive(f)&&!['__row_labels__','__row_index__'].includes(f)))];
  const matches=(row,field,value)=>!field||value===undefined||value===null||value===''||String(row[field]??'')===String(value);
  let candidates=data.rows;
  if(series.vehicleField&&series.vehicleValue!=null&&series.vehicleValue!==''){
    const value=String(series.vehicleValue);
    if(indexes){
      // One pass per grouping, using the original row numbers even after filtering.
      const key=JSON.stringify([series.vehicleField,series.seriesFields]);
      if(!indexes.has(key)){
        const groups=new Map();
        data.rows.forEach((row,i)=>{
          const name=seriesRowValue(row,series,i);
          if(!groups.has(name))groups.set(name,[]);
          groups.get(name).push(row);
        });
        indexes.set(key,groups);
      }
      candidates=indexes.get(key).get(value)||[];
    }else candidates=data.rows.filter((row,i)=>seriesRowValue(row,series,i)===value);
  }
  const rows=candidates.filter(r=>matches(r,series.filterField,series.filterValue)&&(series.filters||[]).every(f=>matches(r,f.field,f.value))&&(!series.excludeTotals||!totalFields.some(field=>isTotalLabel(r[field]))));
  const groups=new Map();
  const push=(key,value)=>{
    if(key===null||key===undefined||key==='')return;
    key=chartAxisKey(key,series);if(key===null||key===undefined||key==='')return;
    if(!groups.has(key))groups.set(key,[]);
    const n=series.operation==='非空计数'?(value==null||value===''?null:1):num(value);
    if(n!==null)groups.get(key).push(n);
  };
  if(series.operation==='总体比例'){
    const totals=new Map();
    rows.forEach(row=>{const key=chartAxisKey(row[series.dimension],series);if(key==null||key==='')return;if(!totals.has(key))totals.set(key,{numerator:0,denominator:0,count:0});const n=num(row[series.numerator]),d=num(row[series.denominator]);if(n===null||d===null)return;const group=totals.get(key);group.numerator+=n;group.denominator+=d;group.count++;});
    return new Map([...totals].map(([key,g])=>[key,g.count&&g.denominator!==0?g.numerator/g.denominator:null]));
  }
  if(series.wide)rows.forEach(r=>(series.periods||[]).forEach(c=>push(c,r[c])));
  else rows.forEach(r=>push(r[series.dimension],r[series.metric]));
  const result=new Map();
  groups.forEach((values,key)=>{
    let value=null;
    if(values.length){
      if(series.operation==='平均值')value=values.reduce((a,b)=>a+b,0)/values.length;
      else if(series.operation==='最新值')value=values[values.length-1];
      else if(series.operation==='最大值')value=values.reduce((a,b)=>Math.max(a,b),-Infinity);
      else if(series.operation==='最小值')value=values.reduce((a,b)=>Math.min(a,b),Infinity);
      else value=values.reduce((a,b)=>a+b,0);
    }
    if(['有效数值计数','非空计数'].includes(series.operation))value=values.length;
    result.set(key,value);
  });
  return result;
}
// The draft, main chart and suggestions share one short-lived calculation.
function createChartAggregator(){
  const tables=new WeakMap();
  return (data,series)=>{
    if(!tables.has(data))tables.set(data,{results:new Map(),indexes:new Map()});
    const {results,indexes}=tables.get(data);
    // Preview copies the input and may assign a different edit UID.
    const {uid,label,...spec}=series;
    const key=JSON.stringify(spec);
    if(!results.has(key))results.set(key,aggregateRows(data,series,indexes));
    return results.get(key);
  };
}
function overviewSeries(table, rows){
  const preferred=metricFields(table)[0]?.name;
  const mapping=inferChartMapping(table,rows,preferred);
  const settings={...mapping,metric:mapping.metrics[0]||mapping.periods[0],
    dimension:mapping.wide?chartDefaults(table).dimension:mapping.dimension,
    axisMode:'auto',axisOrder:'auto',excludeTotals:true,filters:[],autoOperation:true};
  const catalog=chartMetricCatalog(table,rows,settings);
  return unifiedChartSpecs(settings,table,catalog)[0];
}
async function home(token){
const tables=activeTables(),recommended=recommend();
if(!tables.length){
  $('#main').innerHTML=tabHeading('数据概览')+`<div class="panel empty empty-hero"><div class="empty-hero-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M12 16V4m0 0-4 4m4-4 4 4M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/></svg></div><h2>欢迎使用数据速查</h2><p>导入 Excel 文件或同步工作空间后，系统会自动识别表格区域、生成趋势概览并支持多维度图表对比。</p><button id="emptyImport" class="primary">导入 Excel 文件</button></div>`;
  $('#emptyImport')?.addEventListener('click',()=>$('#importButton').click());
  return;
}
const metrics=[
  ['数据文件',new Set(tables.map(t=>t.file_path)).size,'查看原始表格与文件','M3 4h4l2 2h8v10H3z','explore'],
  ['已识别区域',tables.length,'进入数据管理核对区域','M3 4h14v12H3zM3 8h14M8 8v8','explore'],
  ['可选参数',tables.reduce((n,t)=>n+t.fields.length,0),'打开工作台配置对比','M4 5h12M4 10h12M4 15h12M8 3v4M12 8v4M7 13v4','compare'],
  ['已导入行',tables.reduce((n,t)=>n+t.row_count,0),'包含明细、汇总和辅助区','M4 15V9m4 6V5m4 10v-4m4 4V3','explore'],
];
const cards=recommended.map((t,i)=>`<article class="card"><div class="cardtop"><h3>${esc(metricFields(t)[0].name)} · ${esc(chooseDimension(t))}</h3><span class="tag">${/日期|月份/.test(chooseDimension(t))?'趋势分析':'分类对比'}</span><p title="${esc(t.relative_path)}">${esc(t.file_name)} / ${esc(t.sheet_name)}</p></div><div class="mini-chart mini-chart-loading" id="mini${i}" aria-busy="true">${'<span class="chart-skeleton-bar"></span>'.repeat(5)}</div><div class="cardfoot"><span>${t.row_count} 行 · ${esc(t.range_ref)}</span><button class="link" data-recommend="${t.id}" disabled>打开分析 ↗</button></div></article>`).join('');
$('#main').innerHTML=tabHeading('数据概览')+`<div class="stats">${metrics.map(([label,value,sub,icon,target])=>`<button type="button" class="stat stat-card" data-stat-nav="${target}"><div class="stat-head"><span>${label}</span><svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icon}"/></svg></div><b>${fmt(value)}</b><span>${sub}</span></button>`).join('')}</div><div class="sectionhead"><div><h2>推荐分析</h2><p>根据字段类型生成起点，点击卡片即可调整指标与口径</p></div></div><div class="cards overview-cards">${cards}</div>`;
document.querySelectorAll('[data-stat-nav]').forEach(el=>el.onclick=()=>{
  if(el.dataset.statNav==='compare')state.openBuilder=true;
  go(el.dataset.statNav);
});
await Promise.all(recommended.map(async(t,i)=>{
  let data;
  try{data=await tableData(t.id);}catch{
    if(token===renderToken){const el=$('#mini'+i);el.classList.remove('mini-chart-loading');el.removeAttribute('aria-busy');el.innerHTML='<div class="mini-chart-error">暂时无法读取此图表</div>';}
    return;
  }
  if(token!==renderToken)return;
  const target=$('#mini'+i),card=target.closest('article'),button=card.querySelector('[data-recommend]');
  let series,points;
  try{
    series=overviewSeries(t,data.rows);
    points=aggregateRows(data,series);
  }catch(error){target.classList.remove('mini-chart-loading');target.removeAttribute('aria-busy');target.innerHTML=`<div class="mini-chart-error">${esc(error.message)}</div>`;return;}
  target.classList.remove('mini-chart-loading');target.removeAttribute('aria-busy');target.innerHTML='';
  const temporal=chartAxisIsTime(series,[...points.keys()]);
  card.querySelector('h3').textContent=series.label;
  card.querySelector('.tag').textContent=temporal?'趋势分析':'分类对比';
  button.disabled=false;
  const openAnalysis=()=>{
    loadChartDraftFromSeries(series);
    draft.previewActive=true;
    state.openBuilder=true;state.chartPreview=null;go('compare');
  };
  button.onclick=openAnalysis;
  const cardTop=card.querySelector('.cardtop');
  cardTop.classList.add('cardtop-clickable');
  cardTop.onclick=openAnalysis;
  const pct=typeof percentageSeries==='function'&&percentageSeries(series);
  const values=temporal?orderedTemporalKeys([points]).slice(-14).map(k=>[k,points.get(k)])
    :[...points].filter(([,v])=>v!==null).sort((a,b)=>b[1]-a[1]).slice(0,5).reverse();
  chart($('#mini'+i),{tooltip:{trigger:'axis',confine:true,axisPointer:{type:temporal?'line':'shadow'},valueFormatter:v=>typeof chartValue==='function'?chartValue(v,pct):fmt(v)},grid:{left:12,right:22,top:18,bottom:18,containLabel:true},
    xAxis:{type:temporal?'category':'value',data:temporal?values.map(v=>v[0]):undefined,splitLine:{lineStyle:{color:chartGrid,type:'dashed'}},axisLabel:temporal?{fontSize:11,hideOverlap:true}:{fontSize:11,formatter:v=>typeof compactAxisValue==='function'?compactAxisValue(v,pct):fmt(v)}},
    yAxis:{type:temporal?'value':'category',data:temporal?undefined:values.map(v=>v[0]),splitLine:{lineStyle:{color:chartGrid,type:'dashed'}},axisTick:{show:false},axisLine:{show:false},axisLabel:temporal?{fontSize:11,formatter:v=>typeof compactAxisValue==='function'?compactAxisValue(v,pct):fmt(v)}:{width:90,overflow:'truncate',fontSize:11}},
    series:[{type:temporal?'line':'bar',data:values.map(v=>v[1]),barMaxWidth:16,connectNulls:false,symbolSize:5,itemStyle:{borderRadius:temporal?0:[0,5,5,0],color:colors[0]},...(temporal?{lineStyle:{width:2},areaStyle:{color:new echarts.graphic.LinearGradient(0,0,0,1,[{offset:0,color:'rgba(40,89,245,.18)'},{offset:1,color:'rgba(40,89,245,0)'}])}}:{})}]});
}));}
function bindTableActions(){document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>tableById(b.dataset.view)?.archived?viewTable(b.dataset.view):openOriginal(b.dataset.view));document.querySelectorAll('[data-add]').forEach(b=>b.onclick=()=>configureChart(b.dataset.add,b.dataset.metric));}
function bindRegionRows(root,table,data,{initialPreview=false}={}){
  const fields=table.fields.map(f=>f.name);
  const input=root.querySelector('[data-row-filter]'),out=root.querySelector('[data-row-results]');
  let shown=data.rows;
  function update(){
    const words=input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    shown=words.length?data.rows.filter(row=>words.every(word=>fields.some(field=>
      String(row[field]??'').toLowerCase().includes(word)))):data.rows;
    out.innerHTML=initialPreview||words.length?
      `<p class="meta">匹配 ${shown.length} 行，预览前 200 行。</p>`+grid(shown.slice(0,200),['_source_row',...fields]):'';
  }
  input.oninput=update;
  root.querySelector('[data-row-export]').onclick=()=>exportCSV(shown,fields,table.table_name+'.csv');
  update();
}
async function viewTable(id){
  const table=tableById(id),data=await tableData(id),root=$('#dialogBody');
  const fields=table.fields.map(f=>f.name);
  root.innerHTML=`<h2 id="dialogTitle">${esc(table.table_name)}</h2><p class="meta">${esc(table.relative_path)} / ${esc(table.sheet_name)} / ${esc(table.range_ref)}</p>
    <div class="toolbar"><input data-row-filter type="search" aria-label="筛选当前区域" placeholder="筛选当前区域"><button data-row-export>导出 CSV</button></div>
    <div class="toolbar"><select id="addMetric" aria-label="选择字段">${options(fields,metricFields(table)[0]?.name)}</select><button id="addTableMetric">配置图表 →</button></div><div data-row-results></div>`;
  bindRegionRows(root,table,data,{initialPreview:true});
  $('#addTableMetric').onclick=()=>configureChart(id,$('#addMetric').value);
  if(!$('#dialog').open)$('#dialog').showModal();
}
async function rawDialog(id){
const t=tableById(id);
$('#dialogBody').innerHTML=`<div class="eyebrow">RECOGNITION / 识别修正</div><h2 id="dialogTitle">调整识别规则</h2><p class="meta">${esc(t.file_name)} / ${esc(t.sheet_name)}</p><button id="correctionSource">在数据管理中核对原表</button><div class="formgrid"><label>数据区域（第一行为表头）<input id="correctRange" value="${esc(t.range_ref)}"></label><label>表名<input id="correctName" value="${esc(t.table_name)}"></label><button class="primary" id="correctSave">保存识别规则并重新读取</button><p class="meta">规则单独保存，不修改原文件。离开弹窗前请先保存修改。</p></div>`;
$('#correctionSource').onclick=()=>openOriginal(id);
if(!$('#dialog').open)$('#dialog').showModal();
$('#correctSave').onclick=async()=>{try{$('#correctSave').disabled=true;await api('recognition',{id,range:$('#correctRange').value.trim().toUpperCase(),name:$('#correctName').value});$('#dialog').close();await refreshCatalog({force:true});go(state.page,{background:true});toast('规则已保存，原文件未修改');}catch(e){toast(e.message);}finally{if($('#correctSave'))$('#correctSave').disabled=false;}};
}
async function renderChartCanvas(token){
  if(state.chartType==='horizontal'){state.chartType='bar';state.axisSwapped=true;}
  $('#main').innerHTML=tabHeading('图表展示')+`<div class="studio-layout"><div class="studio-canvas-column"><section><div class="panel" id="chartCanvasPanel" data-stage="applied"><div class="chart-section-heading"><h2>图表画布</h2><span id="chartStage" class="preview-status stage-pill" role="status" data-stage="applied"></span></div><div class="charttools"><label>图表 <select id="chartType">${options(['auto','bar','line','facet','table'],state.chartType)}</select></label><label>显示 <select id="chartLimit">${options(['10','20','50','100','全部'],String(state.limit))}</select></label><button id="swapAxes">${state.axisSwapped?'恢复默认方向':'切换 X / Y'}</button><button id="saveView">☆ 保存分析</button><button id="png">导出图表</button></div><div id="chartMetaBadges" class="chart-meta-badges"></div><p id="recommendNote" class="meta recommend-note" role="status"></p><div id="facetControls" class="charttools" aria-label="分面图分页" style="display:none"></div><div id="compareChart" class="compare-chart"></div></div><details class="numeric-details"><summary>查看数值明细、差值与导出</summary><div class="panel"><div class="sectionhead" style="margin-top:0"><h2>数值对比</h2><button id="exportCompare">导出 CSV</button></div><label class="meta"><input id="baseline" type="checkbox" ${state.baseline?'checked':''}> 口径与单位相同，计算相对第一组的差值和变化率</label><div id="compareGrid" style="margin-top:16px"></div><p class="meta">基准为 0 或缺失时，变化率留空。不同时间粒度不计算组间差值。</p></div></details></section></div></div>`;
  const chartNames={auto:'推荐默认',bar:'分组柱状',line:'趋势折线',facet:'独立分面',table:'仅表格'};
  Array.from($('#chartType').options).forEach(o=>o.textContent=chartNames[o.value]);
  const ids=new Set((state.chartPreview||state.basket).map(s=>s.id));
  await Promise.allSettled([...ids].map(tableData));
  if(token!==renderToken)return;
  $('#chartType').onchange=e=>{state.chartType=e.target.value;drawComparison();syncComparisonTableVisibility();};
  $('#chartLimit').onchange=e=>{state.limit=e.target.value;drawComparison();};
  $('#baseline').onchange=e=>{state.baseline=e.target.checked;drawComparison();};
  $('#saveView').onclick=()=>state.chartPreview?toast('请先应用草稿，再保存分析'):state.basket.length?saveView():toast('请先生成图表');
  $('#png').onclick=()=>{const c=state.charts.find(c=>c.getDom()?.id==='compareChart');if(!c)return toast('当前没有图表');const a=document.createElement('a');a.download='数据速查-对比分析.png';a.href=c.getDataURL({pixelRatio:2,backgroundColor:'#fff'});a.click();};
  drawComparison();
}
function drawComparison(aggregate=createChartAggregator()){
  state.charts=state.charts.filter(c=>{if(c.getDom()?.id==='compareChart'){c.dispose();return false;}return true;});
  const entries=[],errors=[];
  (state.chartPreview||state.basket).forEach((s,i)=>{
    try{
      if(!tableById(s.id)||!state.cache.has(s.id))throw Error('来源不可用，请重新选择数据区域');
      const values=aggregate(state.cache.get(s.id),s),label=`${i+1}. ${s.label||s.businessMetric||s.metric}`;
      if(s.axisMode!=='category'&&chartAxisIsTime(s,[...values.keys()])&&temporalAxisSignature([...values.keys()]).startsWith('mixed:')){
        const axes=new Map();values.forEach((value,key)=>{const signature=temporalAxisSignature([key]);if(!axes.has(signature))axes.set(signature,new Map());axes.get(signature).set(key,value);});
        axes.forEach((part,signature)=>{const [,grain,scope]=signature.split(':');const detail=grain?periodGrainLabel(grain)+({absolute:' · 含年份',cyclic:' · 无年份',relative:' · 相对序号'}[scope]||''):'非时间标签';entries.push({series:s,values:part,label:label+' / '+detail});});
      }else entries.push({series:s,values,label});
    }
    catch(error){errors.push(`第 ${i+1} 组：${error.message}`);}
  });
  const valid=entries.map(e=>e.series),groups=entries.map(e=>e.values),labels=entries.map(e=>e.label);
  const temporalFlags=valid.map((s,i)=>chartAxisIsTime(s,[...groups[i].keys()]));
  const signatures=groups.map((g,i)=>g.size?(temporalFlags[i]?temporalAxisSignature([...g.keys()]):'category'):'empty');
  const temporal=valid.length>0&&temporalFlags.every(Boolean);
  const usedSignatures=signatures.filter(s=>s!=='empty');
  const incompatibleTime=temporalFlags.some(Boolean)&&(new Set(usedSignatures).size>1||usedSignatures.some(s=>s.startsWith('mixed:'))||temporalFlags.some(t=>!t));
  const categoryIndexes=valid.map((_,i)=>i).filter(i=>!temporalFlags[i]&&groups[i].size);
  const incompatibleCategory=categoryIndexes.some((left,index)=>categoryIndexes.slice(index+1).some(right=>!categoryAxesCompatible(valid[left],groups[left].keys(),valid[right],groups[right].keys())));
  const incompatibleAxes=incompatibleTime||incompatibleCategory;
  const metricKey=s=>(s.businessMetric||s.metric)+'|'+s.operation;
  const orderKeys=(keys,values,s,time)=>{
    const order=s?.axisOrder||'auto';
    if(order==='value')return [...keys].sort((a,b)=>(values?.get(b)??-Infinity)-(values?.get(a)??-Infinity));
    if(order==='time'||order==='auto'&&time)return orderedTemporalKeys([new Map(keys.map(k=>[k,values?.get(k)]))],order==='time');
    return keys;
  };
  const ownKeys=groups.map((g,i)=>orderKeys([...g.keys()],g,valid[i],temporalFlags[i]));
  const keys=incompatibleAxes?[]:orderKeys([...new Set(groups.flatMap(g=>[...g.keys()]))],groups[0],valid[0],temporal);
  const limitKeys=(values,time,s)=>state.limit==='全部'?values:time&&['auto','time'].includes(s?.axisOrder||'auto')?values.slice(-Number(state.limit)):values.slice(0,Number(state.limit));
  const shown=limitKeys(keys,temporal,valid[0]),ownShown=ownKeys.map((values,i)=>limitKeys(values,temporalFlags[i],valid[i]));
  const type=state.chartType==='table'?'table':incompatibleAxes?'facet':state.chartType==='auto'?(new Set(valid.map(metricKey)).size>1?'facet':temporal?'line':'bar'):state.chartType;
  const swapped=!!state.axisSwapped;
  const facetSize=6,facetPages=Math.max(1,Math.ceil(groups.length/facetSize));
  const facetSignature=JSON.stringify([type,labels]);
  if(state.facetSignature!==facetSignature){state.facetPage=0;state.facetSignature=facetSignature;}
  state.facetPage=Math.max(0,Math.min(Number(state.facetPage)||0,facetPages-1));
  const drawIndexes=groups.map((_,i)=>i).filter(i=>type!=='facet'||Math.floor(i/facetSize)===state.facetPage);
  const displayCount=type==='table'?(incompatibleAxes?groups.reduce((n,g)=>n+g.size,0):keys.length):type==='facet'?drawIndexes.reduce((n,i)=>n+ownShown[i].length,0):shown.length;
  const paging=type==='facet'&&facetPages>1;
  $('#facetControls').style.display=paging?'flex':'none';
  if(paging){
    $('#facetControls').innerHTML=`<button type="button" id="facetPrevious" ${state.facetPage===0?'disabled':''}>上一页</button><span class="meta" role="status">分面 ${state.facetPage*facetSize+1}–${Math.min((state.facetPage+1)*facetSize,groups.length)} / ${groups.length} · 第 ${state.facetPage+1} / ${facetPages} 页</span><button type="button" id="facetNext" ${state.facetPage===facetPages-1?'disabled':''}>下一页</button><span class="meta">图表导出为当前页；CSV 包含全部系列</span>`;
    $('#facetPrevious').onclick=()=>{state.facetPage--;drawComparison();};
    $('#facetNext').onclick=()=>{state.facetPage++;drawComparison();};
  }
  const orderMismatch=type!=='facet'&&new Set(valid.map(s=>s.axisOrder||'auto')).size>1;
  const axisReason=temporalFlags.some(Boolean)&&temporalFlags.some(value=>!value)?'时间与分类横轴不同':incompatibleTime?'时间粒度或年份口径不同':'分类横轴的维度不同，或无法确认类别含义一致';
  $('#recommendNote').textContent=(state.chartPreview?'草稿预览 · 尚未应用。':'已应用 · ')+(type==='table'?(incompatibleAxes?axisReason+'，按系列分别展示。':''):incompatibleAxes?axisReason+'，已强制独立分面；各组使用自己的横轴，不计算组间差值。':temporal?'推荐趋势折线；同粒度时间自动对齐，缺失值保留断点。':'推荐分类柱状图，多系列并排显示。')+` 共 ${valid.length} 条系列，${type==='table'?'表中':paging?'本页':'图中'}显示 ${displayCount} 个数据项。${swapped&&type!=='table'?' 已交换 X / Y 轴。':''}`+(type!=='table'&&valid.length>20?' 系列较多，可用图例筛选或切换分面查看；已保留全部选择。':'')+(orderMismatch?' 共用横轴按第一组的排序设置。':'')+(errors.length?' 未绘制：'+errors.join('；'):'');
  const stage=state.chartPreview?'preview':'applied';
  const canvasPanel=$('#chartCanvasPanel');if(canvasPanel?.dataset)canvasPanel.dataset.stage=stage;
  const stageEl=$('#chartStage');if(stageEl?.dataset)stageEl.dataset.stage=stage;
  const metaBadges=$('#chartMetaBadges');
  if(metaBadges&&'innerHTML'in metaBadges){
    const typeText=type==='table'?'仅表格':type==='facet'?'独立分面':type==='line'?'趋势折线':'分组柱状';
    metaBadges.innerHTML=[`<span class="chart-badge">${typeText}</span>`,`<span class="chart-badge">${valid.length} 条系列</span>`,`<span class="chart-badge">${displayCount} 个数据项</span>`,...(swapped&&type!=='table'?['<span class="chart-badge">已交换 X/Y</span>']:[])].join('');
  }
  $('.numeric-details')?.classList?.toggle?.('table-only-active',type==='table');
  const rows=incompatibleAxes?groups.flatMap((g,i)=>ownKeys[i].map(k=>({'系列':labels[i],'对比项':k,'数值':g.get(k)??null}))):keys.map(k=>{const row={'对比项':k};groups.forEach((g,i)=>row[labels[i]]=g.get(k)??null);if(state.baseline&&groups.length>1){const base=groups[0].get(k);groups.slice(1).forEach((g,j)=>{const value=g.get(k);row[labels[j+1]+' 差值']=value==null||base==null?null:value-base;row[labels[j+1]+' 变化率%']=value==null||base==null||base===0?null:(value-base)/base*100;});}return row;});
  const percentColumns=new Set(),pointColumns=new Set();
  valid.forEach((s,i)=>{
    if(!percentageSeries(s))return;
    percentColumns.add(labels[i]);
    if(i&&percentageSeries(valid[0]))pointColumns.add(labels[i]+' 差值');
  });
  const displayValue=(row,key)=>{
    const value=row[key];
    if(value==null)return '—';
    if(incompatibleAxes?key==='数值'&&percentColumns.has(row['系列']):percentColumns.has(key))return chartValue(value,true);
    if(pointColumns.has(key))return fmt(value*100)+' 个百分点';
    if(state.baseline&&key.endsWith(' 变化率%')&&typeof value==='number'&&!labels.includes(key))return fmt(value)+'%';
    return fmt(value);
  };
  $('#baseline').disabled=incompatibleAxes;
  $('#swapAxes').disabled=$('#png').disabled=type==='table'||!displayCount;
  $('#chartLimit').disabled=type==='table';
  $('#compareGrid').innerHTML=rows.length?grid(rows.slice(0,300),Object.keys(rows[0]),displayValue)+(rows.length>300?`<p class="meta">预览前 300 / ${rows.length} 行；导出 CSV 包含全部行和系列。</p>`:''):'<div class="empty">没有匹配的数据，请调整筛选或维度。</div>';
  $('#exportCompare').onclick=()=>exportCSV(rows,rows.length?Object.keys(rows[0]):['对比项'],'数据速查-数据对比.csv');
  $('#compareChart').style.display=type==='table'?'none':'block';
  if(type==='table'||!displayCount){$('#compareChart').innerHTML=type==='table'?'':'<div class="empty">'+(errors.length?'部分图表参数需要修正，请查看上方提示。':'选择当前表格与参数，在此预览图表。')+'</div>';return;}
  $('#compareChart').innerHTML='';
  const categoryAxis={type:'category',data:shown,axisLabel:{hideOverlap:true,width:110,overflow:'truncate'},inverse:swapped};
  const valueAxis={type:'value',splitLine:{lineStyle:{color:chartGrid,type:'dashed'}}};
  const series=drawIndexes.map(i=>{const g=groups[i],seriesKeys=type==='facet'?ownShown[i]:shown;return {name:labels[i],type:type==='line'||type==='facet'&&temporalFlags[i]?'line':'bar',data:swapped?seriesKeys.map(k=>[g.get(k)??null,k]):seriesKeys.map(k=>g.get(k)??null),connectNulls:false,barMaxWidth:26,symbolSize:6,lineStyle:{width:2,type:['solid','dashed','dotted'][i%3]},symbol:['circle','rect','triangle','diamond'][i%4]};});
  $('#compareChart').setAttribute?.('aria-label','本页图表系列：'+drawIndexes.map(i=>labels[i]).join('；')+'。全部系列的数值明细可在下方展开查看。');
  let option={tooltip:{trigger:'axis',confine:true,axisPointer:{type:type==='line'?'line':'shadow'}},legend:{type:'scroll',top:0,textStyle:{fontSize:11},tooltip:{show:true},formatter:name=>name.length>36?name.slice(0,18)+'…'+name.slice(-16):name},grid:{left:20,right:24,top:50,bottom:38,containLabel:true},xAxis:swapped?valueAxis:categoryAxis,yAxis:swapped?categoryAxis:valueAxis,series};
  if(type==='facet'){
    const height=230;$('#compareChart').style.height=Math.max(450,drawIndexes.length*height)+'px';option.legend.show=false;
    option.grid=drawIndexes.map((_,pageIndex)=>({left:70,right:25,top:pageIndex*height+35,height:150}));
    option.xAxis=drawIndexes.map((i,pageIndex)=>({...structuredClone(swapped?valueAxis:{...categoryAxis,data:ownShown[i]}),gridIndex:pageIndex}));
    option.yAxis=drawIndexes.map((i,pageIndex)=>({...structuredClone(swapped?{...categoryAxis,data:ownShown[i]}:valueAxis),gridIndex:pageIndex}));
    option.title=drawIndexes.map((i,pageIndex)=>({text:labels[i],left:20,top:pageIndex*height+5,textStyle:{fontSize:12,color:colors[i%colors.length]}}));
    option.series.forEach((s,pageIndex)=>{s.xAxisIndex=pageIndex;s.yAxisIndex=pageIndex;s.itemStyle={color:colors[drawIndexes[pageIndex]%colors.length]};});
  }else {
    $('#compareChart').style.height='clamp(460px, 62vh, 760px)';
    if(shown.length>30){
      const axis=swapped?{yAxisIndex:0,orient:'vertical',right:2}:{xAxisIndex:0,bottom:0};
      option.dataZoom=[{type:'slider',start:0,end:100,filterMode:'none',...axis}];
      if(swapped)option.grid.right=65;else option.grid.bottom=70;
    }
  }
  const allPercent=valid.length>0&&valid.every(percentageSeries);
  if(type==='facet'){(swapped?option.xAxis:option.yAxis).forEach((axis,i)=>axis.axisLabel={...(axis.axisLabel||{}),formatter:v=>compactAxisValue(v,percentageSeries(valid[drawIndexes[i]]))});}
  else {const axis=swapped?option.xAxis:option.yAxis;axis.axisLabel={...(axis.axisLabel||{}),formatter:v=>compactAxisValue(v,allPercent)};}
  option.series.forEach((s,i)=>s.tooltip={valueFormatter:v=>chartValue(Array.isArray(v)?v[0]:v,percentageSeries(valid[drawIndexes[i]]))});
  chart($('#compareChart'),option);
}
function validSeries(s){
  return s&&typeof s.id==='string'&&['filters','seriesFields','periods'].every(k=>s[k]==null||Array.isArray(s[k]));
}
function storedList(key,valid){
  try{
    const list=JSON.parse(localStorage.getItem(key)||'[]');
    return Array.isArray(list)?list.filter(valid):[];
  }catch{return [];}
}
function views(){
  return storedList('shujian-views',v=>v&&Array.isArray(v.basket)&&v.basket.every(validSeries));
}
function saveView(){$('#dialogBody').innerHTML='<div class="eyebrow">SAVE ANALYSIS</div><h2 id="dialogTitle">保存这组对比</h2><form id="saveViewForm" class="formgrid"><label>分析名称<input id="viewName" placeholder="例如：M8 与 M9 锁单对比" required></label><button type="submit" class="primary" id="confirmSave">保存</button></form>';$('#dialog').showModal();$('#viewName').focus();$('#saveViewForm').onsubmit=event=>{event.preventDefault();const name=$('#viewName').value.trim();if(!name)return toast('请输入分析名称');const all=views();all.push({name,basket:structuredClone(state.basket),type:state.chartType,axisSwapped:state.axisSwapped,limit:state.limit,baseline:state.baseline,date:new Date().toLocaleDateString('zh-CN')});try{localStorage.setItem('shujian-views',JSON.stringify(all));$('#dialog').close();toast('已保存。同步数据后再次打开会使用最新数据。');}catch{toast('浏览器存储不可用，请导出分析数据');}};}
function renameView(index){
  const all=views(),item=all[index];if(!item)return;
  $('#dialogBody').innerHTML=`<div class="eyebrow">RENAME ANALYSIS</div><h2 id="dialogTitle">重命名分析</h2><form id="renameViewForm" class="formgrid"><label>分析名称<input id="renameViewInput" value="${esc(item.name)}" required></label><button type="submit" class="primary">保存名称</button></form>`;
  $('#dialog').showModal();$('#renameViewInput').focus();$('#renameViewInput').select();
  $('#renameViewForm').onsubmit=event=>{
    event.preventDefault();
    const name=$('#renameViewInput').value.trim();if(!name)return toast('请输入分析名称');
    item.name=name;
    try{localStorage.setItem('shujian-views',JSON.stringify(all));$('#dialog').close();saved();toast('已更新分析名称');}catch{toast('浏览器存储不可用');}
  };
}
function saved(){
  const chartNames={auto:'推荐默认',bar:'分组柱状',line:'趋势折线',facet:'独立分面',table:'仅表格'};
  const all=views();
  const undoBanner=state.savedUndo?`<div class="undo-banner" role="status"><span>已移除「${esc(state.savedUndo.item.name)}」</span><button type="button" id="undoSavedDelete">撤销移除</button></div>`:'';
  $('#main').innerHTML=tabHeading('收藏的分析')+undoBanner+(all.length?`<div class="cards">${all.map((v,i)=>`<article class="card saved-card"><div class="saved-card-head"><span class="tag">${v.basket.length} 个系列</span><span class="tag">${esc(chartNames[v.type||'auto']||'推荐默认')}</span></div><h3>${esc(v.name)}</h3><p>${esc(v.date)} · ${esc(v.basket.map(s=>s.businessMetric||s.metric).join(' / '))}</p><div class="saved-card-actions"><button class="primary" data-openview="${i}">打开分析 →</button><button data-renameview="${i}">重命名</button><button data-deleteview="${i}">移除收藏</button></div></article>`).join('')}</div>`:empty('还没有收藏的分析','在对比分析中选择「保存分析」，下次即可直接打开。'));
  $('#undoSavedDelete')?.addEventListener?.('click',()=>{
    const entry=state.savedUndo;if(!entry)return;
    const list=views();list.splice(Math.min(entry.index,list.length),0,entry.item);
    try{localStorage.setItem('shujian-views',JSON.stringify(list));state.savedUndo=null;saved();toast('已恢复收藏的分析');}catch{toast('恢复失败');}
  });
  document.querySelectorAll('[data-openview]').forEach(b=>b.onclick=()=>{
    const v=all[Number(b.dataset.openview)];state.basket=normalizeSeriesIds(structuredClone(v.basket));state.chartType=v.type||'auto';state.axisSwapped=!!v.axisSwapped;state.limit=v.limit??'全部';state.baseline=!!v.baseline;state.chartPreview=null;state.chartUndo=null;state.openBuilder=false;state.builderOpen=false;state.seriesManagerOpen=false;state.savedUndo=null;
    const first=state.basket[0];
    if(typeof loadChartDraftFromSeries==='function')loadChartDraftFromSeries(first);
    else if(typeof resetChartDraft==='function')resetChartDraft(first?.id||'',first?.metric||'');
    if(typeof draft!=='undefined'){draft.previewActive=false;delete draft.editUid;}
    persistBasket();go('compare');
  });
  document.querySelectorAll('[data-renameview]').forEach(b=>b.onclick=()=>renameView(Number(b.dataset.renameview)));
  document.querySelectorAll('[data-deleteview]').forEach(b=>b.onclick=()=>{
    if(b.dataset.armed!=='true'){
      b.dataset.armed='true';b.textContent='确认移除？';b.classList.add('danger-confirm');
      setTimeout(()=>{if(b.isConnected){delete b.dataset.armed;b.textContent='移除收藏';b.classList.remove('danger-confirm');}},4000);
      return;
    }
    const index=Number(b.dataset.deleteview);
    const removed=all[index];
    if(!removed)return;
    try{
      localStorage.setItem('shujian-views',JSON.stringify(all.filter((_,i)=>i!==index)));
    }catch{
      toast('移除失败，浏览器存储不可用');
      return;
    }
    state.savedUndo={item:removed,index};
    saved();
  });
}
async function search(token){
  const query=state.query;
  $('#main').innerHTML=header('全局搜索')+'<div class="loading">正在搜索已导入数据…</div>';
  const result=await api('search?q='+encodeURIComponent(query));
  if(token!==renderToken)return;

  const hits=result.hits.slice(0,60);
  const summary=[`找到 ${result.found_count??result.hits.length} 个相关数据区域。`];
  if(result.results_truncated||result.hits.length>hits.length){
    summary.push(`当前显示前 ${hits.length} 个。`);
  }
  if(result.content_truncated)summary.push('已达到单元格检索上限，可能还有匹配项。');
  if(hits.length)summary.push('每表展示最多 3 条示例。');

  const terms=[...new Set(query.toLowerCase().split(/\s+/).filter(Boolean))].sort((a,b)=>b.length-a.length);
  const pattern=terms.length?new RegExp('('+terms.map(t=>t.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')).join('|')+')','gi'):null;
  const highlight=value=>{
    const text=String(value??'');
    if(!pattern)return esc(text);
    let out='',last=0;
    for(const match of text.matchAll(pattern)){
      out+=esc(text.slice(last,match.index))+'<mark class="search-hl">'+esc(match[0])+'</mark>';
      last=match.index+match[0].length;
    }
    return out+esc(text.slice(last));
  };
  const matches=value=>terms.some(term=>String(value??'').toLowerCase().includes(term));
  const cards=hits.map(({table,rows})=>{
    const id=esc(table.id);
    const fields=table.fields.filter(field=>terms.some(term=>field.name.toLowerCase().includes(term))).slice(0,8);
    const chips=fields.map(field=>`<button class="fieldchip" data-add="${id}" data-metric="${esc(field.name)}">${highlight(field.name)} ＋</button>`).join('');
    const examples=rows.map(row=>{
      const cells=Object.entries(row).filter(([key])=>!key.startsWith('_'));
      const matchedValues=[],matchedFields=[],rest=[];
      for(const cell of cells){
        const [key,value]=cell;
        (matches(value)?matchedValues:matches(key)?matchedFields:rest).push(cell);
      }
      const values=[...matchedValues,...matchedFields,...rest].slice(0,8).map(([key,value])=>{
        const text=typeof value==='number'&&matches(value)?String(value):fmt(value);
        return `${highlight(key)} <b>${highlight(text)}</b>`;
      }).join(' · ');
      return `<div class="resultrow"><span class="tag">行 ${esc(row._source_row)}</span> ${values}</div>`;
    }).join('');
    return `<article class="panel"><div class="sectionhead" style="margin:0 0 12px"><div><h3>${highlight(table.table_name)}</h3><p>${highlight(table.relative_path)} / ${highlight(table.sheet_name)} / ${esc(table.range_ref)}</p></div><button data-view="${id}">浏览数据 →</button></div><p class="meta">${chips}</p>${examples}</article>`;
  }).join('');
  const noResults=result.content_truncated?'已检索范围内没有匹配数据':'没有找到匹配数据';
  $('#main').innerHTML=header('全局搜索')+`<p class="search-summary" role="status"><span class="search-query-pill">关键词：${esc(query)}</span><span>${esc(summary.join(''))}</span></p>`+
    (hits.length?`<div class="results">${cards}</div>`:empty(noResults,''));
  bindTableActions();
}
$('#startCompare').onclick=()=>{
  const builder=state.page==='compare'?$('#studioBuilderShell'):null;
  if(builder){builder.open=true;return;}
  state.openBuilder=true;
  go('compare');
};
$('#nav').onclick=e=>{const b=e.target.closest('[data-page]');if(b)go(b.dataset.page);};$('#syncButton').onclick=async()=>{try{$('#syncButton').disabled=true;await api('sync',{});toast('正在更新已导入数据');trackRequestedSync();}catch(e){$('#syncButton').disabled=false;toast(e.message);}};$('#search').oninput=e=>{clearTimeout(searchTimer);state.query=e.target.value.trim();searchTimer=setTimeout(()=>{if(state.query)go('search',{background:true});else go(state.lastNonSearchPage||'home',{background:true});},450);};document.addEventListener('keydown',e=>{if(e.key==='/'&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&!e.isComposing&&!document.activeElement.isContentEditable&&!['INPUT','TEXTAREA','SELECT'].includes(document.activeElement.tagName)){e.preventDefault();$('#search').focus();}});
// Stylesheets or images refused by the browser are reported to the service log.
window.addEventListener('load',()=>{
  // Gateway paths contain a session key. Only send names of bundled assets.
  const reportNames=(nodes,attr,allowed)=>[...new Set(nodes.map(node=>{
    const name=(node.getAttribute(attr)||'').split(/[?#]/,1)[0].split('/').pop();
    return allowed.includes(name)?name:'other';
  }))];
  const brokenStyles=[...document.querySelectorAll('link[rel="stylesheet"]')].filter(link=>{
    try{return !link.sheet||!link.sheet.cssRules.length;}catch{return false;}
  });
  const brokenImages=[...document.images].filter(image=>image.complete&&!image.naturalWidth);
  if(!brokenStyles.length&&!brokenImages.length)return;
  const stylesheets=reportNames(brokenStyles,'href',['style.css','studio.css','ux.css','motion.css','import.css']);
  const images=reportNames(brokenImages,'src',['favicon.svg']);
  fetch(apiUrl('client-diagnostics'),{
    method:'POST',referrerPolicy:'no-referrer',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({stylesheets,images,embedded:!!window.frameElement})
  }).catch(()=>{});
});
window.addEventListener('DOMContentLoaded',async()=>{
  async function loadCatalog(){
    try{await refreshCatalog();}catch(error){
      const syncEl=$('#syncStatus');syncEl.textContent='数据服务未连接';if(syncEl.dataset)syncEl.dataset.state='error';
      $('#main').innerHTML=empty('数据服务未连接',error.message,'<button id="retryCatalog">重新连接</button>');
      $('#retryCatalog').onclick=async event=>{
        event.currentTarget.disabled=true;
        syncEl.textContent='正在连接数据仓库';if(syncEl.dataset)syncEl.dataset.state='busy';
        await loadCatalog();
      };
      return;
    }
    state.basket=storedList('shujian-basket',validSeries);
    $('#basketCount').textContent=state.basket.length;
    const page=location.hash.slice(1);
    if(page==='search'&&history.state?.quicklookQuery){
      state.query=$('#search').value=history.state.quicklookQuery;
      go('search');
    }else go(['home','raw','explore','compare','saved','health'].includes(page)?page:'home');
    const frame=window.frameElement;
    async function checkVisibleCatalog(){
      if(pollBusy||document.hidden||frame?.hidden)return;
      pollBusy=true;
      try{
        if(await refreshCatalog())go(state.page,{background:true});
      }catch{
        const syncEl=$('#syncStatus');syncEl.textContent='连接中断，请检查数据速查服务';if(syncEl.dataset)syncEl.dataset.state='error';
      }finally{pollBusy=false;}
    }
    if(frame)new MutationObserver(checkVisibleCatalog).observe(frame,{attributes:true,attributeFilter:['hidden']});
    document.addEventListener('visibilitychange',checkVisibleCatalog);
    setInterval(checkVisibleCatalog,AUTO_REFRESH_INTERVAL);
  }
  await loadCatalog();
});
