const $ = id => document.getElementById(id);
let token=sessionStorage.getItem("alpha_token")||"",accounts=[],selectedAccount=null,selectedPeer=null;
let liveSocket=null,reconnectTimer=null,liveGeneration=0,dialogCache=[],showArchived=false;
function authHeaders(json=true){const h={Authorization:`Bearer ${token}`};if(json)h["Content-Type"]="application/json";return h;}
async function api(url,options={}){const form=options.body instanceof FormData;const r=await fetch(url,{...options,headers:{...authHeaders(!form),...(options.headers||{})}});if(r.status===401){logout();throw Error("نشست پنل منقضی شده است.");}const d=await r.json().catch(()=>({}));if(!r.ok)throw Error(d.detail||"درخواست ناموفق بود.");return d;}
function toast(m){const e=$("toast");e.textContent=m;e.classList.add("show");clearTimeout(toast.timer);toast.timer=setTimeout(()=>e.classList.remove("show"),3200);}
function closeLive(){liveGeneration++;clearTimeout(reconnectTimer);if(liveSocket){try{liveSocket.close();}catch{}liveSocket=null;}}
function logout(){closeLive();token="";sessionStorage.removeItem("alpha_token");$("app").classList.add("hidden");$("login").classList.remove("hidden");}
function showApp(){$("login").classList.add("hidden");$("app").classList.remove("hidden");}
$("login-form").addEventListener("submit",async e=>{e.preventDefault();$("login-error").textContent="";try{const r=await fetch("/api/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({username:$("username").value,password:$("password").value})});const d=await r.json();if(!r.ok)throw Error(d.detail||"ورود ناموفق بود");token=d.access_token;sessionStorage.setItem("alpha_token",token);await initialize();}catch(err){$("login-error").textContent=err.message;}});
$("logout").onclick=logout;$("refresh").onclick=loadDialogs;
$("account-select").onchange=()=>{selectedAccount=Number($("account-select").value)||null;selectedPeer=null;closeLive();clearMessages();loadDialogs();loadBackupPanel();};
$("chat-search").oninput=renderDialogs;
$("tab-inbox").onclick=()=>switchFolder(false);$("tab-archive").onclick=()=>switchFolder(true);
$("mobile-back").onclick=()=>$("app").classList.remove("chat-open");
$("profile-open").onclick=$("profile-open-top").onclick=openProfile;$("profile-close").onclick=()=>$("profile-dialog").close();
function switchFolder(archived){showArchived=archived;selectedPeer=null;closeLive();clearMessages();$("tab-inbox").classList.toggle("active",!archived);$("tab-archive").classList.toggle("active",archived);loadDialogs();}
async function initialize(){showApp();try{accounts=await api("/api/accounts");$("account-count").textContent=accounts.length;$("account-select").innerHTML=accounts.map(a=>`<option value="${a.id}">${escapeHtml(a.display_name||"حساب تلگرام")} · ${escapeHtml(a.phone||"")}</option>`).join("");selectedAccount=accounts.length?accounts[0].id:null;if(!accounts.length){$("account-select").innerHTML='<option>حسابی متصل نیست</option>';clearMessages();toast("برای افزودن حساب، ربات تلگرام را باز کن.");return;}$("account-select").value=selectedAccount;await loadDialogs();await loadBackupPanel();}catch(e){toast(e.message);}}
async function loadDialogs(){if(!selectedAccount)return;try{const d=await api(`/api/web/dialogs?account_id=${selectedAccount}&archived=${showArchived}`);dialogCache=d.items||[];renderDialogs();}catch(e){toast(e.message);}}
function renderDialogs(){const q=$("chat-search").value.trim().toLocaleLowerCase();const box=$("dialogs");box.innerHTML="";const filtered=dialogCache.filter(x=>(x.title||"").toLocaleLowerCase().includes(q)||(x.username||"").toLocaleLowerCase().includes(q)||(x.last_message||"").toLocaleLowerCase().includes(q));if(!filtered.length){box.innerHTML='<div class="empty-list">گفتگویی در این بخش پیدا نشد.</div>';return;}filtered.forEach(d=>{const b=document.createElement("button");b.className="dialog"+(String(d.peer_id)===String(selectedPeer)?" active":"");const avatar=document.createElement("span");avatar.className="avatar";avatar.textContent=(d.title||"?").trim().slice(0,1);const info=document.createElement("span");info.className="dialog-info";const title=document.createElement("strong");title.textContent=d.title;const sub=document.createElement("small");sub.textContent=(d.username?"@"+d.username+" · ":"")+(d.last_message||"بدون پیام");info.append(title,sub);b.append(avatar,info);if(d.unread_count){const n=document.createElement("span");n.className="unread";n.textContent=d.unread_count;b.append(n);}b.onclick=()=>selectDialog(d);box.append(b);});}
async function selectDialog(d){selectedPeer=String(d.peer_id);closeLive();$("chat-title").textContent=d.title;$("chat-subtitle").textContent=d.username?"@"+d.username:(d.is_group?"گروه / کانال":"گفتگوی خصوصی");$("message-input").disabled=false;$("file-input").disabled=false;$("send-form").querySelector("button").disabled=false;$("app").classList.add("chat-open");renderDialogs();await loadMessages();connectLive();}
function connectLive(){if(!selectedAccount||!selectedPeer||!token)return;closeLive();const generation=liveGeneration,scheme=location.protocol==="https:"?"wss":"ws";const ws=new WebSocket(`${scheme}://${location.host}/api/web/live`);liveSocket=ws;ws.onopen=()=>ws.send(JSON.stringify({token,account_id:selectedAccount,peer_id:selectedPeer}));ws.onmessage=async e=>{if(generation!==liveGeneration)return;let d;try{d=JSON.parse(e.data)}catch{return}if(d.type==="new_message"||d.type==="refresh_required"){await loadMessages(true);await loadDialogs();}};ws.onclose=()=>{if(generation===liveGeneration&&selectedAccount&&selectedPeer)reconnectTimer=setTimeout(connectLive,3000);};ws.onerror=()=>{try{ws.close()}catch{}};}
function clearMessages(){$("messages").innerHTML='<div class="empty-state"><div class="empty-icon">✉</div><h2>گفتگو را انتخاب کن</h2></div>';$ ("message-input").disabled=true;$("file-input").disabled=true;$("send-form").querySelector("button").disabled=true;$("chat-title").textContent="گفتگویی انتخاب نشده";$("chat-subtitle").textContent="یک گفتگو را انتخاب کن";$("app").classList.remove("chat-open");}
async function loadMessages(silent=false){if(!selectedAccount||!selectedPeer)return;try{const d=await api(`/api/web/messages?account_id=${selectedAccount}&peer_id=${encodeURIComponent(selectedPeer)}`);const box=$("messages"),near=box.scrollHeight-box.scrollTop-box.clientHeight<140;box.innerHTML="";(d.items||[]).forEach(m=>{const b=document.createElement("div");b.className="bubble"+(m.outgoing?" out":"");if(m.text){const t=document.createElement("span");t.textContent=m.text;b.append(t);}if(m.has_media){const a=document.createElement("button");a.className="media-download";a.textContent=`⬇ ${m.media_name||"دانلود رسانه"}${m.media_size?" · "+formatBytes(m.media_size):""}`;a.onclick=()=>downloadMedia(m.id,m.media_name);b.append(a);}const tm=document.createElement("time");tm.textContent=m.date?new Date(m.date).toLocaleString("fa-IR"):"";b.append(tm);box.append(b);});if(!d.items?.length)box.innerHTML='<div class="empty-state">پیامی برای نمایش وجود ندارد.</div>';if(near)box.scrollTop=box.scrollHeight;}catch(e){if(!silent)toast(e.message);}}
$("send-form").addEventListener("submit",async e=>{e.preventDefault();const input=$("message-input"),text=input.value.trim();if(!text||!selectedAccount||!selectedPeer)return;const btn=$("send-form").querySelector("button");btn.disabled=true;try{await api("/api/web/send",{method:"POST",body:JSON.stringify({account_id:selectedAccount,peer_id:selectedPeer,text})});input.value="";await loadMessages(true);await loadDialogs();}catch(err){toast(err.message);}finally{btn.disabled=false;input.focus();}});
$("file-input").addEventListener("change",async()=>{const f=$("file-input").files?.[0];if(!f||!selectedAccount||!selectedPeer)return;const form=new FormData();form.append("account_id",String(selectedAccount));form.append("peer_id",selectedPeer);form.append("upload",f,f.name);toast("در حال ارسال فایل...");try{await api("/api/web/upload",{method:"POST",body:form});toast("فایل ارسال شد.");await loadMessages(true);}catch(e){toast(e.message);}finally{$("file-input").value="";}});
async function downloadMedia(id,name){try{const r=await fetch(`/api/web/media?account_id=${selectedAccount}&peer_id=${encodeURIComponent(selectedPeer)}&message_id=${id}`,{headers:authHeaders(false)});if(!r.ok){const d=await r.json().catch(()=>({}));throw Error(d.detail||"دانلود ناموفق بود.");}const u=URL.createObjectURL(await r.blob()),a=document.createElement("a");a.href=u;a.download=name||`telegram-${id}`;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),1000);}catch(e){toast(e.message);}}
async function openProfile(){if(!selectedAccount)return toast("حسابی انتخاب نشده است.");try{const p=await api(`/api/web/profile?account_id=${selectedAccount}`);$("profile-first").value=p.first_name||"";$("profile-last").value=p.last_name||"";$("profile-username").value=p.username||"";$("profile-about").value=p.about||"";$("profile-meta").textContent=`شماره: ${p.phone?"+"+p.phone:"نامشخص"} · شناسه: ${p.id}`;$("profile-dialog").showModal();}catch(e){toast(e.message);}}
$("profile-form").addEventListener("submit",async e=>{e.preventDefault();try{await api(`/api/web/profile?account_id=${selectedAccount}`,{method:"PUT",body:JSON.stringify({first_name:$("profile-first").value,last_name:$("profile-last").value,username:$("profile-username").value,about:$("profile-about").value})});toast("پروفایل ذخیره شد.");$("profile-dialog").close();await initialize();}catch(e){toast(e.message);}});
if($("profile-photo"))$("profile-photo").addEventListener("change",async()=>{const file=$("profile-photo").files?.[0];if(!file)return;const form=new FormData();form.append("account_id",String(selectedAccount));form.append("upload",file,file.name);try{await api("/api/web/profile/photo",{method:"POST",body:form});toast("تصویر پروفایل تغییر کرد.");}catch(e){toast(e.message);}finally{$("profile-photo").value="";}});
$("password-save").onclick=async()=>{const current=$("password-current").value,newp=$("password-new").value;if(!current||!newp)return toast("رمز فعلی و رمز جدید را وارد کن.");try{await api(`/api/web/password?account_id=${selectedAccount}`,{method:"PUT",body:JSON.stringify({current_password:current,new_password:newp,hint:$("password-hint").value})});toast("رمز دومرحله‌ای تغییر کرد.");$("password-current").value="";$("password-new").value="";$("password-hint").value="";}catch(e){toast(e.message);}};
function formatBytes(n){return n<1024?`${n} B`:n<1048576?`${(n/1024).toFixed(1)} KB`:`${(n/1048576).toFixed(1)} MB`;}
function escapeHtml(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
if(token)initialize();
// ALPHA CYBER BACKUP CENTER
const backupStatusText={queued:"در صف",running:"در حال اجرا",completed:"موفق",failed:"ناموفق"};
function safeDate(v){try{return v?new Date(v).toLocaleString("fa-IR"):"—"}catch{return "—"}}
function makeActionButton(label,cls,handler){const b=document.createElement("button");b.type="button";b.className=cls;b.textContent=label;b.addEventListener("click",handler);return b;}
async function loadBackupPanel(){
 if(!token)return;
 try{
  const [runs,files]=await Promise.all([api("/api/backups?limit=100"),api("/api/archives")]);
  const rr=(runs||[]).filter(x=>!selectedAccount||Number(x.account_id)===Number(selectedAccount));
  const ff=(files||[]).filter(x=>(!selectedAccount||Number(x.account_id)===Number(selectedAccount)) && String(x.filename||"").toLowerCase().endsWith(".html"));
  const active=rr.find(x=>x.status==="running"||x.status==="queued");
  $("backup-state").textContent=active?backupStatusText[active.status]:"SYSTEM READY";
  $("backup-state").className="backup-state "+(active?"is-running":"");
  const latest=rr[0];
  $("backup-summary").textContent=latest?`آخرین اجرا: ${backupStatusText[latest.status]||latest.status} | ${Number(latest.messages_count||0).toLocaleString("fa-IR")} پیام | ${Number(latest.contacts_count||0).toLocaleString("fa-IR")} مخاطب | ${safeDate(latest.completed_at||latest.created_at)}${latest.error_message?" | خطا: "+latest.error_message:""}`:"هیچ اجرای بک‌آپی ثبت نشده است.";
  const runsBox=$("backup-runs");runsBox.replaceChildren();
  rr.forEach(r=>{
   const item=document.createElement("div");item.className="backup-run";
   const top=document.createElement("div");top.className="backup-run-main";
   const dot=document.createElement("span");dot.className="run-dot "+r.status;
   const title=document.createElement("strong");title.textContent=`RUN_${String(r.id).padStart(4,"0")} · ${backupStatusText[r.status]||r.status}`;
   const meta=document.createElement("small");meta.textContent=`${Number(r.messages_count||0).toLocaleString("fa-IR")} پیام · ${Number(r.contacts_count||0).toLocaleString("fa-IR")} مخاطب · ${safeDate(r.created_at)}`;
   top.append(dot,title,meta);item.append(top);
   if(r.error_message){const err=document.createElement("div");err.className="backup-error";err.textContent=r.error_message;item.append(err);}
   if(!["running","queued"].includes(r.status))item.append(makeActionButton("حذف بک‌آپ","danger-btn",async()=>{
    if(!confirm(`بک‌آپ #${r.id} و تمام فایل‌های وابسته حذف شوند؟ این کار برگشت‌پذیر نیست.`))return;
    try{await api(`/api/backups/${r.id}`,{method:"DELETE"});toast("بک‌آپ و فایل‌های وابسته حذف شدند.");await loadBackupPanel();}catch(e){toast(e.message);}
   }));
   runsBox.append(item);
  });
  const filesBox=$("backup-files");filesBox.replaceChildren();
  if(!ff.length){const empty=document.createElement("div");empty.className="backup-empty";empty.textContent="فایل آرشیوی وجود ندارد.";filesBox.append(empty);}
  ff.forEach(f=>{
   const item=document.createElement("div");item.className="backup-file";
   const info=document.createElement("div");info.className="backup-file-info";
   const name=document.createElement("strong");name.textContent=f.filename;
   const meta=document.createElement("small");meta.textContent=`${formatBytes(Number(f.size_bytes)||0)} · ${safeDate(f.created_at)} · RUN_${f.backup_id}`;info.append(name,meta);
   const actions=document.createElement("div");actions.className="backup-file-actions";
   actions.append(makeActionButton("دانلود","secondary",()=>downloadArchive(f.id,f.filename)));
   actions.append(makeActionButton("×","danger-icon",async()=>{if(!confirm(`فایل ${f.filename} حذف شود؟`))return;try{await api(`/api/archives/${f.id}`,{method:"DELETE"});toast("فایل حذف شد.");await loadBackupPanel();}catch(e){toast(e.message);}}));
   item.append(info,actions);filesBox.append(item);
  });
 }catch(e){$("backup-summary").textContent="خطا در دریافت اطلاعات: "+e.message;}
}
async function startBackup(all=false){
 if(!selectedAccount&&!all)return toast("ابتدا حساب متصل را انتخاب کن.");
 const btn=all?$("backup-all"):$("backup-current");btn.disabled=true;btn.textContent="در حال شروع...";
 try{const result=await api("/api/backups",{method:"POST",body:JSON.stringify(all?{all_accounts:true}:{account_id:selectedAccount})});toast(result.message||"درخواست ثبت شد.");await loadBackupPanel();let n=0;const poll=async()=>{await loadBackupPanel();n++;if(n<180&&["در حال اجرا","در صف"].includes($("backup-state").textContent))setTimeout(poll,5000);};setTimeout(poll,2000);}
 catch(e){toast("شروع بک‌آپ ناموفق بود: "+e.message);}
 finally{btn.disabled=false;btn.textContent=all?"بک‌آپ همه حساب‌ها":"بک‌آپ این حساب";}
}
async function downloadArchive(id,filename){
 try{const r=await fetch(`/api/archives/${id}/download`,{headers:authHeaders(false)});if(!r.ok){const d=await r.json().catch(()=>({}));throw Error(d.detail||"دانلود فایل ناموفق بود.");}const url=URL.createObjectURL(await r.blob()),a=document.createElement("a");a.href=url;a.download=filename||`alpha-archive-${id}`;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1500);}
 catch(e){toast(e.message);}
}
$("backup-current").addEventListener("click",()=>startBackup(false));
$("backup-all").addEventListener("click",()=>startBackup(true));
$("backup-refresh").addEventListener("click",loadBackupPanel);
