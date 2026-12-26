"use strict";
const $ = id => document.getElementById(id);
const DB = JSON.parse($("snapshot").textContent);
$("snapshot").remove();
const phases=DB.phases;
const hour=3600000, day=24*hour;
const names={fit24:"R03 · 2024 训练", validation24:"R03 · 2024 验证", holdout24:"R03 · 2024 最终检验",forward26:"R03 · 2026 时间外推",fit02:"R02 · 原训练",validation02:"R02 · 原验证",holdout02:"R02 · 原保留期"};
const cName={all:"计划窗口",active:"有成交且已结算",idle:"双方均无成交",blocked:"未能按期平仓",training:"训练不足",missing:"回放缺失"};
const glyph={active:"✓",idle:"·",blocked:"╱",training:"—",missing:"!"};
const action={o:"模拟开仓",c:"模拟平仓",f:"空仓",h:"保持原仓",e:"入场量超限",x:"退出量超限",l:"不足整张",z:"信号小时无量"};
const sideName={sign:"方向法",median:"中位数法",both:"双方"};
const labels={
 windows:["合约窗口分析","固定规则回放 · 01","每格代表一个合约的五日纸面模拟。点击汇总或矩阵中的窗口，查看两种规则的逐时记录。"],
 model:["ProvMO 模型检验","概率预测 · 02","v0.1 预测随后 24 小时价格严格上升的概率。只读历史样本，无真实委托和模型收益。"],
 coverage:["数据覆盖与缺口","数据质量 · 03","分别核对成交线、标记线、资金费和训练资格。分钟档只用于交叉核查，不填补缺口。"],
 carry:["跨窗口退出追踪","连续账本 · 04","五日期末若受容量限制无法平仓，原仓继续计费，随后逐小时优先尝试退出。"]};
const order={windows:["holdout02","validation02","validation24","holdout24","forward26"], model:["holdout24","validation24","forward26","fit24"],coverage:["fit02","holdout02","validation02","fit24","validation24","holdout24","forward26"],carry:["holdout24","validation24","forward26"]};
const state={tab:"windows",parts:{windows:"holdout02",model:"holdout24",coverage:"fit02",carry:"holdout24"},category:"all",reason:"all",search:"",selected:null,h:0};
let ticket=0;
const split=()=>state.parts[state.tab], phase=()=>phases[split()];
const date=t=>new Date(t).toISOString().slice(0,10), time=t=>new Date(t).toISOString().slice(0,16).replace("T"," ");
const dateLabel=t=>date(t).slice(5).replace("-","/");
const blank=x=>x==null||x==="";
const fmt=(x,d=0)=>blank(x)?"—":Number(x).toLocaleString("en-US",{minimumFractionDigits:d,maximumFractionDigits:d});
const sign=(x,d=2)=>blank(x)?"—":(x>0?"+":"")+fmt(x,d);
const pct=x=>blank(x)?"—":fmt(100*x,1)+"%";
const tidy=x=>blank(x)?"—":Number(x).toLocaleString("en-US",{maximumSignificantDigits:7});
const short=s=>s.split("-")[0];
const badge=(t,c="")=>`<span class="badge ${c}">${t}</span>`;
const stat=(label,value,sub)=>`<div class="score"><p class="muted">${label}</p><div class="number">${value}</div><small>${sub}</small></div>`;
const options=(dict,selected)=>Object.entries(dict).map(([k,v])=>`<option value="${k}" ${selected===k?"selected":""}>${v}</option>`).join("");
const exportButton=(id,t="导出 CSV")=>`<button class="export" id="${id}"><svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 2v10m-4-4 4 4 4-4M3 13v4h14v-4" stroke="currentColor" stroke-linecap="round" stroke-width="1.6" fill="none"/></svg>${t}</button>`;
const head=(h,p,button="")=>`<div class="section-title"><div><h2>${h}</h2><p>${p}</p></div>${button}</div>`;
const kv=(label,a,b)=>`<tr><td>${label}</td><td>${a}</td><td>${b}</td></tr>`;
const comparison=(body,l="口径",a="方向法",b="中位数法")=>`<table class="keytable"><thead><tr><th>${l}</th><th>${a}</th><th>${b}</th></tr></thead><tbody>${body}</tbody></table>`;
const empty=t=>`<div class="empty">${t}</div>`;
const tag=r=>r.symbol+"@"+r.window;
function reason(r){
 switch(r.category){
 case "active":return sideName[r.reason]+(r.reason==="both"?"均成交":"单方成交");
 case "idle":return ({capacity:"入场容量不足",lot:"不足一整张",volume:"信号小时无量",flat:"无方向信号",mixed:"多重限制"})[r.reason];
 case "blocked":return sideName[r.reason]+(r.reason==="both"?"均未平":"未平仓");
 case "training":return "训练覆盖不足";
 default:return "数据未核实";
 }
}
function exportRows(name,rows){
 if(!rows.length){$("notice").textContent="当前筛选没有可导出的记录。";return}
 const cell=x=>'"'+String(x??"").replaceAll('"','""')+'"';
 const keys=Object.keys(rows[0]);
 const body=[keys.map(cell).join(","),...rows.map(r=>keys.map(k=>cell(r[k])).join(","))].join("\r\n");
 const url=URL.createObjectURL(new Blob(["\ufeff",body,"\r\n"],{type:"text/csv;charset=utf-8"}));
 const link=document.createElement("a"); link.href=url;link.download="AutoSali-R03-"+split()+"-"+name+".csv";link.click();
 setTimeout(()=>URL.revokeObjectURL(url),1500);
 $("notice").textContent=`已生成 ${rows.length} 行历史记录。`;
}
function render(){
 ticket++;
 const t=state.tab; const s=split(),p=phase();
 document.querySelectorAll("nav button").forEach(b=>b.setAttribute("aria-pressed",b.dataset.tab===t));
 $("title").textContent=labels[t][0]; $("kicker").textContent=labels[t][1];$("brief").textContent=labels[t][2];
 $("split").innerHTML=options(Object.fromEntries(order[t].map(k=>[k,names[k]])),s);
 $("dates").textContent=`${date(p.start)} 至 ${date(p.stop)} · ${(p.stop-p.start)/day} 天`;
 $("notice").textContent="";
 ({windows:windowsView,model:modelView,coverage:coverageView,carry:carryView})[t]();
}
function resetFilters(){Object.assign(state,{category:"all",reason:"all",selected:null,search:"",h:0})}
function eventMap(){
 const p=phase();
 if(!p.rows)p.rows=p.windows.map(line=>Object.fromEntries(p.columns.map((k,i)=>[k,line[i]])));
 return p.rows;
}
function windowsView(){
 const p=phase(),d=p.summary,rows=eventMap(),n=(p.stop-p.start)/(5*day);
 const categories=["active","idle","blocked","training","missing"].filter(k=>d[k]);
 const count=k=>k==="all"?d.planned:d[k];
 const cards=["all",...categories].map(k=>`<button data-filter="${k}" class="stat ${k}" aria-pressed="${state.category===k}">
   <span class="stat-label"><i class="dot"></i>${cName[k]}</span><span class="number">${fmt(count(k))}</span><small>${k==="all"?("30 × "+n):pct(count(k)/d.planned)}</small></button>`).join("");
 const activeOne=d.active-d.active_both;
 $("view").innerHTML=`<section class="card summary-card" aria-label="按状态筛选">
 <div class="statrow">${cards}</div>
 <div class="strip" aria-hidden="true">${categories.map(k=>`<div class="${k}" style="flex:${d[k]}"></div>`).join("")}</div>
 <p class="summary-caption"><b>${d.settled.count} 对完整结算</b>，其中 ${d.active_both} 对双方成交，${activeOne} 对仅一方成交，${d.idle} 对均无成交。完整结算样本的五日平均差为 <b>${sign(d.settled.diff_bp)} bp</b>（中位数法减方向法）。</p>
 </section>
 <div class="workspace"><section class="card matrix-panel">
 ${head("合约与五日窗口","横轴为五日窗口序号，纵轴按事前成交额排名。",exportButton("window-export"))}
 <div class="filters"><input type="search" id="symbol" aria-label="搜索合约" placeholder="搜索合约，如 BTC" autocomplete="off">
 <select id="reason" aria-label="按细分原因筛选"></select>
 <button class="clear" id="clear">重置</button></div>
 <div class="minorhead small"><span id="filter-count"></span><span>右列为有成交且已结算的窗口数</span></div>
 <div class="grid-scroll" id="matrix"></div>
 <div class="legend">${categories.map(k=>`<span><i class="key ${k}"></i>${glyph[k]} ${cName[k]}</span>`).join("")}</div>
 <p class="description">无成交按零计，无法结算的收益留空。每个合约每五日从 10,000 USDT 空仓开始。</p>
 </section>
 <section class="card info-pane" id="detail" tabindex="-1"></section></div>`;
 $("symbol").value=state.search;
 $("symbol").oninput=e=>{state.search=e.target.value;state.selected=null;matrix()};
 $("clear").onclick=()=>{resetFilters();windowsView()};
 $("reason").onchange=e=>{state.reason=e.target.value;state.selected=null;matrix()};
 document.querySelectorAll("[data-filter]").forEach(b=>b.onclick=()=>{
    const was=state.category;state.category=b.dataset.filter===was?"all":b.dataset.filter;
    state.reason="all";state.selected=null;renderFilter();matrix()});
 function renderFilter(){
   document.querySelectorAll("[data-filter]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.filter===state.category));
   const counts={};
   rows.filter(r=>state.category==="all"||r.category===state.category).forEach(r=>{
    const k=reason(r);counts[k]=(counts[k]||0)+1});
   $("reason").innerHTML=options({all:"全部细分原因",...Object.fromEntries(Object.entries(counts).map(([k,v])=>[k,k+" · "+v]))},state.reason);
 }
 renderFilter();matrix();
}
function matrix(){
 const p=phase(),rows=eventMap(),n=p.windows.length/30;
 const selected=rows.filter(r=>(state.category==="all"||r.category===state.category)&&(state.reason==="all"||reason(r)===state.reason)&&r.symbol.toLowerCase().includes(state.search.trim().toLowerCase()));
 const keys=new Set(selected.map(tag)); const symbols=new Set(selected.map(r=>r.symbol));
 const bySymbol=Array.from(symbols).map(s=>rows.filter(r=>r.symbol===s));
 $("filter-count").textContent=`符合条件 ${selected.length} 格 · ${symbols.size} 个合约`;
 $("window-export").disabled=!selected.length;$("window-export").onclick=()=>exportRows("windows",selected);
 if(!keys.has(state.selected))state.selected=tag(selected.find(r=>r.category==="active")||selected[0]||{symbol:"",window:0});
 if(!selected.length){
   ticket++;$("matrix").innerHTML=empty("没有匹配的窗口，请调整筛选。");$("detail").innerHTML=empty("选择一个窗口查看时序记录。");return;
 }
 let html=`<table class="matrix" aria-label="合约窗口状态" style="min-width:${125+22*n}px"><thead><tr><th>合约</th>`;
 const serial=i=>String(i+1).padStart(2,"0");
 for(let i=0;i<n;i++)html+=`<th title="${date(p.start+i*day*5)}">${serial(i)}</th>`;
 html+="<th>成交</th></tr></thead><tbody>";
 for(const items of bySymbol){
   html+=`<tr><th scope="row">${short(items[0].symbol)}</th>`;
   for(const r of items){
     const id=tag(r),allowed=keys.has(id);
     const title=`${short(r.symbol)} · ${r.start.slice(0,10)} · ${reason(r)}`;
     html+=`<td><button data-id="${id}" class="cell ${r.category} ${allowed?"":"inactive"}" ${allowed?"":"disabled"} aria-pressed="false" title="${title}" aria-label="${title}">${glyph[r.category]}</button></td>`;
   }
   html+=`<td>${items.filter(r=>r.category==="active").length}</td></tr>`;
 }
 $("matrix").innerHTML=html+"</tbody></table>";
 const all=[...$("matrix").querySelectorAll(".cell")];
 function select(id,focus){
   state.selected=id;
   let selectedCell;
   all.forEach(b=>{const chosen=b.dataset.id===id;b.tabIndex=chosen?0:-1;b.setAttribute("aria-pressed",chosen);if(chosen)selectedCell=b});
   $("matrix").querySelectorAll("tr.current").forEach(el=>el.classList.remove("current"));
   selectedCell.closest("tr").classList.add("current");
   if(focus)selectedCell.focus({preventScroll:false});
   detail(selected.find(r=>tag(r)===id));
 }
 $("matrix").onclick=e=>{const b=e.target.closest(".cell");if(!b||b.disabled)return;select(b.dataset.id,false);
   if(window.innerWidth<=930)$("detail").scrollIntoView({block:"start",behavior:"instant"})};
 $("matrix").onkeydown=e=>{
   const step=({ArrowLeft:-1,ArrowRight:1,ArrowUp:-n,ArrowDown:n})[e.key];
   if(!step||!e.target.matches(".cell"))return;
   e.preventDefault();let i=all.indexOf(e.target)+step;
   while(all[i]&&all[i].disabled)i+=step;
   if(all[i])select(all[i].dataset.id,true)
 };
 select(state.selected,false);
}

function explanation(r){
 const keys=["sign","median"];
 if(r.category==="training"){
   const spec=phases[phase().fit].training[r.symbol];
   return `训练特征可用 ${fmt(spec.usable)} / ${fmt(spec.expected)}，低于 95% 门槛。按原规则两种方法均不回放，席位保留。`;
 }
 if(r.category==="idle"&&r.reason==="lot"){
   const lots=keys.map(k=>r[k+"_min_rejected_lot_usdt"]).filter(v=>v!==null);
   return `申请名义上限为 500 USDT。此窗被拒绝的一整张最低约 ${fmt(Math.min(...lots),2)} USDT，向下取整后数量为零。`;
 }
 if(r.category==="idle"&&r.reason==="capacity"){
   const ratio=Math.max(...keys.map(k=>r[k+"_best_entry_capacity_fraction"]||0));
   return `整笔申请不能超过信号小时基础币成交量的万分之一。此窗两法最接近成交时，容量也只覆盖申请量的 ${pct(ratio)}。`;
 }
 if(r.category==="blocked"){
   return keys.filter(k=>r[k+"_status"]==="unclosed").map(k=>{
     const n=Math.abs(r[k+"_last_request"]),cap=r[k+"_last_capacity"];
     return `${sideName[k]}期末需退出 ${tidy(n)} ${short(r.symbol)}，容量 ${tidy(cap)}，连续 ${r[k+"_consecutive_exit_rejects"]} 小时退出被拒。`;
   }).join(" ");
 }
 if(r.category==="active")return `两法均已结算，${r.reason==="both"?"双方均有模拟成交。":"仅方向法出现模拟成交。"}该窗净收益差为 ${sign(r.settled_diff_bp)} bp。`;
 return "无成交按零计。数据不全或期末有余仓时，未确认的结算结果留空。";
}
async function decompress(code){
 const bytes=Uint8Array.from(atob(code),c=>c.charCodeAt(0));
 const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream("deflate"));
 return (await new Response(stream).json()).values;
}
function detail(r){
 const target=$("detail"), thisTicket=++ticket, raw=phase().timeline[tag(r)];
 const print=(k,name,fn=tidy)=>kv(name,fn(r["sign_"+k]),fn(r["median_"+k]));
 const active=!!raw;
 target.innerHTML=`<div class="headline"><h2>${short(r.symbol)} <small>第 ${r.window+1} 窗</small></h2>${badge(reason(r),r.category)}</div>
 <p class="description">${r.start.slice(0,10)} 至 ${r.stop.slice(0,10)} · UTC</p>
 <div class="callout ${r.category}">${explanation(r)}</div>`+
 (active?comparison(
 print("fills","模拟成交次数")+print("entry_rejects","入场超限次数")+print("lot_rejects","不足整张次数")+print("exit_rejects","退出超限次数")+
 print("held_hours","持仓小时")+print("fees","手续费 · USDT",v=>fmt(v,4))+print("slip","滑点 · USDT",v=>fmt(v,4))+
 print("funding","净付资金费 · USDT",v=>sign(v,4))+print("residual_usdt","期末有向敞口 · USDT",v=>sign(v))+
 print("net_bp","结算净收益 · bp",v=>sign(v))+(r.marked_diff_bp!=null?print("marked_bp","标记净值变动 · bp",v=>sign(v)):"")
 )+`<div id="time-pane" class="hourly"></div>`:`<button id="go-data" class="secondary">查看训练数据覆盖</button>`);
 if(!active){$("go-data").onclick=()=>{state.parts.coverage=phase().fit;state.tab="coverage";state.cover=r.symbol;render();window.scrollTo(0,0)};return}
 const codes=[raw.sign[0],raw.median[0]],hot=["o","c","x"];
 let cursor=r.category==="blocked"?119:codes[0].split("").findIndex((v,i)=>hot.includes(v)||hot.includes(codes[1][i]));cursor=Math.max(0,cursor);
 const tape=(codes,k)=>`<div class="minorhead"><b>${k}</b><span>5 日 × 24 小时</span></div><div class="tape" aria-hidden="true">${codes.split("").map((v,i)=>`<i class="action-${v}" title="${time(Date.parse(r.start)+i*hour)} · ${action[v]}"></i>`).join("")}</div>`;
 $("time-pane").innerHTML=`<div class="headline"><h3>逐时回放</h3>${exportButton("hour-export","逐时 CSV")}</div>
 ${tape(codes[0],"方向法")}${tape(codes[1],"中位数法")}
 <div class="legend">${[["o","成交"],["h","持仓"],["e","入场受限"],["x","退出受限"],["f","空仓"]].map(([k,t])=>`<span><i class="key action-${k}"></i>${t}</span>`).join("")}</div>
 <div class="hour-controls"><button id="prev-hour" aria-label="前一小时">‹</button><input aria-label="选择回放小时" id="hour" type="range" min="0" max="119" value="${cursor}"><button aria-label="后一小时" id="next-hour">›</button></div>
 <div class="minorhead"><span class="mono" id="hour-title"></span><span id="hour-n"></span></div>
 <div id="hour-row"></div><p id="hour-msg" class="caption"></p>`;
 let values=null;
 $("hour-export").disabled=true;
 function draw(i){
   cursor=Math.max(0,Math.min(119,i));$("hour").value=cursor;
   $("prev-hour").disabled=cursor===0;$("next-hour").disabled=cursor===119;
   target.querySelectorAll(".tape").forEach(t=>{t.querySelector(".here")?.classList.remove("here");t.children[cursor].classList.add("here")});
   $("hour-title").textContent=time(Date.parse(r.start)+cursor*hour)+" UTC";$("hour-n").textContent=`第 ${cursor+1} / 120 时`;
   const stamps=kv("动作",action[codes[0][cursor]],action[codes[1][cursor]]);
   const field=(k,t,fn=tidy)=>kv(t,...values.map(x=>fn(x[cursor][DB.hours.indexOf(k)])));
   $("hour-row").innerHTML=comparison(stamps+(values?field("requested","申请量 · 基础币")+field("capacity","容量 · 基础币")+field("position","期末持有 · 基础币")+field("fill","模拟成交价",v=>v?tidy(v):"—")+field("funding","本小时净付资金费",v=>sign(v,5)):""));
 }
 $("hour").oninput=e=>draw(+e.target.value);
 $("prev-hour").onclick=()=>draw(cursor-1);$("next-hour").onclick=()=>draw(cursor+1);
 target.querySelectorAll(".tape").forEach(t=>t.onclick=e=>{const box=t.getBoundingClientRect();draw(Math.floor((e.clientX-box.left)*120/box.width))});
 draw(cursor);
 Promise.all([raw.sign,raw.median].map(a=>decompress(a[1]))).then(data=>{
   if(ticket!==thisTicket)return;
   values=data;draw(cursor);
   $("hour-export").disabled=false;
   $("hour-export").onclick=()=>exportRows(short(r.symbol)+"-w"+(r.window+1),values.flatMap((v,j)=>v.map((a,i)=>({
      symbol:r.symbol,utc:time(Date.parse(r.start)+i*hour),method:j?"median":"sign",action:action[codes[j][i]],...Object.fromEntries(DB.hours.map((k,index)=>[k,a[index]]))
   }))));
   $("hour-msg").textContent="窗口末未平仓时不计结算收益。逐时数字保留至多 10 位有效数字，精确原值见 hours.csv.gz。";
 }).catch(()=>{if(ticket===thisTicket)$("hour-msg").textContent="此浏览器无法解压逐时字段，动作时间线仍可用。完整数值见离线包内的 hours.csv.gz。"});
}

function start(){
 document.querySelectorAll("nav button").forEach(b=>b.onclick=()=>{state.tab=b.dataset.tab;render()});
 $("split").onchange=e=>{state.parts[state.tab]=e.target.value;resetFilters();state.cover=null;render()};
 $("info").onclick=()=>{
  $("notes-body").innerHTML='<p>五日窗口为每个合约独立的纸面实验。只有双方完整结算才进入已结算比较。未平仓结果不补零。1 bp 等于 0.01 个百分点。</p><p>方向法和中位数法采用信号时点已结束的小时线。执行时以开盘为价格代理，单边手续费 5 bp、不利滑点 3 bp，另计历史资金费。入场和退出均受假设容量限制。</p><p>ProvMO v0.1 独立检验未来 24 小时价格上升的概率，不参与模拟账本。资料来自已封存的 OKX 历史记录。未连接账户或交易服务。</p><p>模型 SHA-256</p><code>'+DB.modelHash+'</code><p>研究输入清单 SHA-256</p><code>'+DB.archiveHash+'</code><p>在完整包的 offline03 目录中运行 <code>python3 run.py</code> 可复验。</p>';
  $("notes").showModal()
 };
 $("close-info").onclick=()=>$("notes").close();
 render()
}
function spark(values){
 const lo=Math.min(...values),hi=Math.max(...values),xy=values.map((v,i)=>[15+330*i/24,73-58*(v-lo)/(hi-lo||1)]);
 const line=xy.map(([x,y])=>x+","+y).join(" ");
 return `<svg class="mini-plot" role="img" aria-label="25 个已收盘小时价格，最低 ${tidy(lo)}，最高 ${tidy(hi)}" viewBox="0 0 360 93">
 <path d="M15 15h330 M15 44h330 M15 73h330" stroke="#dce5eb" stroke-dasharray="4 4" fill="none"/>
 <polygon points="15,73 ${line} 345,73" fill="#0b968512"/>
 <polyline points="${line}" fill="none" stroke="#087e70" stroke-linejoin="round" stroke-width="2.3"/>
 <circle cx="345" cy="${xy.at(-1)[1]}" r="3.5" fill="#0a7465"/>
 <g font-size="10" fill="#536879"><text x="15" y="89">t−26 · ${tidy(values[0])}</text><text text-anchor="end" x="345" y="89">t−2 · ${tidy(values.at(-1))}</text></g></svg>`;
}
function blockPlot(d){
 const n=d.blocks.length,max=Math.max(.0001,...d.blocks.map(x=>Math.abs(x.brier_diff)));
 const s=580/n;
 return `<svg class="mini-plot" viewBox="0 0 672 218" role="img" aria-label="每五日一组的 Brier 分数差。大于零表示候选误差更高。">
 <g stroke="#dee6eb"><path d="M68 20h580 M68 62h580 M68 146h580 M68 188h580" stroke-dasharray="3 4"/><path d="M68 104h580" stroke="#8b9dab"/></g>
 <g fill="#536879" font-size="12" text-anchor="end"><text x="59" y="24">+${fmt(max,3)}</text><text x="59" y="108">0</text><text x="59" y="192">−${fmt(max,3)}</text></g>
 ${d.blocks.map((r,i)=>{
 const h=Math.abs(r.brier_diff)*84/max,x=68+s*i+s/2;
 return `<rect x="${x-Math.min(36,s*.7)/2}" y="${r.brier_diff<0?104:104-h}" width="${Math.min(36,s*.7)}" height="${h}" rx="2" fill="${r.brier_diff>0?"#c9772c":"#178679"}"><title>${date(phase().start+r.index*5*day)} · ${sign(r.brier_diff,6)} · ${r.n} 条</title></rect>`+(n>20&&i%3!==0?"":`<text x="${x}" y="208" font-size="11" text-anchor="middle" fill="#536879">${String(r.index+1).padStart(2,"0")}</text>`)
 }).join("")}</svg>`
}
function diverging(names,values,digits=4){
 const max=Math.max(...values.map(Math.abs),.00001);
 return `<div class="bars">${values.map((v,i)=>{
 const w=Math.abs(v)*48/max;
 return `<div class="bar-line"><span>${names[i]}</span><div class="track"><b style="width:${w}%;left:${v>=0?50:50-w}%;background:${v>=0?"#137d70":"#5668a8"}"></b></div><span class="mono" title="${v}">${sign(v,digits)}</span></div>`;
 }).join("")}</div>`
}
function modelView(){
 const t=split(),data=DB.estimator[t],d=data.scores,m=DB.model,c=d.candidate,b=d.training_rate;
 const features=["1 小时收益","6 小时收益","24 小时收益","小时波动","上涨小时占比","区间位置"];
 const desc=["1 小时价格比的自然对数","6 小时价格比的自然对数","24 小时价格比的自然对数","24 个单小时对数收益的均方根","严格上涨的小时数除以 24","末值在收盘价极差中的相对位置减 0.5，零极差取 0"];
 const splits=["fit24","validation24","holdout24","forward26"];
 const all=splits.map(k=>{const x=DB.estimator[k].scores;
 return `<tr class="${t===k?"selected":""}"><td><button class="row-action" data-modelpart="${k}">${names[k]}</button></td><td>${fmt(x.eligible)}</td><td>${fmt(x.candidate.brier,5)}</td><td>${fmt(x.training_rate.brier,5)}</td><td class="${x.brier_diff>0?"warn":"good"}">${sign(x.brier_diff,5)}</td><td>${fmt(x.candidate.auc,3)}</td></tr>`}).join("");
 $("view").innerHTML=`<section class="card pad"><div class="scores">
 ${stat("有效历史样本",fmt(d.eligible),fmt(d.planned)+" 个计划时点 · "+pct(d.eligible/d.planned))}
 ${stat("Brier 分数",fmt(c.brier,5),"常数基准 "+fmt(b.brier,5))}
 ${stat("相对基准的误差差值",sign(d.brier_diff,5),d.brier_diff>0?"本段候选误差较高":"本段候选误差较低")}
 ${stat("方向分类错误率",pct(c.error_rate),fmt(c.error_count)+" 个错误 · 界限 0.5")}
 </div></section>
 <div class="workspace">
 <section class="card pad">
 ${head("分段检验","Brier 为概率与实际标签之差的平方均值，越低越好。点击行名切换时段。",exportButton("model-csv","导出预测"))}
 <div class="table-scroll"><table class="score-table"><thead><tr><th>时段</th><th>样本</th><th>候选</th><th>基准</th><th>差值</th><th>AUC</th></tr></thead><tbody>${all}</tbody></table></div>
 <div class="callout">训练样本上误差降低，验证、最终检验及时间外推的概率误差都高于常数基准。未证明稳定预测优势。不同合约共享时间，不能视为独立天数。</div>
 ${head("每五日的概率误差变化",names[t]+" · 横轴为连续五日区间序号")}
 ${blockPlot(d)}
 <div class="legend"><span><i class="key" style="background:#c9772c"></i>候选误差更高</span><span><i class="key" style="background:#178679"></i>候选误差更低</span></div>
 <p class="description">逐一剔除一个五日区间，整体 Brier 差值范围为 ${sign(d.omit_block_min,5)} 至 ${sign(d.omit_block_max,5)}。这是对时间集中度的描述。</p>
 <div class="space">${comparison(kv("方向错误率",pct(c.error_rate),pct(b.error_rate))+kv("对数损失",fmt(c.log_loss,5),fmt(b.log_loss,5))+kv("平均上升概率",pct(c.mean_probability),pct(b.mean_probability))+kv("AUC",fmt(c.auc,4),fmt(b.auc,4)),"更多指标","ProvMO","训练正例率")}</div>
 </section>
 <section class="card pad">
 ${head("核对历史预测","先读取 25 根已收盘小时线，再与独立标签核对。")}
 <div class="filters"><select id="ml-symbol" aria-label="模型合约">${options(Object.fromEntries(Object.keys(data.samples).map(s=>[s,s])),"BTC")}</select>
 <select id="ml-date" aria-label="预测日期"></select></div>
 <div id="ml-detail"></div>
 <h3 class="small-title">概率校准</h3>
 <table class="keytable"><thead><tr><th>概率区间</th><th>样本数</th><th>均值</th><th>实际上涨</th></tr></thead>
 <tbody>${d.calibration.map(a=>`<tr><td>${a.bin*20}–${a.bin*20+20}%</td><td>${fmt(a.n)}</td><td>${pct(a.mean)}</td><td>${pct(a.frequency)}</td></tr>`).join("")}</tbody></table>
 <p class="description">每个 UTC 日只取 00:00。无资格或缺测不进入误差统计。价格未变 ${d.ties} 条，计入未上涨。</p>
 </section></div>
 <div class="workspace"><section class="card pad">
 ${head("实际训练权重","标准化特征对应的系数。左侧为负，右侧为正。权重不等同于策略仓位。",exportButton("coeff-export","导出系数"))}
 ${diverging([...features,"截距"],[...m.weights,m.intercept],5)}
 <details><summary>查看定义、标准化参数与完整精度</summary>
 <div class="table-scroll"><table><thead><tr><th>定义</th><th>中心</th><th>标准差</th><th>权重</th></tr></thead><tbody>
 ${features.map((v,i)=>`<tr><td>${desc[i]}</td><td>${m.center[i]}</td><td>${m.scale[i]}</td><td>${m.weights[i]}</td></tr>`).join("")}<tr><td>截距</td><td>—</td><td>—</td><td>${m.intercept}</td></tr></tbody></table></div></details>
 </section>
 <section class="card pad">
 ${head("模型档案","ProvMO v0.1 · 只读研究候选",badge("未启用"))}
 <div class="textblock stack"><p>二元逻辑回归，合约样本等权。训练段始于 ${date(m.fit.first)}，至 ${date(m.fit.stop)}，共 ${fmt(m.fit.rows)} 条可用记录。训练正例率为 ${pct(m.fit.base_rate)}。</p>
 <p>全批量梯度下降 ${m.fit.steps} 步，步长 ${m.fit.step_size}，L2 系数 ${m.fit.l2}，截距不惩罚。标准化特征截至 ±${m.clip}。</p>
 <p>来源为 OKX 已确认小时成交线。2026 年外推同时改变时期与合约构成，仅含 4 个五日区间。同一权重全程锁定。</p>
 <div><strong>模型 SHA-256</strong><br><code>${DB.modelHash}</code></div><p>账本中的模拟盈亏来自两套独立参考规则。ProvMO 没有资金曲线。</p></div></section></div>`;
 document.querySelectorAll("[data-modelpart]").forEach(b=>b.onclick=()=>{state.parts.model=b.dataset.modelpart;render()});
 function dates(){
   const rows=data.samples[$("ml-symbol").value],first=rows.findIndex(r=>r[1]==="ok");
   $("ml-date").innerHTML=options(Object.fromEntries(rows.map((r,i)=>[i,date(r[0])])),String(Math.max(0,first)));inspect();
 }
 function inspect(){
   const [t,status,label,p,prices,x]=data.samples[$("ml-symbol").value][+$("ml-date").value];
   const actual=prices.length?+(prices[1]>prices[0]):null;
   if(status!=="ok"){$("ml-detail").innerHTML=`<div class="callout training">${status==="warmup"?"训练段开头预热不足":"无有效训练资格或连续特征"}，不输出预测。</div>`;return}
   $("ml-detail").innerHTML=`<div class="secondary-panel"><p class="caption">未来 24 小时价格上升概率</p><div class="headline"><b class="bigprob mono">${fmt(p*100,3)}%</b>${badge(actual===null?"无标签":actual?"实际上涨":"实际未上涨","idle")}</div><div class="caption">历史特征截止 ${time(t-hour)} UTC</div>${spark(x)}<p class="caption">从 ${time(t)} 起的 24 小时 · UTC</p><p class="bigdate mono">${tidy(prices[0])} → ${tidy(prices[1])}</p><div class="description">单条平方误差 ${actual===null?"—":fmt((p-actual)**2,6)}</div></div>`
 }
 $("ml-symbol").onchange=dates;$("ml-date").onchange=inspect;dates();
 $("model-csv").onclick=()=>exportRows("ProvMO",Object.entries(data.samples).flatMap(([s,rows])=>rows.map(([t,status,label,p,prices])=>({symbol:s+"-USDT-SWAP",target_start_utc:time(t),features_until_utc:time(t-hour),status,label_status:label,probability_up_24h:p,open:prices[0],close:prices[1],up:prices.length?+(prices[1]>prices[0]):null}))));
 $("coeff-export").onclick=()=>exportRows("ProvMO-coefficients",[...features.map((v,i)=>({code:m.features[i],description:desc[i],center:m.center[i],scale:m.scale[i],coefficient:m.weights[i]})),{code:"intercept",description:"截距",center:null,scale:null,coefficient:m.intercept}]);
}

function coverageView(){
 const key=split(),p=phase(),data=DB.coverage.filter(r=>r.part===key);
 const sum=k=>data.reduce((n,r)=>n+r[k],0);
 const full=data.filter(r=>r.joint===r.hours).length;
 const training=phases[p.fit].training;
 const fail=s=>training[s].median===null;
 const failCount=data.filter(r=>fail(r.symbol)).length;
 const gap=r=>r.missing>0||fail(r.symbol);
 const src={unknown_id:"接口无对应代码",empty_page:"历史起点受限",missing_bar:"时间格缺失",unverified:"结算时点缺失或不符",ok:"接口已返回"};
 const reason=r=>r.trade_api!=="ok"?src[r.trade_api]:r.mark_api!=="ok"?src[r.mark_api]:r.unverified_funding?"资金费待核":fail(r.symbol)?"训练不足":r.missing?"缺失小时":"完整";
 let filtered=data;
 $("view").innerHTML=`<section class="card pad"><div class="scores">
 ${stat("联合可用小时",fmt(sum("joint")),fmt(sum("hours"))+" 个计划合约小时 · "+pct(sum("joint")/sum("hours")))}
 ${stat("资料全覆盖",full+" / 30","计入 "+p.warmup+" 个预热小时")}
 ${stat("资金费核对成功",fmt(sum("matched_funding")),fmt(sum("unverified_funding"))+" 个结算点待核")}
 ${stat("达到训练门槛",30-failCount+" / 30","训练期有效特征占比 ≥ 95%")}
 </div></section>
 <div class="workspace">
 <section class="card matrix-panel">
 ${head("逐合约的资料可见度","联合可用要求同时具备成交、标记和可核实的结算资料。",exportButton("coverage-csv"))}
 <div class="toolbar"><label class="choice"><input type="checkbox" id="missing-only">仅显示缺数或训练不足的席位</label><small id="quality-count"></small></div>
 <div class="table-scroll quality-table"><table><thead><tr><th>合约</th><th>成交线</th><th>标记线</th><th>联合覆盖率</th><th>缺失小时</th><th>核对结论</th></tr></thead><tbody id="quality-body"></tbody></table></div>
 </section>
 <section class="card info-pane"><div id="coverage-detail"></div></section></div>
 <section class="card pad space">${head("数据处理记录","同一交易所的不同档案只用于互相核对。")}
 <div class="textblock stack">
 <p><b>历史选样</b>　2023 年末七个归档日的 1,535,402 条分钟记录，日档确认位均为 0。月档逐条对上价格和成交量，确认位均为 1。保留两份证据，按月档从 152 个符合条件的历史代码中选出 30 个。</p>
 <p><b>资金费</b>　2024 年训练期有 1,449 个整点槽位出现未能按整点核实的资金费。训练特征仅使用已收盘成交线。回放中若费率无法核实则中止，不以零代替。</p>
 <p><b>分钟档</b>　只对新时段小时资料不全的合约追加核查。补充档里有 90 条重复记录和 16,277 条未通过量价核验的记录。受影响的小时不计入完整分钟覆盖，也不替代标记价格。</p>
 </div></section>`;
 function show(row){
  state.cover=row.symbol;
  $("quality-body").querySelectorAll("tr").forEach(r=>r.classList.toggle("selected",r.dataset.symbol===row.symbol));
  const spec=training[row.symbol], gaps=DB.gaps[key+"/"+row.symbol]||[];
  const group={funding:"资金费",mark:"标记",trade:"成交"};
  const stateText=spec.median===null?"未达到训练门槛，本席位继续保留。":"训练门槛已满足。";
  const bars=(label,n)=>`<tr><td>${label}</td><td>${fmt(n)}</td><td>${pct(n/row.hours)}</td></tr>`;
  $("coverage-detail").innerHTML=`<div class="headline"><h2>${short(row.symbol)}</h2>${badge(reason(row),gap(row)?"blocked":"")}</div>
  <div class="callout ${gap(row)?"blocked":"active"}">${names[p.fit]}中，可用特征 ${fmt(spec.usable)} / ${fmt(spec.expected)}。${stateText}</div>
  <table class="keytable"><thead><tr><th>资料</th><th>小时数</th><th>占计划比</th></tr></thead><tbody>
  ${bars("计划时间格",row.hours)}${bars("已确认成交线",row.trade)}${bars("已确认标记线",row.mark)}${bars("联合可用",row.joint)}
  ${row.minute_archive_hours===null?"":bars("分钟档完整小时",row.minute_archive_hours)}
  </tbody></table>
  <p class="description">${row.minute_without_hourly?("分钟档另有 "+fmt(row.minute_without_hourly)+" 个完整小时在成交接口中不可见。没有据此回填。"):row.minute_archive_hours===null?"本时段未额外核查该合约的分钟档。":"分钟档仅作补充证据。"} 成交接口中零量 ${row.zero_volume} 小时。</p>
  <div class="section-title space"><h3>缺口记录 · ${gaps.length} 段</h3>${gaps.length?exportButton("gaps-csv","全部缺口"):""}</div>
  ${gaps.length?`<table class="keytable"><thead><tr><th>类型</th><th>起点 UTC</th><th>小时格</th></tr></thead><tbody>${gaps.slice(0,8).map(g=>`<tr><td>${group[g[0]]}</td><td>${time(g[2])}</td><td>${g[4]}</td></tr>`).join("")}</tbody></table><p class="description">连续缺失按来源合并。${gaps.length>8?"仅列前 8 段，导出可查全部。":""}</p>`:`<p class="description">这段资料没有发现联合时间格缺口。</p>`}`;
  if(gaps.length)$("gaps-csv").onclick=()=>exportRows("gaps-"+short(row.symbol),gaps.map(g=>({symbol:row.symbol,source:g[0],reason:g[1],start:g[2],stop:g[3],slots:g[4]})));
 }
 function list(){
  filtered=data.filter(r=>!$("missing-only").checked||gap(r));
  $("quality-count").textContent=filtered.length+" / 30 个席位";
  $("quality-body").innerHTML=filtered.map(r=>`<tr data-symbol="${r.symbol}"><td><button class="row-action">${short(r.symbol)}</button></td><td>${fmt(r.trade)}</td><td>${fmt(r.mark)}</td>
  <td><span class="meter"><b style="width:${100*r.joint/r.hours}%" class="${r.missing?"partial":""}"></b></span>${pct(r.joint/r.hours)}</td>
  <td>${fmt(r.missing)}</td><td class="${gap(r)?"warn":""}">${reason(r)}</td></tr>`).join("");
  $("quality-body").querySelectorAll("tr").forEach((el,i)=>el.querySelector("button").onclick=()=>{show(filtered[i]);if(window.innerWidth<=930)$("coverage-detail").scrollIntoView({block:"start"})});
  if(filtered.length)show(filtered.find(x=>x.symbol===state.cover)||filtered.find(x=>x.minute_without_hourly>0)||filtered.find(gap)||filtered[0]);
  else $("coverage-detail").innerHTML=empty("没有出现所选缺口。");
 }
 $("missing-only").onchange=list;$("coverage-csv").onclick=()=>exportRows("coverage",filtered);list();
}

function carryView(){
 const p=phase(),d=p.summary,all=p.waits,k=d.retries;
 const row=(key,name,fn=fmt)=>kv(name,fn(k.sign[key]),fn(k.median[key]));
 const elapsed=(p.stop-p.start)/day;
 const nonzero=r=>r.hours_observed>0;
 const durations=["1–6 小时","7–24 小时","25–120 小时",">120 小时","末端未退出"];
 function durationBars(m){
  const items=all.filter(r=>r.method===m);
  const n=[0,0,0,0,0];
  for(const r of items)n[!r.resolved?4:r.hours_observed<=6?0:r.hours_observed<=24?1:r.hours_observed<=120?2:3]++;
  return `<div class="minorhead"><b>${sideName[m]}</b><small>${items.length} 次持续等待</small></div>
     <div class="strip" style="height:16px;margin:6px 0">${n.map((count,i)=>count?`<b style="flex:${count};background:${["#087e70","#5baea4","#81a5c7","#515590","#df9142"][i]}" title="${durations[i]} · ${count}"></b>`:"").join("")}</div>
     <p class="caption">${n.map((x,i)=>durations[i]+" "+x).join("　")}</p>`;
 }
 $("view").innerHTML=`<section class="card pad"><div class="scores">
 ${stat("发生跨窗 · 方向法",k.sign.crossings,"只计仍有下个窗口的边界")}
 ${stat("发生跨窗 · 中位数法",k.median.crossings,"同一仓位可跨越多个窗口")}
 ${stat("等待记录",all.length,all.filter(nonzero).length+" 次至少观察到一次重试")}
 ${stat("末端仍未退出",k.sign.unresolved+k.median.unresolved,"两法记录之和，未去重")}
 </div></section>
 <div class="workspace"><section class="card pad">
 ${head("退出限制如何影响比较","三项差值均为中位数法减方向法，以基点为单位。")}
 <div class="table-scroll"><table class="score-table"><thead><tr><th>核算口径</th><th>分母</th><th>方向法</th><th>中位数法</th><th>差值</th></tr></thead>
 <tbody>${[[d.settled,"五日 · 完整结算","net_bp","个窗口"],[d.marked_all,"五日 · 终点估值","marked_bp","个窗口"],[d.continuous,elapsed+" 天 · 连续估值","marked_bp","个合约"]].map(([x,label,field,unit])=>`<tr><td>${label}</td><td>${x.count} ${unit}</td><td>${sign(x["sign_"+field])}</td><td>${sign(x["median_"+field])}</td><td>${sign(x.diff_bp)}</td></tr>`).join("")}</tbody></table></div>
 <p class="callout">五日独立窗口里有 ${d.blocked} 对未能按期退出。这部分按标记计价的平均差为 ${sign(d.marked_blocked.diff_bp)} bp，未计入尚未发生的平仓费用。连续估值从阶段开头只初始化一次，不可与五日收益直接比较。</p>
 <h3>已解决的等待时长与期末未平记录</h3>
 <div class="stack space">${durationBars("sign")}${durationBars("median")}</div>
 </section>
 <section class="card pad">
 ${head("连续账本核对","按方法分别汇总，等待中优先重试退出。")}
 ${comparison(row("episodes","独立等待记录")+row("cleared","其后已退出")+row("unresolved","到期仍未退出")+row("median_resolved_hours","已退出等待中位小时",v=>fmt(v,1))+row("max_resolved_hours","已退出最长小时")+row("observed_retry_hours","合计重试小时")+row("pending_funding_usdt","等待净付资金费 · USDT",v=>sign(v,4))+kv("期末绝对敞口合计 · USDT",fmt(d.continuous.sign_total_abs_residual_usdt,2),fmt(d.continuous.median_total_abs_residual_usdt,2)))}
 <p class="description">期末未退出时只知道已观察时长，不能计为已完成等待。期末敞口是各独立合约绝对名义额的合计，不代表组合。</p>
 </section></div>
 <section class="card pad space">
 ${head("逐次退出记录","按已观察等待时长降序。起点为第一次五日期末退出受阻的时刻。",exportButton("wait-export"))}
 <div class="filters">
 <select id="wait-method" aria-label="等待记录方法">${options({all:"全部方法",sign:"方向法",median:"中位数法"},"all")}</select>
 <select id="wait-symbol" aria-label="等待合约">${options({all:"全部合约",...Object.fromEntries([...new Set(all.map(r=>r.symbol))].sort().map(s=>[s,short(s)]))},"all")}</select>
 <label class="choice"><input id="wait-open" type="checkbox">仅看期末未退出</label><small id="wait-count"></small></div>
 <div class="table-scroll quality-table"><table><thead><tr><th>合约</th><th>方法</th><th>受阻时刻 UTC</th><th>仓位 · 基础币</th><th>容量 · 基础币</th><th>已观察小时</th><th>退出时刻 UTC</th><th>净付资金费</th><th>平仓费用及滑点</th></tr></thead><tbody id="wait-table"></tbody></table></div>
 <p class="description">负仓位表示模拟空头。净付资金费为负表示净收取，金额均以 USDT 计。</p>
 </section>`;
 function filter(){
   const rows=all.filter(r=>(!$("wait-open").checked||!r.resolved)&&["all",r.symbol].includes($("wait-symbol").value)&&["all",r.method].includes($("wait-method").value)).sort((a,b)=>b.hours_observed-a.hours_observed);
   $("wait-count").textContent=rows.length+" / "+all.length+" 条";
   $("wait-table").innerHTML=rows.map(r=>`<tr><td>${short(r.symbol)}</td><td>${sideName[r.method]}</td><td>${time(r.boundary_t)}</td><td>${tidy(r.position)}</td><td>${tidy(r.capacity)}</td><td>${r.hours_observed}</td><td>${r.closed_at?time(r.closed_at):badge("未退出","blocked")}</td><td>${sign(r.funding_while_waiting,5)}</td><td>${r.resolved?fmt(r.cost_to_close,4):"—"}</td></tr>`).join("")||'<tr><td colspan="9">当前条件没有匹配记录。</td></tr>';
   $("wait-export").disabled=!rows.length;$("wait-export").onclick=()=>exportRows("waits",rows);
 }
 ["wait-open","wait-method","wait-symbol"].forEach(id=>$(id).onchange=filter);filter();
}


start();
