const $ = (id) => document.getElementById(id);
let token = sessionStorage.getItem("alpha_token") || "";
let accounts = [], selectedAccount = null, selectedPeer = null;
let liveSocket = null, reconnectTimer = null, liveGeneration = 0;
let dialogCache = [];

function authHeaders(json=true){
  const headers={"Authorization":`Bearer ${token}`};
  if(json) headers["Content-Type"]="application/json";
  return headers;
}
async function api(url, options={}) {
  const isForm = options.body instanceof FormData;
  const response = await fetch(url,{
    ...options,
    headers:{...authHeaders(!isForm),...(options.headers||{})}
  });
  if(response.status===401){logout();throw new Error("نشست پنل منقضی شده است.");}
  const data = await response.json().catch(()=>({}));
  if(!response.ok) throw new Error(data.detail || "درخواست ناموفق بود.");
  return data;
}
function toast(message){
  const el=$("toast");el.textContent=message;el.classList.add("show");
  setTimeout(()=>el.classList.remove("show"),2800);
}
function showApp(){ $("login").classList.add("hidden");$("app").classList.remove("hidden"); }
function closeLive(){
  liveGeneration++;
  clearTimeout(reconnectTimer);
  if(liveSocket){try{liveSocket.close();}catch(_){}liveSocket=null;}
}
function logout(){
  closeLive();token="";sessionStorage.removeItem("alpha_token");
  $("app").classList.add("hidden");$("login").classList.remove("hidden");
}
$("login-form").addEventListener("submit",async e=>{
  e.preventDefault();$("login-error").textContent="";
  try{
    const r=await fetch("/api/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({username:$("username").value,password:$("password").value})});
    const d=await r.json();if(!r.ok)throw new Error(d.detail||"ورود ناموفق بود");
    token=d.access_token;sessionStorage.setItem("alpha_token",token);await initialize();
  }catch(err){$("login-error").textContent=err.message;}
});
$("logout").onclick=logout;
$("refresh").onclick=loadDialogs;
$("account-select").onchange=()=>{
  selectedAccount=Number($("account-select").value)||null;selectedPeer=null;
  closeLive();clearMessages();loadDialogs();
};
$("chat-search").oninput=filterDialogs;
$("send-form").addEventListener("submit",async e=>{
  e.preventDefault();
  const text=$("message-input").value.trim();
  if(!text||!selectedAccount||!selectedPeer)return;
  $("message-input").value="";
  try{
    await api("/api/web/send",{method:"POST",body:JSON.stringify({account_id:selectedAccount,peer_id:selectedPeer,text})});
    await loadMessages();
  }catch(err){toast(err.message);}
});
$("file-input").addEventListener("change",async()=>{
  const file=$("file-input").files?.[0];
  if(!file||!selectedAccount||!selectedPeer)return;
  const maxBytes=25*1024*1024;
  if(file.size>maxBytes){toast("حداکثر اندازه فایل ۲۵ مگابایت است.");$("file-input").value="";return;}
  const form=new FormData();
  form.append("account_id",String(selectedAccount));
  form.append("peer_id",String(selectedPeer));
  form.append("upload",file,file.name);
  toast("در حال ارسال فایل...");
  try{await api("/api/web/upload",{method:"POST",body:form});toast("فایل ارسال شد.");await loadMessages();}
  catch(err){toast(err.message);}
  finally{$("file-input").value="";}
});
function clearMessages(){
  $("messages").innerHTML='<div class="empty-state"><div class="empty-icon">✉</div><h2>گفتگو را انتخاب کن</h2></div>';
  $("message-input").disabled=true;$("file-input").disabled=true;
  $("send-form").querySelector("button").disabled=true;
  $("chat-title").textContent="گفتگویی انتخاب نشده";
}
async function initialize(){
  showApp();
  try{
    accounts=await api("/api/accounts");
    $("account-count").textContent=accounts.length;
    $("account-select").innerHTML=accounts.map(a=>`<option value="${a.id}">${escapeHtml(a.display_name||"حساب تلگرام")} · ${escapeHtml(a.phone||"")}</option>`).join("");
    selectedAccount=accounts.length?accounts[0].id:null;
    if(!accounts.length){
      $("account-select").innerHTML='<option>حسابی متصل نیست</option>';
      clearMessages();toast("برای افزودن حساب، ربات تلگرام را باز کن.");return;
    }
    $("account-select").value=selectedAccount;await loadDialogs();
  }catch(err){toast(err.message);}
}
async function loadDialogs(){
  if(!selectedAccount)return;
  try{const d=await api(`/api/web/dialogs?account_id=${selectedAccount}`);dialogCache=d.items||[];filterDialogs();}
  catch(err){toast(err.message);}
}
function filterDialogs(){
  const q=$("chat-search").value.toLowerCase();$("dialogs").innerHTML="";
  dialogCache.filter(x=>(x.title||"").toLowerCase().includes(q)||(x.last_message||"").toLowerCase().includes(q)).forEach(d=>{
    const b=document.createElement("button");b.className="dialog"+(String(d.peer_id)===String(selectedPeer)?" active":"");
    const avatar=document.createElement("span");avatar.className="avatar";avatar.textContent=(d.title||"?").trim().slice(0,1);
    const info=document.createElement("span");info.className="dialog-info";
    const title=document.createElement("strong");title.textContent=d.title;
    const last=document.createElement("small");last.textContent=d.last_message||"بدون پیام";
    info.append(title,last);b.append(avatar,info);b.onclick=()=>selectDialog(d);$("dialogs").append(b);
  });
}
async function selectDialog(d){
  selectedPeer=d.peer_id;closeLive();
  $("chat-title").textContent=d.title;
  $("chat-subtitle").textContent=d.username?"@"+d.username:"گفتگوی تلگرام";
  $("message-input").disabled=false;$("file-input").disabled=false;
  $("send-form").querySelector("button").disabled=false;
  filterDialogs();await loadMessages();connectLive();
}
function connectLive(){
  if(!selectedAccount||!selectedPeer||!token)return;
  closeLive();
  const generation=liveGeneration;
  const scheme=location.protocol==="https:"?"wss":"ws";
  const socket=new WebSocket(`${scheme}://${location.host}/api/web/live`);
  liveSocket=socket;
  socket.onopen=()=>socket.send(JSON.stringify({token,account_id:selectedAccount,peer_id:selectedPeer}));
  socket.onmessage=async event=>{
    if(generation!==liveGeneration)return;
    let data;try{data=JSON.parse(event.data);}catch(_){return;}
    if(data.type==="new_message"||data.type==="refresh_required"){
      await loadMessages(true);await loadDialogs();
    }
  };
  socket.onclose=()=>{
    if(generation!==liveGeneration||!selectedAccount||!selectedPeer)return;
    reconnectTimer=setTimeout(()=>connectLive(),2500);
  };
  socket.onerror=()=>{try{socket.close();}catch(_){}};
}
async function downloadMedia(messageId, filename){
  try{
    const url=`/api/web/media?account_id=${selectedAccount}&peer_id=${encodeURIComponent(selectedPeer)}&message_id=${messageId}`;
    const response=await fetch(url,{headers:authHeaders(false)});
    if(!response.ok){const d=await response.json().catch(()=>({}));throw new Error(d.detail||"دانلود ناموفق بود.");}
    const blob=await response.blob(), objectUrl=URL.createObjectURL(blob);
    const a=document.createElement("a");a.href=objectUrl;a.download=filename||`telegram-${messageId}`;
    document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(objectUrl);
  }catch(err){toast(err.message);}
}
async function loadMessages(silent=false){
  if(!selectedAccount||!selectedPeer)return;
  try{
    const d=await api(`/api/web/messages?account_id=${selectedAccount}&peer_id=${encodeURIComponent(selectedPeer)}`);
    const box=$("messages"),nearBottom=box.scrollHeight-box.scrollTop-box.clientHeight<130;
    box.innerHTML="";
    (d.items||[]).forEach(m=>{
      const bubble=document.createElement("div");bubble.className="bubble"+(m.outgoing?" out":"");
      if(m.text){const content=document.createElement("span");content.textContent=m.text;bubble.append(content);}
      if(m.has_media){
        const media=document.createElement("button");media.className="media-download";
        const size=m.media_size?` · ${formatBytes(m.media_size)}`:"";
        media.textContent=`⬇ ${m.media_name||"دانلود رسانه"}${size}`;
        media.onclick=()=>downloadMedia(m.id,m.media_name);bubble.append(media);
      }
      const time=document.createElement("time");time.textContent=m.date?new Date(m.date).toLocaleString("fa-IR"):"";bubble.append(time);box.append(bubble);
    });
    if(!d.items?.length)box.innerHTML='<div class="empty-state">پیامی برای نمایش وجود ندارد.</div>';
    if(nearBottom)box.scrollTop=box.scrollHeight;
  }catch(err){if(!silent)toast(err.message);}
}
function formatBytes(n){if(n<1024)return `${n} B`;if(n<1048576)return `${(n/1024).toFixed(1)} KB`;return `${(n/1048576).toFixed(1)} MB`;}
function escapeHtml(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
if(token)initialize();
