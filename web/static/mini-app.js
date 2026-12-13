const tg = window.Telegram?.WebApp;
const initData = tg?.initData || "";
const $ = id => document.getElementById(id);
if(tg){tg.ready();tg.expand();tg.setHeaderColor("#10151d");tg.setBackgroundColor("#0d1219");}
function status(text,error=false){$("status").textContent=text;$("status").style.color=error?"#ff7777":"#91a1b3";}
function show(step){["phone","code","password","done"].forEach(x=>$("step-"+x).classList.toggle("hidden",x!==step));}
async function request(path,payload){
  if(!initData)throw new Error("این صفحه باید از داخل ربات تلگرام باز شود.");
  const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({...payload,init_data:initData})});
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.detail||"عملیات ناموفق بود.");
  return d;
}
$("start").onclick=async()=>{
  const phone=$("phone").value.trim();if(!phone){status("شماره تلفن را وارد کن.",true);return;}
  $("start").disabled=true;status("در حال درخواست کد از تلگرام...");
  try{const d=await request("/api/mini/connect/start",{phone});show("code");status(d.message);}
  catch(e){status(e.message,true);}finally{$("start").disabled=false;}
};
$("verify-code").onclick=async()=>{
  const code=$("code").value.trim();if(!code){status("کد ورود را وارد کن.",true);return;}
  $("verify-code").disabled=true;status("در حال بررسی کد...");
  try{const d=await request("/api/mini/connect/code",{code});if(d.step==="password")show("password");else show("done");status(d.message);}
  catch(e){status(e.message,true);}finally{$("verify-code").disabled=false;}
};
$("verify-password").onclick=async()=>{
  const password=$("twofa").value;if(!password){status("رمز دومرحله‌ای را وارد کن.",true);return;}
  $("verify-password").disabled=true;status("در حال تأیید رمز دومرحله‌ای...");
  try{const d=await request("/api/mini/connect/password",{password});show("done");status(d.message);}
  catch(e){status(e.message,true);}finally{$("verify-password").disabled=false;}
};
$("cancel").onclick=async()=>{try{await request("/api/mini/connect/cancel",{});}catch(_){}status("فرایند اتصال لغو شد.");if(tg)tg.close();};
$("close").onclick=()=>{if(tg)tg.close();};
