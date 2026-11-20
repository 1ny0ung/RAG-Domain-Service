const el = id => document.getElementById(id);
let session = sessionStorage.getItem("finlens-session") || crypto.randomUUID();
sessionStorage.setItem("finlens-session",session);
let editing;
function node(tag,text,cls) {
  const item=document.createElement(tag);
  if(text != null) item.textContent=text;
  if(cls) item.className=cls;
  return item;
}
function action(label,fn) {
  const b=node("button",label);
  b.type="button";
  b.onclick=async()=>{try{await fn();}catch(e){el("notice").textContent=e.message;}};
  return b;
}
async function api(path,method="GET",body) {
  const res=await fetch("/api/"+path,{method,headers:{"Content-Type":"application/json"},body:body && JSON.stringify(body)});
  if(!res.ok){const error=await res.json().catch(()=>({}));throw Error(error.detail || "요청에 실패했습니다.");}
  return res.status===204 ? null : res.json();
}
const stages={analyze:"요청 분석",plan:"호출 계획",execute:"Tool 실행",judge:"조건 판단",respond:"답변"};
function timeline(events){
  const details=node("details"), ol=node("ol");
  details.append(node("summary","실행 단계와 Tool 이력"),ol);
  for(const e of events){
    let t;
    if(e.kind==="stage.start") t=stages[e.stage]+" 시작";
    if(e.kind==="decision") t=e.mode+" · "+e.reason;
    if(e.kind==="plan") t="호출 계획 · "+(e.tools.join(" → ") || "Tool 없음");
    if(e.kind==="tool.request") t=e.tool+" 요청";
    if(e.kind==="tool.response") t=e.tool+" · "+(e.ok?"성공":e.code)+" · "+e.elapsed_ms+" ms";
    if(e.kind==="cache.hit") t=e.tool+" 기존 결과 사용";
    if(e.kind==="replan") t="재계획 · "+e.channel+" · "+e.reason;
    if(e.kind==="evaluation") t="실행 진단 · "+e.status+" "+(e.diagnosis || e.reasons.join(", "));
    if(t) ol.append(node("li",t,e.kind==="replan"?"retry":""));
  }
  return details;
}
function openEditor(p,review){
  editing=p;
  el("selected").textContent=p.product_name;
  const local=iso=>iso ? new Date(new Date(iso).getTime()+9*3600000).toISOString().slice(0,16) : "";
  el("start").value=local(p.review_at || review);
  el("end").value=local(p.end_at);
  el("editError").textContent="";
  el("editor").showModal();
}
el("cancel").onclick=()=>el("editor").close();
el("edit").onsubmit=async e=>{
  e.preventDefault();
  const payload={};
  for(const k of ["company_code","product_code","product_type","product_name","disclosure_month"]) payload[k]=editing[k];
  payload.review_at=el("start").value+":00+09:00";
  payload.end_at=el("end").value+":00+09:00";
  try {
    const saved=await api(editing.id?"plans/"+editing.id:"plans",editing.id?"PUT":"POST",payload);
    el("editor").close();
    await tab("plans");
    el("notice").textContent=saved.overlaps.length?"저장했습니다. 시간이 겹치는 일정 · "+saved.overlaps.map(x=>x.product_name).join(", "):"일정을 저장했습니다.";
  } catch(err){el("editError").textContent=err.message;}
};
function renderReply(message,r){
  const block=node("article");
  block.append(node("small",r.mode),node("h2",message),node("p",r.answer));
  const cards=node("div",null,"cards");
  for(const p of r.accepted){
    const card=node("article");
    card.append(node("small",p.company_name),node("h2",p.product_name),node("div",p.base_rate+"%","rate"),
      node("p","가입 대상 · "+(p.join_member || "확인 필요")),node("p","우대조건 · "+(p.preferential_conditions || "미공시")));
    if(p.company.homepage || p.company.call_center) card.append(node("p",[p.company.homepage,p.company.call_center].filter(Boolean).join(" · ")));
    card.append(action("검토 일정 잡기",()=>openEditor(p,r.conditions.review_at)));cards.append(card);
  }
  block.append(cards);
  if(r.excluded.length){
    const d=node("details");d.append(node("summary","제외·확인 필요 "+r.excluded.length+"건"));
    for(const p of r.excluded) d.append(node("p",p.product+" · "+p.reason));
    block.append(d);
  }
  if(r.basis.source) block.append(node("small","자료 · 금융감독원 "+r.basis.source));
  block.append(timeline(r.events));
  el("conversation").prepend(block);
}
el("ask").onsubmit=async e=>{
  e.preventDefault();
  const message=el("message").value.trim();
  if(!message) return;
  const submit=e.target.querySelector(".primary");
  submit.disabled=true; el("new").disabled=true;el("status").textContent="조건을 분석하고 있습니다…";
  try{const r=await api("chat","POST",{message,session_id:session});renderReply(message,r);el("status").textContent="조회 완료";el("message").value="";}
  catch(err){el("status").textContent=err.message;}
  finally{submit.disabled=false;el("new").disabled=false;}
};
el("new").onclick=()=>{session=crypto.randomUUID();sessionStorage.setItem("finlens-session",session);el("conversation").replaceChildren();el("status").textContent="새 대화를 시작했습니다.";};
async function tab(name){
  for(const id of ["chat","plans","logs"]) el(id).hidden=id!==name;
  document.querySelectorAll("[data-tab]").forEach(b=>b.setAttribute("aria-current",String(b.dataset.tab===name)));
  el("notice").textContent="";
  if(name==="plans"){
    const list=await api("plans");el("calendar").replaceChildren();
    if(!list.length) el("calendar").append(node("p","저장한 검토 일정이 없습니다."));
    for(const p of list){
      const row=node("article");row.append(node("h2",p.product_name),node("p",p.review_at.slice(0,16).replace("T"," ")+" ~ "+p.end_at.slice(0,16).replace("T"," ")+" (한국)"),
        action("상세·수정",async()=>openEditor(await api("plans/"+p.id))),
        action("삭제",async()=>{if(confirm("이 검토 일정을 삭제할까요?")){await api("plans/"+p.id,"DELETE");await tab("plans");}}));el("calendar").append(row);
    }
  }
  if(name==="logs"){
    el("logdetail").replaceChildren();el("history").replaceChildren();
    const logs=await api("logs");if(!logs.length) el("history").append(node("p","기록된 대화가 없습니다."));
    for(const l of logs){
      const row=node("article");row.append(node("p",l.last_at+" · 이벤트 "+l.count+"건"),action("기록 보기",async()=>{
        const detail=timeline(await api("logs/"+l.session_id));detail.open=true;el("logdetail").replaceChildren(detail);
      }),action("기록 삭제",async()=>{if(confirm("이 대화의 실행 기록을 삭제할까요?")){await api("logs/"+l.session_id,"DELETE");await tab("logs");}}));el("history").append(row);
    }
  }
}
document.querySelectorAll("[data-tab]").forEach(b=>b.onclick=()=>tab(b.dataset.tab).catch(err=>el("notice").textContent=err.message));
tab("chat");
