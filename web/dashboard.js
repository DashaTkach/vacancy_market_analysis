"use strict";

const $ = selector => document.querySelector(selector);
const roles = {business:"Бизнес-аналитик", product:"Продуктовый аналитик", data:"Аналитик данных"};
const grades = {junior:"Junior", middle:"Middle", senior:"Senior", unknown:"Не определён"};
const methods = {explicit_title:"Из названия", experience_proxy:"По стажу", manual:"Вручную",
                 not_identified:"Не указан", ambiguous_title:"Неоднозначный"};
const keys = ["role","level","company","method","skill"];
const offline = Boolean(window.pilotPreview);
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
  options("role","Все роли",Object.entries(roles));
  options("level","Все грейды",Object.entries(grades));
  options("method","Все источники",Object.entries(methods));
  options("company","Все компании",unique(data.rows.map(r => r.company)).sort(byName).map(c => [c,c]));
  options("skill","Все навыки",Object.entries(data.dictionary)
    .map(([k,v])=>[k,v[0]]).sort((a,b)=>byName(a[1],b[1])));
}

function selected() {
  const f = Object.fromEntries(keys.map(k => [k,$("#"+k).value]));
  return data.rows.filter(r =>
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
      (kind==="hard"?"Hard skills":"Soft skills")+'</h2><small>Найдено навыков · '+all.length+
      '</small></div>'+(bars || '<p class="muted">Нет совпадений по словарю.</p>')+'</article>';
  }).join("")+'</div>';
}

function table(columns, body, cls="") {
  return '<div class="box scroll"><table class="'+cls+'"><thead><tr>'+
    columns.map(c=>'<th scope="col">'+c+'</th>').join("")+'</tr></thead><tbody>'+body+'</tbody></table></div>';
}

function matrix(rows) {
  const buckets = Object.entries(grades).map(([k,label]) => [label,rows.filter(r=>r.level===k)]);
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

function vacancies(rows) {
  const found = rows.filter(r=>[r.id,r.title,r.company].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const body = found.map(r => '<tr><td><button class="link" data-job="'+esc(r.id)+'">'+esc(r.title)+
    '</button><small>№ '+esc(r.id)+'</small></td><td>'+esc(r.company)+'</td><td>'+esc(roles[r.role])+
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
    '</p><p class="muted">Опыт — '+esc(r.experience||"не указан")+' · Снимок '+esc(r.captured.slice(0,10))+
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

function draw() {
  const rows = selected(), n = rows.length, covered = count(rows,r=>r.covered);
  $("#stats").innerHTML =
    metric("Вакансии",n+' <span>/ '+data.rows.length+'</span>',"после фильтрации")+
    metric("Работодатели",unique(rows.map(r=>r.company)).length,"по группам компаний")+
    metric("Требования или теги",pct(covered,n),covered+" из "+n+" · раздел найден у "+count(rows,r=>r.section))+
    metric("Грейд из названия",pct(count(rows,r=>r.source==="explicit_title"),n),"По стажу — "+count(rows,r=>r.source==="experience_proxy"));
  document.querySelectorAll("[data-tab]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.tab===tab));
  const tools = $("#tools");
  if (tab==="profile") {
    tools.innerHTML='<span class="muted">Нажми на навык, чтобы увидеть вакансии с ним.</span>'+
      '<button id="expand">'+(expanded?"Первые 6":"Все навыки")+'</button>';
  } else if (tab==="compare") {
    tools.innerHTML='<span class="muted">Доля внутри грейда. При числе вакансий меньше 10 выводы предварительны.</span>'+
      '<select id="category" aria-label="Категория"><option value="hard">Hard skills</option><option value="soft">Soft skills</option></select>';
    $("#category").value=category;
  } else {
    tools.innerHTML='<span class="muted">Открой вакансию для просмотра совпадений.</span>'+
      '<input type="search" id="query" aria-label="Поиск по списку" placeholder="Должность, работодатель или ID">';
    $("#query").value=query;
  }
  $("#content").innerHTML = !n ? '<div class="empty">Нет подходящих вакансий. Измени фильтры или нажми «Сбросить».</div>' :
    tab==="profile" ? charts(rows) : tab==="compare" ? matrix(rows) : vacancies(rows);
}

async function refresh() {
  const source = $("#source").value;
  $("#refresh").disabled = $("#source").disabled = true;
  $("#workspace").hidden = $("#message").hidden = true;
  $("#progress").replaceChildren();
  $("#subtitle").textContent="Пересчёт…";
  try {
    if (offline) data=window.pilotPreview;
    else {
      if (location.protocol==="file:") throw new Error("Запусти uv run python scripts/dashboard.py --pilot --open из корня проекта.");
      const res = await fetch("/api/stats?source="+source,{cache:"no-store"});
      if (!res.ok) throw new Error("Не удалось прочитать данные. Проверь сообщение в терминале.");
      data=await res.json();
    }
    const n=data.rows.length;
    const dates=data.rows.map(r=>r.captured.slice(0,10)).sort();
    const span=n ? " · Сбор "+dates[0]+(dates.at(-1)!==dates[0]?" — "+dates.at(-1):"") : "";
    $("#subtitle").textContent=(offline?"Демонстрация на пилотных данных": "Обновлено "+
      new Date(data.updated).toLocaleString("ru-RU"))+span;
    $("#progress").innerHTML='<div class="row"><span>Минимум для сдачи</span><b>'+n+' / 100</b></div>'+bar(Math.min(n,100));
    if (!n) throw new Error(source==="pilot"?
      "Нет пилотных данных. Выполни uv run python scripts/check_pilot.py --overwrite и нажми «Обновить».":
      "Рабочая база пуста или ещё не создана. Выбери «Пилот · JSON» или загрузи корпус через scripts/load_vacancies.py.");
    filters();
    draw();
    $("#workspace").hidden=false;
  } catch (error) {
    $("#message").textContent=error instanceof TypeError?"Связь с локальным сервером потеряна. Проверь терминал.":error.message;
    $("#message").hidden=false;
    $("#subtitle").textContent="Статистика недоступна";
  } finally {
    $("#refresh").disabled = $("#source").disabled = false;
  }
}

function reset() {
  for (const k of keys) $("#"+k).value="";
  query="";
  expanded=false;
  category="hard";
}
document.addEventListener("change",event=>{
  const id=event.target.id;
  if (id==="source") { reset(); refresh(); }
  else if (keys.includes(id)) { query=""; draw(); }
  else if (id==="category") { category=event.target.value; draw(); }
});
document.addEventListener("input",event=>{
  if (event.target.id==="query") {
    query=event.target.value;
    $("#content").innerHTML=vacancies(selected());
  }
});
document.addEventListener("click",event=>{
  const b=event.target.closest("button");
  if (!b) return;
  if (b.id==="refresh") return refresh();
  if (b.id==="close") return $("dialog").close();
  if (b.dataset.job) return showJob(b.dataset.job);
  if (b.id==="reset") reset();
  if (b.id==="expand") expanded=!expanded;
  if (b.dataset.tab) tab=b.dataset.tab;
  if (b.dataset.skill) {
    $("#skill").value=b.dataset.skill;
    query="";
    tab="list";
  }
  draw();
});
$("#source").value = offline || new URLSearchParams(location.search).get("source")==="pilot" ? "pilot" : "db";
if (offline) {
  $(".actions").hidden=true;
  $("footer").textContent="Автономный просмотр пилота. Для обновления данных запусти scripts/dashboard.py в проекте.";
}
refresh();
