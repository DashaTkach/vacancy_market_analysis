"use strict";

const $ = selector => document.querySelector(selector);
const roles = {business:"Бизнес-аналитик", product:"Продуктовый аналитик", data:"Аналитик данных"};
const grades = {junior:"Junior", middle:"Middle", senior:"Senior", unknown:"Не определён"};
const methods = {explicit_title:"Из названия", experience_proxy:"По стажу", manual:"Вручную",
                 not_identified:"Не указан", ambiguous_title:"Неоднозначный"};
const keys = ["scope","role","level","region","company","method","skill"];
const scopes = {core:"Основная", extended:"Дополнительная"};
const modes = {audit:"Исходный срез", local:"Импорт HTML", online:"Сбор HH"};
let session, reference, referenceId="", loading=false, updating=false, timer;
const fmt = value => new Date(value).toLocaleString("ru-RU", {dateStyle:"short", timeStyle:"medium"});
const runName = r => modes[r.mode]+" · "+fmt(r.created_at)+" · "+r.total;
const empty = text => '<div class="empty">'+esc(text)+'</div>';
let data, tab = "profile", expanded = false, category = "hard", query = "";

function escapeText(value) {
  return String(value ?? "").replace(/[&<>"']/g, c =>
    ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
}
const esc = escapeText;
const count = (rows, test) => rows.filter(test).length;
const pct = (n,total) => total ? (100*n/total).toLocaleString("ru-RU",{maximumFractionDigits:1})+"%" : "—";
const bar = width => '<div class="track"><i style="width:'+width+'%"></i></div>';
const byName = (a,b) => a.localeCompare(b,"ru");
const unique = values => [...new Set(values)];

function options(id, placeholder, pairs) {
  const select = $("#"+id), old = select.value;
  select.replaceChildren(new Option(placeholder,""));
  for (const [key,label] of pairs) select.add(new Option(label,key));
  if (pairs.some(([key]) => key === old)) select.value = old;
}

function filters() {
  options("scope","Вся выборка",Object.entries(scopes));
  options("role","Все роли",Object.entries(roles));
  options("level","Все грейды",Object.entries(grades));
  options("method","Все источники",Object.entries(methods));
  options("region","Все регионы",unique(data.rows.map(r=>r.region)).sort(byName).map(k=>[k,k]));
  options("company","Все компании",unique(data.rows.map(r => r.company)).sort(byName).map(c => [c,c]));
  options("skill","Все навыки",Object.entries(data.dictionary)
    .map(([k,v])=>[k,v[0]]).sort((a,b)=>byName(a[1],b[1])));
}

function selected(doc=data) {
  const f = Object.fromEntries(keys.map(k => [k,$("#"+k).value]));
  return doc.rows.filter(r =>
    (!f.scope || r.scope === f.scope) && (!f.region || r.region === f.region) &&
    (!f.role || r.role === f.role) && (!f.level || r.level === f.level) &&
    (!f.company || r.company === f.company) && (!f.method || r.source === f.method) &&
    (!f.skill || r.skills.includes(f.skill)));
}

function ranking(rows, kind) {
  const freq = new Map();
  for (const row of rows) {
    for (const id of row.skills) {
      if (data.dictionary[id][1] === kind) freq.set(id,(freq.get(id)||0)+1);
    }
  }
  return [...freq].sort(([a,x],[b,y]) => y-x || byName(data.dictionary[a][0], data.dictionary[b][0]));
}

function metric(title,value,note) {
  return '<div class="box"><small>'+title+'</small><div class="num">'+value+'</div><small>'+note+'</small></div>';
}

function charts(rows) {
  return '<div class="charts">'+["hard","soft"].map(kind => {
    const all = ranking(rows,kind);
    const bars = all.slice(0,expanded ? all.length : 6).map(([id,n]) =>
      '<div class="bar"><div class="row"><button class="link" data-skill="'+esc(id)+'">'+
      esc(data.dictionary[id][0])+'</button><div class="counts"><small>'+n+' из '+rows.length+
      '</small><b>'+pct(n,rows.length)+'</b></div></div>'+bar(100*n/rows.length)+'</div>').join("");
    return '<article class="chart box '+kind+'"><div class="row"><h2>'+
      '<i></i>'+(kind==="hard"?"Hard skills":"Soft skills")+'</h2><small>Найдено навыков · '+all.length+
      '</small></div>'+(bars || '<p class="muted">Нет совпадений по словарю.</p>')+'</article>';
  }).join("")+'</div>';
}

function table(columns, body, cls="") {
  return '<div class="box scroll"><table class="'+cls+'"><thead><tr>'+
    columns.map(c=>'<th scope="col">'+c+'</th>').join("")+'</tr></thead><tbody>'+body+'</tbody></table></div>';
}

function groups(rows) {
  const field = tab==="roles"?"role":"level";
  return Object.entries(field==="role"?roles:grades).filter(([k])=>k!=="unknown"||rows.some(r=>r.level===k))
    .map(([k,label])=>[label,rows.filter(r=>r[field]===k)]);
}

function matrix(rows) {
  const buckets = groups(rows);
  const body = ranking(rows,category).map(([id]) =>
    '<tr><td>'+esc(data.dictionary[id][0])+'</td>'+buckets.map(([,group]) => {
      if (!group.length) return '<td>—</td>';
      const n = count(group,r=>r.skills.includes(id));
      return '<td style="background:rgba(0,155,135,'+(0.22*n/group.length)+')"><b>'+
        pct(n,group.length)+'</b><small>'+n+' из '+group.length+'</small></td>';
    }).join("")+'</tr>').join("");
  return body ? table(["Навык",...buckets.map(([label,group])=>label+" · "+group.length)],body,"matrix") :
    '<div class="empty">В выбранной группе нет совпадений по этой категории.</div>';
}

function regionStats(rows) {
  const counts=new Map();
  for(const row of rows) counts.set(row.region,(counts.get(row.region)||0)+1);
  return [...counts].sort(([a,x],[b,y])=>y-x||byName(a,b));
}

function regionChart(rows) {
  const lines=regionStats(rows).map(([region,n])=>
    '<div class="geo-line"><button class="link" data-region="'+esc(region)+'">'+esc(region)+'</button>'+
    bar(100*n/rows.length)+'<span>'+n+'</span><b>'+pct(n,rows.length)+'</b></div>');
  return '<article class="box"><div class="geo-heading"><span>Регион</span><span class="axis"></span>'+
    '<span>Вакансии</span><span>Доля</span></div>'+lines.join("")+'</article>'+
    '<p class="muted">Доля среди выбранных вакансий по адресу в объявлении HH. Место работы при удалённом формате может отличаться.</p>';
}

function searchRows(rows) {
  return rows.filter(r=>[r.id,r.title,r.company,r.region].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
}

function vacancies(rows) {
  const found = searchRows(rows);
  const body = found.map(r => '<tr><td><button class="link" data-job="'+esc(r.id)+'">'+esc(r.title)+
    '</button><small>№ '+esc(r.id)+(r.scope==="extended"?" · Доп. выборка":"")+'</small></td><td>'+esc(r.company)+'<small>'+esc(r.region)+'</small></td><td>'+esc(roles[r.role])+
    '</td><td>'+esc(grades[r.level])+'<small>'+esc(methods[r.source]||r.source)+'</small></td><td>'+
    (r.covered ? ["hard","soft"].map(k=>count(r.skills,id=>data.dictionary[id][1]===k)).join(" / ") : "Нет данных")+
    '</td></tr>').join("");
  return body ? table(["Вакансия · "+found.length,"Работодатель","Роль","Грейд","Hard / Soft"],body) :
    '<div class="empty">По запросу ничего не найдено.</div>';
}

function showJob(id) {
  const r = data.rows.find(x=>x.id===id);
  if (!r || !/^\d+$/.test(id)) return;
  const dialog = $("dialog");
  dialog.innerHTML = '<div class="row"><a target="_blank" rel="noopener noreferrer" href="https://hh.ru/vacancy/'+id+
    '">HH · '+id+' ↗</a><button id="close">Закрыть</button></div><h2 id="jobTitle">'+esc(r.title)+
    '</h2><p>'+esc(r.company)+' · '+esc(grades[r.level])+' · '+esc(methods[r.source]||r.source)+
    '</p><p class="muted">Опыт — '+esc(r.experience||"не указан")+' · Снимок '+esc(r.captured.slice(0,10))+' · '+esc(scopes[r.scope])+' выборка'+
    '</p><p class="muted">'+esc(r.location||'Регион не указан')+(r.published?' · Публикация '+esc(r.published.slice(0,10)):'')+
    '</p>'+["hard","soft"].map(k=>{
      const ids = r.skills.filter(i=>data.dictionary[i][1]===k);
      return '<h3>'+(k==="hard"?"Hard skills":"Soft skills")+' · '+ids.length+'</h3>'+
        (ids.map(i=>'<div class="evidence '+k+'"><strong>'+esc(data.dictionary[i][0])+'</strong>'+
        r.notes.filter(n=>n[0]===i).map(([,src,quote])=>'<p><small>'+
        (src==="tag"?"Тег":"Требование")+'</small>　'+esc(quote)+'</p>').join("")+'</div>').join("")||
        '<p class="muted">'+(r.covered?"Нет совпадений":"Не найдены теги и требования")+'</p>');
    }).join("");
  dialog.showModal();
}

function metrics(rows) {
  const n=rows.length, covered=count(rows,r=>r.covered), explicit=count(rows,r=>r.source==="explicit_title");
  const segments=Object.entries(grades).map(([id,title],i)=>({
    title,n:count(rows,r=>r.level===id),color:["#008976","#596ac9","#e49734","#8d98ac"][i]
  })).filter(x=>x.n);
  $("#stats").innerHTML =
    metric("Вакансии",n+' <span>/ '+data.rows.length+'</span>',unique(rows.map(r=>r.company)).length+" групп работодателей")+
    metric("Требования или теги",pct(covered,n),covered+" из "+n+" вакансий")+
    metric("Грейд из названия",pct(explicit,n),"По стажу — "+count(rows,r=>r.source==="experience_proxy"))+
    '<div class="box"><small>Распределение по грейдам</small><div class="strip">'+
    segments.map(x=>'<i style="flex:'+x.n+';background:'+x.color+'"></i>').join("")+'</div><div class="legend">'+
    segments.map(x=>'<span><i style="background:'+x.color+'"></i>'+x.title+' <b>'+x.n+'</b></span>').join("")+'</div></div>';
}

function ratios(rows,id) {
  const n=count(rows,r=>r.skills.includes(id));
  return [n,rows.length,rows.length?100*n/rows.length:null];
}

function changes(rows) {
  const old=selected(reference);
  return Object.keys(data.dictionary).filter(id=>data.dictionary[id][1]===category).map(id=>{
    const a=ratios(old,id), b=ratios(rows,id);
    return {id,a,b,diff:a[2]===null||b[2]===null?null:b[2]-a[2]};
  }).filter(x=>x.a[0]||x.b[0]).sort((a,b)=>Math.abs(b.diff)-Math.abs(a.diff)||b.b[0]-a.b[0]);
}

function dynamics(rows) {
  if ($("#source").value==="pilot") return empty("Для сравнения выберите рабочую базу или сохранённый срез.");
  if (!reference) return empty("Пока нет более раннего среза. После следующего обновления здесь появится сравнение.");
  const old=selected(reference);
  const cell=([n,total])=>'<td>'+pct(n,total)+'<small>'+n+' из '+total+'</small></td>';
  const items=changes(rows);
  const body=items.map(({id,a,b,diff})=>'<tr><td>'+esc(data.dictionary[id][0])+'</td>'+cell(a)+cell(b)+
    '<td class="'+(diff>0?"up":diff<0?"down":"")+'"><b>'+(diff===null?"—":
    (diff>0?"+":"")+diff.toLocaleString("ru-RU",{minimumFractionDigits:2,maximumFractionDigits:2}))+'</b></td></tr>').join("");
  const here=new Set(rows.map(r=>r.id)), there=new Set(old.map(r=>r.id));
  const entered=count(rows,r=>!there.has(r.id)), left=count(old,r=>!here.has(r.id));
  const note='<p class="muted">С теми же фильтрами в выборку вошло '+entered+', выбыло '+left+
    '. Выбытие из выборки не обязательно означает закрытие вакансии.</p>';
  return (body?table(["Навык","Ранее · "+old.length,"Выбрано · "+rows.length,"Разница, п. п."],body,"matrix"):
    empty("Нет совпадений по этой категории."))+note;
}

function earlierRuns(){
  const source=$("#source").value;
  if (source==="pilot") return [];
  const index=source==="db"?0:session.runs.findIndex(r=>r.name===source);
  return session.runs.slice(index+1);
}

function draw() {
  const rows=selected();
  metrics(rows);
  document.querySelectorAll("[data-tab]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.tab===tab));
  const tools=$("#tools");
  const pick='<select id="category" aria-label="Категория"><option value="hard">Hard skills</option><option value="soft">Soft skills</option></select>';
  const hint=text=>'<span class="muted">'+text+'</span>';
  if(tab==="profile") {
    tools.innerHTML=hint("Выберите навык, чтобы увидеть вакансии с ним.")+
      '<button id="expand">'+(expanded?"Первые 6":"Все навыки")+'</button>';
  } else if(tab==="regions") {
    tools.innerHTML=hint("Выберите название региона, чтобы открыть его вакансии.")+
      ($("#region").value?'<button id="allRegions">Все регионы</button>':"");
  } else if(tab==="list") {
    tools.innerHTML=hint("Откройте вакансию для просмотра требований и тегов.")+
      '<input type="search" id="query" aria-label="Поиск по списку" placeholder="Должность, работодатель или ID">';
    $("#query").value=query;
  } else if(tab==="history") {
    const choices=earlierRuns();
    tools.innerHTML=choices.length?'<div class="actions"><span class="muted">Сравнить с</span>'+
      '<select aria-label="Ранний срез" id="earlier"></select></div>'+pick:hint("Изменения долей по сравнению с более ранним срезом.");
    if(choices.length){
      for(const r of choices) $("#earlier").add(new Option(runName(r),r.name));
      if(!referenceId) $("#earlier").add(new Option("Выбрать срез",""));
      $("#earlier").value=referenceId;
    }
  } else {
    tools.innerHTML=hint("Доля внутри группы. При числе вакансий меньше 10 выводы предварительны.")+pick;
  }
  if($("#category")) $("#category").value=category;
  $("#content").innerHTML=tab==="history"?dynamics(rows):!rows.length?empty("Нет подходящих вакансий. Измените фильтры или нажмите «Сбросить»."):
    tab==="profile"?charts(rows):tab==="regions"?regionChart(rows):tab==="list"?vacancies(rows):matrix(rows);
  controls();
}

function reset() {
  for(const key of keys) $("#"+key).value="";
  query="";
  expanded=false;
  category="hard";
}

function controls(){
  $("#sync").disabled=updating||loading||!session;
  $("#refresh").disabled=$("#source").disabled=loading;
  $("#export").disabled=loading||!data||$("#workspace").hidden||
    (tab==="history"?!reference:tab==="list"?!searchRows(selected()).length:!selected().length);
}

function showStatus(text,error=false){
  $("#status").hidden=!text;
  $("#status").textContent=text;
  $("#status").classList.toggle("error",error);
}

async function request(path,params={}){
  const res=await fetch(path,{cache:"no-store",...params});
  if(!res.ok){
    const body=await res.json().catch(()=>({}));
    throw new Error(body.message||"Не удалось получить данные. Проверьте терминал.");
  }
  return res.json();
}

const load=id=>request("/api/stats?source="+encodeURIComponent(id));
async function compareWith(id){
  if(!id){reference=null; referenceId=""; draw();return;}
  loading=true;
  controls();
  $("#content").innerHTML=empty("Сравниваем срезы…");
  $("#tools").replaceChildren();
  try{
    reference=await load(id);
    referenceId=id;
    if(reference.dictionary_hash!==data.dictionary_hash) throw new Error("Словарь изменился. Перечитайте базу.");
  }catch(error){
    reference=null;
    referenceId="";
    showStatus(error.message,true);
  }finally{
    loading=false;
    draw();
  }
}

async function refresh(preferred=$("#source").value){
  loading=true;
  $("#workspace").hidden=$("#message").hidden=true;
  $("#subtitle").textContent="Пересчёт частот…";
  controls();
  try{
    if(location.protocol==="file:") throw new Error("Запустите uv run python scripts/dashboard.py --open из корня проекта.");
    session=await request("/api/session");
    $("#sync").textContent=session.runs.length?"Обновить с HH":"Загрузить аудит";
    const source=$("#source");
    source.replaceChildren(new Option("Рабочая база · SQLite","db"));
    for(const run of session.runs) source.add(new Option(runName(run),run.name));
    if(session.pilot||preferred==="pilot") source.add(new Option("Пилот · JSON","pilot"));
    source.value=preferred;
    if(!source.value) source.value="db";
    if(session.job.status==="running") watch(session.job);
    else if(updating){ clearTimeout(timer); updating=false; showStatus(session.job.message,session.job.status==="error"); }
    data=await load(source.value);
    reference=null;
    referenceId="";
    const dates=data.rows.map(r=>r.captured.slice(0,10)).sort();
    if(!dates.length) throw new Error(source.value==="pilot"?"Нет пилотных данных. Выберите рабочую базу.":
      "База пуста. Загрузите аудит № 14 или выберите пилотные данные.");
    const stamp=s=>s.split("-").reverse().join(".");
    const span=stamp(dates[0])+(dates.at(-1)!==dates[0]?" – "+stamp(dates.at(-1)):"");
    $("#subtitle").textContent="hh.ru  ·  Даты наблюдений "+span+"  ·  "+"Основная выборка "+count(data.rows,r=>r.scope==="core")+"  ·  Дополнительная "+
      count(data.rows,r=>r.scope==="extended");
    filters();
    $("#workspace").hidden=false;
    if(tab==="history"&&earlierRuns().length) await compareWith(earlierRuns()[0].name);
    else draw();
  }catch(error){
    $("#message").textContent=error instanceof TypeError?"Связь с локальным сервером потеряна. Проверьте терминал.":error.message;
    $("#message").hidden=false;
    $("#subtitle").textContent="Статистика недоступна";
  }finally{
    loading=false;
    controls();
  }
}

function watch(job){
  clearTimeout(timer);
  updating=job.status==="running";
  showStatus(job.message,job.status==="error");
  controls();
  if(updating){
    timer=setTimeout(async()=>{
      try{watch(await request("/api/job"));}
      catch(error){updating=false;controls();showStatus("Не удалось проверить состояние обновления. Перечитайте базу.",true);}
    },1600);
  }else if(job.status==="done") refresh("db");
}

function confirmUpdate(){
  const online=session.runs.length>0;
  const dialog=$("dialog");
  dialog.innerHTML='<h2 id="jobTitle">'+(online?"Обновить рабочую базу с HH?":"Загрузить исходный срез?")+'</h2><p>'+
    (online?"Откроется Chrome. Скрипт проверит до 150 карточек. Сбор может занять больше 10 минут. Оставьте браузер и терминал открытыми. При общем отказе HH текущий срез сохранится.":
    "В рабочую базу попадут 100 вакансий из аудита. Если база уже существует, скрипт сначала создаст её копию. Сетевых запросов не будет.")+
    '</p><div class="actions"><button id="close">Отмена</button><button class="primary" id="start">'+
    (online?"Начать сбор":"Загрузить")+'</button></div>';
  dialog.showModal();
}

async function start(){
  $("dialog").close();
  updating=true; controls();
  try{
    const action=session.runs.length?"online":"init";
    const job=await request("/api/"+action,{method:"POST",headers:{"X-Dashboard-Token":session.token}});
    watch(job);
  }catch(error){updating=false;controls();showStatus(error.message,true);}
}

function csvCells(rows){
  const kinds={hard:"Hard",soft:"Soft"};
  const name=id=>data.dictionary[id][0];
  const pctFields=["Вакансий с навыком","Всего в группе","Доля, %"];
  if(tab==="regions"){
    return [["Регион","Вакансии","Доля, %"],...regionStats(rows).map(([region,n])=>[region,n,100*n/rows.length])];
  }
  if(tab==="list"){
    return [["ID","Название","Работодатель","Регион","Роль","Грейд","Источник грейда","Выборка","Дата наблюдения","Навыки","Ссылка"],
      ...searchRows(rows).map(r=>[r.id,r.title,r.company,r.region,roles[r.role],grades[r.level],methods[r.source],scopes[r.scope],
        r.captured,r.skills.map(name).join(", "),"https://hh.ru/vacancy/"+r.id])];
  }
  if(tab==="history"){
    return [["Ранний срез","Текущий срез","Навык","Тип",...pctFields.map(k=>k+" ранее"),...pctFields,"Разница, п. п."],
      ...changes(rows).map(r=>[referenceId,$("#source").value==="db"?session.runs[0].name:data.source,
        name(r.id),kinds[category],...r.a,...r.b,r.diff])];
  }
  const buckets=tab==="profile"?[["Все",rows]]:groups(rows);
  const types=tab==="profile"?["hard","soft"]:[category];
  return [["Группа","Тип","Навык",...pctFields],
    ...types.flatMap(type=>ranking(rows,type).flatMap(([id])=>buckets.map(([label,group])=>
      [label,kinds[type],name(id),...ratios(group,id)])))];
}

function download(){
  const quote=cell=>{
    let s=typeof cell==="number"?cell.toLocaleString("ru-RU",{maximumFractionDigits:2,useGrouping:false}):String(cell??"");
    if(typeof cell==="string"&&/^\s*[=+@-]/.test(s)) s="'"+s;
    return '"'+s.replaceAll('"','""')+'"';
  };
  const csv=csvCells(selected()).map(r=>r.map(quote).join(";")).join("\r\n");
  const link=document.createElement("a");
  link.href=URL.createObjectURL(new Blob(["\uFEFF",csv],{type:"text/csv;charset=utf-8"}));
  link.download="hh-"+tab+"-"+(data.source==="db"&&session.runs.length?session.runs[0].name:data.source)+".csv";
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),1000);
}
document.addEventListener("change",event=>{
  const id=event.target.id;
  if(id==="source"){reset();refresh();}
  else if(keys.includes(id)){query="";draw();}
  else if(id==="category"){category=event.target.value;draw();}
  else if(id==="earlier") compareWith(event.target.value);
});
document.addEventListener("input",event=>{
  if(event.target.id==="query"){
    query=event.target.value;
    $("#content").innerHTML=vacancies(selected());
    controls();
  }
});
document.addEventListener("click",event=>{
  const b=event.target.closest("button");
  if(!b) return;
  if(b.id==="close") return $("dialog").close();
  if(loading) return;
  if(b.id==="refresh") return refresh();
  if(b.id==="sync") return confirmUpdate();
  if(b.id==="start") return start();
  if(b.id==="export") return download();
  if(b.dataset.job) return showJob(b.dataset.job);
  if(b.id==="reset") reset();
  if(b.id==="expand") expanded=!expanded;
  if(b.dataset.tab) tab=b.dataset.tab;
  if(b.id==="allRegions") $("#region").value="";
  if(b.dataset.region){
    $("#region").value=b.dataset.region;
    query="";
    tab="list";
  }
  if(b.dataset.skill){
    $("#skill").value=b.dataset.skill;
    query="";
    tab="list";
  }
  if(tab==="history"&&!reference&&earlierRuns().length) return compareWith(earlierRuns()[0].name);
  draw();
});
refresh(new URLSearchParams(location.search).get("source")==="pilot"?"pilot":"db");
