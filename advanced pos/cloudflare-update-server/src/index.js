const VERSION_RE = /^\d{1,4}\.\d{1,4}\.\d{1,4}$/;
const SHA_RE = /^[0-9a-f]{64}$/;
const MAX_PACKAGE_BYTES = 100 * 1024 * 1024;
const KV_CHUNK_BYTES = 20 * 1024 * 1024;
const RELEASE_CHUNK_PREFIX = "release:chunk:";
const TOKEN_DAYS = 7;
const STALE_DAYS = 7;
// Public verification key only. The matching private signing key remains offline.
const RELEASE_SIGNING_PUBLIC_KEY = "JuHunfSzYe5RB0hKLiF3doZ9cw7df9s/QSZm3Z4m38c=";

const STYLE = `<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<title>POS Update Server</title><style>
body{font:18px system-ui,Arial;max-width:1100px;margin:auto;padding:12px}h2{color:#14532d}a{color:#0b5ed7;text-decoration:none}
button{font-size:16px;padding:8px 16px;border:0;border-radius:6px;background:#1a7f37;color:white;cursor:pointer}
button.warn{background:#c62828}input,textarea{font:16px system-ui;padding:8px;border:1px solid #999;border-radius:6px}
table{border-collapse:collapse;width:100%}th{background:#eee;text-align:left}td,th{border:1px solid #ccc;padding:8px}.wrap{overflow:auto}
.nav{background:#14532d;margin:-12px -12px 14px;padding:10px 12px}.nav a{color:white;margin-right:16px}
.ok{color:#1a7f37}.bad{color:#c62828}.mid{color:#b45309}.box{background:#f3f4f6;padding:12px;border-radius:6px}
code{background:#eee;padding:2px 5px;border-radius:4px;word-break:break-all}
</style>`;
const NAV = `<div class="nav"><a href="/">Shops</a><a href="/releases">Releases</a><a href="/tokens">Registration tokens</a><a href="/logout">Logout</a></div>`;

function json(data, status = 200, headers = {}) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", ...headers } });
}
function html(body, status = 200, headers = {}) {
  return new Response(body, { status, headers: { "content-type": "text/html; charset=utf-8", ...headers } });
}
function redirect(path, headers = {}) { return new Response(null, { status: 303, headers: { location: path, ...headers } }); }
function esc(x) { return String(x ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function cookieMap(request) {
  return Object.fromEntries((request.headers.get("Cookie") || "").split(";").map(x => x.trim()).filter(Boolean).map(x => {
    const i = x.indexOf("="); return [decodeURIComponent(x.slice(0, i)), decodeURIComponent(x.slice(i + 1))];
  }));
}
function setCookie(name, value, maxAge, httpOnly = true) {
  return `${name}=${encodeURIComponent(value)}; Path=/; Max-Age=${maxAge}; Secure; SameSite=Lax${httpOnly ? "; HttpOnly" : ""}`;
}
function b64u(bytes) { let s = ""; for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b); return btoa(s).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/g,""); }
function fromB64(s) {
  const raw=String(s).replace(/-/g,"+").replace(/_/g,"/").replace(/\s/g,"").replace(/=+$/g,"");
  if(!/^[A-Za-z0-9+/]*$/.test(raw)||raw.length%4===1)throw new TypeError("Invalid base64 data");
  const padded=raw+"=".repeat((4-raw.length%4)%4);
  return Uint8Array.from(atob(padded),c=>c.charCodeAt(0));
}
function b64urlDecode(s) { return fromB64(s); }
async function digest(text) { const b=new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(text))); return [...b].map(x=>x.toString(16).padStart(2,"0")).join(""); }
async function hexDigest(data) { const b = new Uint8Array(await crypto.subtle.digest("SHA-256", data)); return [...b].map(x=>x.toString(16).padStart(2,"0")).join(""); }
function equal(a,b) { if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false; let n=0; for(let i=0;i<a.length;i++) n |= a.charCodeAt(i)^b.charCodeAt(i); return n===0; }
function versionKey(v) { return v.split(".").map(Number); }
function newer(a,b) { const x=versionKey(a), y=versionKey(b); for(let i=0;i<3;i++){if(x[i]!==y[i])return x[i]>y[i];} return false; }
function isoNow() { return new Date().toISOString().replace(/\.\d{3}Z$/, "Z"); }
function formPage(title, body, csrf, showNav=false) { return STYLE + (showNav ? NAV : "") + `<h2>${esc(title)}</h2>${body}`; }
function csrfField(token) { return `<input type="hidden" name="csrf" value="${esc(token)}">`; }
function dt(v) { return v ? `${esc(v)} UTC` : "-"; }
async function csrfToken(request, env) {
  const c = cookieMap(request).csrf;
  return c && await validCsrfCookie(c, env) ? c : randomHex(16);
}
function randomHex(bytes) { return [...crypto.getRandomValues(new Uint8Array(bytes))].map(x=>x.toString(16).padStart(2,"0")).join(""); }
async function validCsrfCookie(value, env) { return /^[a-f0-9]{32}$/.test(value); }
function csrfCookie(token) { return setCookie("csrf", token, 86400, false); }

async function sessionToken(username, env) {
  const payload = b64u(new TextEncoder().encode(JSON.stringify({u:username, exp:Date.now()+12*60*60*1000})));
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(env.SESSION_SECRET), {name:"HMAC",hash:"SHA-256"}, false, ["sign"]);
  const sig = b64u(await crypto.subtle.sign("HMAC",key,new TextEncoder().encode(payload)));
  return `${payload}.${sig}`;
}
async function sessionUser(request, env) {
  const token = cookieMap(request).session || ""; const parts=token.split("."); if(parts.length!==2)return null;
  const key=await crypto.subtle.importKey("raw",new TextEncoder().encode(env.SESSION_SECRET),{name:"HMAC",hash:"SHA-256"},false,["verify"]);
  try {
    if(!await crypto.subtle.verify("HMAC",key,b64urlDecode(parts[1]),new TextEncoder().encode(parts[0])))return null;
    const p=JSON.parse(new TextDecoder().decode(b64urlDecode(parts[0]))); return p.exp>Date.now()?p.u:null;
  } catch { return null; }
}
async function csrfOkay(request, form, env) {
  const token=form.get("csrf") || "", cookie=cookieMap(request).csrf || "";
  return await validCsrfCookie(cookie,env) && equal(token,cookie);
}
async function adminCount(env) { const r=await env.DB.prepare("SELECT COUNT(*) AS n FROM admin_users").first(); return r?.n || 0; }
function pageResponse(body, csrf, status=200) { return html(body,status,{"set-cookie":csrfCookie(csrf),"cache-control":"no-store"}); }
async function adminPage(request, env, title, body, status=200) {
  const csrf=await csrfToken(request,env); return pageResponse(formPage(title,body,csrf),csrf,status);
}
async function pbkdf2(password, salt) {
  const key=await crypto.subtle.importKey("raw",new TextEncoder().encode(password),"PBKDF2",false,["deriveBits"]);
  const out=await crypto.subtle.deriveBits({name:"PBKDF2",salt:b64urlDecode(salt),iterations:100000,hash:"SHA-256"},key,256);
  return b64u(out);
}
async function requireForm(request) { return await request.formData(); }
async function latestRelease(env) {
  const rows=(await env.DB.prepare("SELECT version,notes,sha256,size,signature FROM releases WHERE status='active'").all()).results || [];
  rows.sort((a,b)=>newer(b.version,a.version)?1:newer(a.version,b.version)?-1:0); return rows[0] || null;
}
function getIp(request) { return request.headers.get("CF-Connecting-IP") || "unknown"; }
async function isLimited(env, kind, ip) {
  const key=`rate:${await digest(`${kind}:${ip}`)}`, value=await env.PACKAGES.get(key,"json");
  return Boolean(value && value.expires>Date.now() && value.count>=5);
}
async function recordFailure(env, kind, ip) {
  const key=`rate:${await digest(`${kind}:${ip}`)}`, value=await env.PACKAGES.get(key,"json"), valid=value&&value.expires>Date.now();
  await env.PACKAGES.put(key,JSON.stringify({count:valid?value.count+1:1,expires:Date.now()+300000}),{expirationTtl:300});
}
async function clearFailures(env, kind, ip) { await env.PACKAGES.delete(`rate:${await digest(`${kind}:${ip}`)}`); }

async function verifyRelease(env, version, hash, signature) {
  try {
    const publicBytes=fromB64(RELEASE_SIGNING_PUBLIC_KEY); const sig=fromB64(signature);
    const key=await crypto.subtle.importKey("raw",publicBytes,{name:"Ed25519"},false,["verify"]);
    const message=new TextEncoder().encode(`pos-release:v1:${version}:${hash}`);
    return await crypto.subtle.verify({name:"Ed25519"},key,sig,message);
  } catch { return false; }
}
async function apiAuth(request, env) {
  const header=request.headers.get("Authorization") || ""; if(!header.startsWith("Bearer "))return null;
  const value=header.slice(7), dot=value.indexOf("."); if(dot<0)return null;
  const iid=value.slice(0,dot), secret=value.slice(dot+1); if(!/^[0-9a-f-]{36}$/.test(iid))return null;
  const row=await env.DB.prepare("SELECT * FROM installations WHERE installation_id=?").bind(iid).first();
  if(!row || row.status!=="active" || !equal(row.secret_hash,await digest(secret)))return null;
  return row;
}
function jsonBody(request) { return request.json().catch(()=>({})); }

async function setupPage(request, env) {
  if(await adminCount(env)>0)return redirect("/login");
  const csrf=await csrfToken(request,env); const form=`<p>Create the update-server administrator. Keep the setup key private.</p><form method="post">${csrfField(csrf)}
    Setup key: <input type="password" name="setup_key" required><br><br>Username: <input name="username" required><br><br>
    Password (12+ characters): <input type="password" name="password" required><br><br><button>Create administrator</button></form>`;
  if(request.method==="GET")return pageResponse(formPage("First-time setup",form,csrf),csrf);
  const data=await requireForm(request); if(!await csrfOkay(request,data,env))return new Response("Bad request",{status:400});
  const username=String(data.get("username")||"").trim(), password=String(data.get("password")||"");
  if(!equal(String(data.get("setup_key")||""),env.ADMIN_SETUP_KEY))return pageResponse(formPage("First-time setup",`<p class="bad">Wrong setup key.</p>${form}`,csrf),csrf,403);
  if(!/^[A-Za-z0-9_.-]{3,50}$/.test(username)||password.length<12)return pageResponse(formPage("First-time setup",`<p class="bad">Use a valid username and a password of at least 12 characters.</p>${form}`,csrf),csrf,400);
  const salt=b64u(crypto.getRandomValues(new Uint8Array(16))), hash=await pbkdf2(password,salt);
  await env.DB.prepare("INSERT INTO admin_users(username,password_salt,password_hash,created_at) VALUES(?,?,?,?)").bind(username,salt,hash,isoNow()).run();
  return redirect("/login",{"set-cookie":csrfCookie(csrf)});
}
async function loginPage(request, env) {
  if(await adminCount(env)===0)return redirect("/setup");
  const csrf=await csrfToken(request,env); let message="";
  if(request.method==="POST") {
    const data=await requireForm(request); if(!await csrfOkay(request,data,env))return new Response("Bad request",{status:400});
    const username=String(data.get("username")||""), password=String(data.get("password")||""), ip=getIp(request);
    if(await isLimited(env,"login",ip))return new Response("Too many wrong attempts. Wait 5 minutes.",{status:429});
    const row=await env.DB.prepare("SELECT username,password_salt,password_hash FROM admin_users WHERE username=?").bind(username).first();
    const got=row?await pbkdf2(password,row.password_salt):await pbkdf2(password,"AAAAAAAAAAAAAAAAAAAAAA");
    if(row && equal(got,row.password_hash)){await clearFailures(env,"login",ip);return redirect("/",{"set-cookie":setCookie("session",await sessionToken(username,env),43200)});}
    await recordFailure(env,"login",ip);
    message="Wrong username or password.";
  }
  const body=`${message?`<p class="bad">${esc(message)}</p>`:""}<form method="post">${csrfField(csrf)}Username: <input name="username" required><br><br>Password: <input type="password" name="password" required><br><br><button>Log in</button></form>`;
  return pageResponse(formPage("Update server login",body,null),csrf);
}
async function dashboard(env, csrf) {
  const latest=await latestRelease(env), shops=(await env.DB.prepare("SELECT * FROM installations ORDER BY shop_name,id").all()).results||[];
  const counts={"Up to date":0,"Outdated":0,"Never checked in":0,"Revoked":0}; let rows="";
  for(const s of shops){
    let state,cls; if(s.status!=="active"){state="Revoked";cls="bad"}else if(!s.last_checkin){state="Never checked in";cls="mid"}else if(latest&&newer(latest.version,s.installed_version)){state="Outdated";cls="bad"}else{state="Up to date";cls="ok"} counts[state]++;
    let stale=""; if(s.last_checkin&&Date.now()-Date.parse(s.last_checkin)>STALE_DAYS*86400000)stale=` <span class="mid">(no check-in for ${Math.floor((Date.now()-Date.parse(s.last_checkin))/86400000)} days)</span>`;
    rows+=`<tr><td>${esc(s.shop_name)}</td><td><code>${esc(s.installation_id)}</code></td><td>${esc(s.installed_version)}</td><td>${esc(latest?.version||"-")}</td><td class="${cls}"><b>${state}</b></td><td>${dt(s.last_checkin)}${stale}</td><td>${dt(s.last_update_at)}</td><td>${esc(s.last_update_result||"-")}${s.last_update_reason?`<br><small>${esc(s.last_update_reason)}</small>`:""}</td><td><form method="post" action="/installations/${s.id}/toggle">${csrfField(csrf)}<button class="${s.status==="active"?"warn":""}">${s.status==="active"?"Revoke":"Restore access"}</button></form></td></tr>`;
  }
  const body=`<p>Latest release: <b>${esc(latest?.version||"none published")}</b> | Shops: ${shops.length} | Up to date: ${counts["Up to date"]} | <span class="bad">Outdated: ${counts.Outdated}</span> | Never checked in: ${counts["Never checked in"]} | Revoked: ${counts.Revoked}</p><div class="wrap"><table><tr><th>Shop</th><th>Installation ID</th><th>Installed</th><th>Latest</th><th>Status</th><th>Last check-in</th><th>Last update</th><th>Last update result</th><th></th></tr>${rows}</table></div>${shops.length?"":"<p>No shops registered. Create a token under Registration tokens.</p>"}`;
  return formPage("Shops",body,csrf,true);
}
async function releasesPage(request, env, username, csrf) {
  const rows=(await env.DB.prepare("SELECT * FROM releases ORDER BY id DESC").all()).results||[];
  if(request.method==="POST"){
    const data=await request.formData(); if(!await csrfOkay(request,data,env))return new Response("Bad request",{status:400});
    const pkg=data.get("package"), sigFile=data.get("signature"), notes=String(data.get("notes")||"").trim().slice(0,1000);
    if(!(pkg instanceof File)||!(sigFile instanceof File)||!pkg.size||pkg.size>MAX_PACKAGE_BYTES)return redirect("/releases?err=size");
    let meta; try{meta=JSON.parse(await sigFile.text())}catch{return redirect("/releases?err=sig")}
    if(!VERSION_RE.test(meta.version||"")||!SHA_RE.test(meta.sha256||"")||typeof meta.signature!=="string")return redirect("/releases?err=sig");
    if(await env.DB.prepare("SELECT id FROM releases WHERE version=?").bind(meta.version).first())return redirect("/releases?err=dup");
    const bytes=await pkg.arrayBuffer(); if(bytes.byteLength<2||new Uint8Array(bytes)[0]!==0x4d||new Uint8Array(bytes)[1]!==0x5a)return redirect("/releases?err=exe");
    if(await hexDigest(bytes)!==meta.sha256)return redirect("/releases?err=hash");
    if(!await verifyRelease(env,meta.version,meta.sha256,meta.signature))return redirect("/releases?err=verify");
    try{
      for(let offset=0,index=0;offset<bytes.byteLength;offset+=KV_CHUNK_BYTES,index++){
        const end=Math.min(offset+KV_CHUNK_BYTES,bytes.byteLength);
        await env.PACKAGES.put(`${RELEASE_CHUNK_PREFIX}${meta.version}:${index}`,bytes.slice(offset,end));
      }
    }catch{return redirect("/releases?err=storage")}
    const ins=await env.DB.prepare("INSERT INTO releases(version,notes,sha256,size,signature,status,published_at,published_by) VALUES(?,?,?,?,?,'active',?,?)").bind(meta.version,notes,meta.sha256,bytes.byteLength,meta.signature,isoNow(),username).run();
    if(!(ins.meta?.changes>0))return redirect("/releases?err=dup");
    return redirect("/releases?done=1");
  }
  const err={size:"Installer too large (maximum 100 MiB).",sig:"Signature file is invalid.",exe:"Package must be a Windows Setup.exe file.",hash:"Package does not match its signed SHA-256.",verify:"Signature rejected. It does not match the configured public key.",storage:"KV could not save all installer parts. No release was published.",dup:"That version was already published."};
  let body=requestURL(request).searchParams.has("done")?`<p class="ok">Release published.</p>`:""; const error=requestURL(request).searchParams.get("err"); if(err[error])body+=`<p class="bad">${err[error]}</p>`;
  body+=`<div class="box"><h3>Publish a release</h3><form method="post" enctype="multipart/form-data">${csrfField(csrf)}Windows Setup.exe (max 100 MiB): <input type="file" name="package" accept=".exe" required><br><br>Signature (.sig.json): <input type="file" name="signature" required><br><br>Release notes:<br><textarea name="notes" rows="3" cols="60" maxlength="1000"></textarea><br><br><button>Publish</button></form></div><h3>Release history</h3><div class="wrap"><table><tr><th>Version</th><th>Published</th><th>By</th><th>Size</th><th>Status</th><th>Notes</th><th></th></tr>`;
  for(const r of rows)body+=`<tr><td><b>${esc(r.version)}</b></td><td>${dt(r.published_at)}</td><td>${esc(r.published_by)}</td><td>${Number(r.size).toLocaleString()}</td><td>${esc(r.status)}</td><td>${esc(r.notes)}</td><td><form method="post" action="/releases/${r.id}/toggle">${csrfField(csrf)}<button class="${r.status==="active"?"warn":""}">${r.status==="active"?"Withdraw":"Re-activate"}</button></form></td></tr>`;
  return formPage("Releases",body+"</table></div>",csrf,true);
}
function requestURL(request){return new URL(request.url)}
async function tokensPage(request,env,csrf){
  let shown="";
  if(request.method==="POST"){
    const data=await request.formData(); if(!await csrfOkay(request,data,env))return new Response("Bad request",{status:400});
    const label=String(data.get("label")||"").trim().slice(0,100); if(label){const token="POS-"+randomHex(16).toUpperCase();await env.DB.prepare("INSERT INTO registration_tokens(token_hash,label,created_at,expires_at) VALUES(?,?,?,?)").bind(await digest(token),label,isoNow(),new Date(Date.now()+TOKEN_DAYS*86400000).toISOString().replace(/\.\d{3}Z$/, "Z")).run();shown=`<div class="box"><p>Token for <b>${esc(label)}</b> (shown once; valid ${TOKEN_DAYS} days; works once):</p><p><code>${token}</code></p></div>`;}
  }
  const rows=(await env.DB.prepare("SELECT label,created_at,expires_at,used_at,installation_id FROM registration_tokens ORDER BY id DESC LIMIT 100").all()).results||[];
  let body=shown+`<form method="post">${csrfField(csrf)}Shop / label: <input name="label" maxlength="100" required> <button>Create registration token</button></form><br><div class="wrap"><table><tr><th>Label</th><th>Created</th><th>Expires</th><th>Status</th></tr>`;
  for(const r of rows){const status=r.used_at?`Used ${dt(r.used_at)}`:Date.parse(r.expires_at)<Date.now()?"Expired":"Unused";body+=`<tr><td>${esc(r.label)}</td><td>${dt(r.created_at)}</td><td>${dt(r.expires_at)}</td><td>${status}</td></tr>`;}
  return formPage("Registration tokens",body+"</table></div>",csrf,true);
}

async function apiRegister(request,env){
  const ip=getIp(request); if(await isLimited(env,"register",ip))return json({error:"too many attempts"},429);
  const data=await jsonBody(request), token=String(data.token||""), shop=String(data.shop_name||"").trim().slice(0,100), version=String(data.installed_version||"");
  if(!shop||!VERSION_RE.test(version))return json({error:"shop_name and a valid installed_version are required"},400);
  const tokenHash=await digest(token), row=await env.DB.prepare("SELECT id FROM registration_tokens WHERE token_hash=? AND used_at IS NULL AND expires_at>?").bind(tokenHash,isoNow()).first();
  if(!row){await recordFailure(env,"register",ip);return json({error:"invalid, used or expired registration token"},403);}
  const iid=crypto.randomUUID(), secret=b64u(crypto.getRandomValues(new Uint8Array(32))), time=isoNow();
  const update=await env.DB.prepare("UPDATE registration_tokens SET used_at=?,installation_id=? WHERE id=? AND used_at IS NULL").bind(time,iid,row.id).run();
  if(!(update.meta?.changes>0)){await recordFailure(env,"register",ip);return json({error:"invalid, used or expired registration token"},403);}
  await env.DB.prepare("INSERT INTO installations(installation_id,secret_hash,shop_name,installed_version,registered_at,last_checkin,last_ip) VALUES(?,?,?,?,?,?,?)").bind(iid,await digest(secret),shop,version,time,time,ip).run();
  await clearFailures(env,"register",ip);
  return json({installation_id:iid,secret});
}
async function apiCheckin(request,env){
  const inst=await apiAuth(request,env);if(!inst)return json({error:"unauthorized"},401);
  const data=await jsonBody(request), version=String(data.installed_version||"");if(!VERSION_RE.test(version))return json({error:"a valid installed_version is required"},400);
  const time=isoNow(),changed=version!==inst.installed_version;
  await env.DB.prepare("UPDATE installations SET installed_version=?,last_checkin=?,last_ip=?,last_update_at=CASE WHEN ? THEN ? ELSE last_update_at END WHERE id=?").bind(version,time,getIp(request),changed?1:0,time,inst.id).run();
  const latest=await latestRelease(env),result={server_time:time,update_available:false,latest:null};
  if(latest){result.update_available=newer(latest.version,version);result.latest={version:latest.version,sha256:latest.sha256,size:latest.size,signature:latest.signature,notes:latest.notes,download_url:`/api/v1/releases/${latest.version}/download`};}
  return json(result);
}
async function apiReport(request,env){
  const inst=await apiAuth(request,env);if(!inst)return json({error:"unauthorized"},401);
  const data=await jsonBody(request),result=String(data.result||"").slice(0,40),version=String(data.installed_version||""),reason=String(data.reason||"").slice(0,1000);
  if(!["success","failed","rolled_back"].includes(result)||!VERSION_RE.test(version))return json({error:"valid result and installed_version are required"},400);
  const time=isoNow();
  await env.DB.prepare("UPDATE installations SET installed_version=?,last_checkin=?,last_update_at=?,last_update_result=?,last_update_reason=? WHERE id=?").bind(version,time,time,result,reason,inst.id).run();
  return json({ok:true});
}
async function apiDownload(request,env,version){
  if(!await apiAuth(request,env))return json({error:"unauthorized"},401);if(!VERSION_RE.test(version))return json({error:"not found"},404);
  const row=await env.DB.prepare("SELECT version,size FROM releases WHERE version=? AND status='active'").bind(version).first();if(!row)return json({error:"not found"},404);
  const chunkCount=Math.ceil(Number(row.size)/KV_CHUNK_BYTES);
  let chunkIndex=0,reader=null;
  const body=new ReadableStream({
    async pull(controller){
      try{
        while(chunkIndex<chunkCount){
          if(!reader){
            const part=await env.PACKAGES.get(`${RELEASE_CHUNK_PREFIX}${version}:${chunkIndex}`,"stream");
            if(!part)throw new Error(`Release part ${chunkIndex+1} is missing.`);
            reader=part.getReader();
          }
          const next=await reader.read();
          if(next.done){reader.releaseLock();reader=null;chunkIndex++;continue;}
          controller.enqueue(next.value);return;
        }
        controller.close();
      }catch(error){controller.error(error);}
    }
  });
  return new Response(body,{headers:{"content-type":"application/vnd.microsoft.portable-executable","content-length":String(row.size),"content-disposition":`attachment; filename="AdvancedBusinessPOS-${version}-Setup.exe"`,"cache-control":"private, no-store"}});
}

export default {
  async fetch(request, env) {
    try {
      const url=requestURL(request), path=url.pathname, method=request.method;
      if(path==="/healthz"&&method==="GET"){await env.DB.prepare("SELECT 1 AS ok").first();return json({status:"ok"});}
      if(path==="/api/v1/register"&&method==="POST")return apiRegister(request,env);
      if(path==="/api/v1/checkin"&&method==="POST")return apiCheckin(request,env);
      if(path==="/api/v1/report"&&method==="POST")return apiReport(request,env);
      const dm=path.match(/^\/api\/v1\/releases\/([^/]+)\/download$/);if(dm&&method==="GET")return apiDownload(request,env,decodeURIComponent(dm[1]));
      if(path==="/setup"&&(method==="GET"||method==="POST"))return setupPage(request,env);
      if(path==="/login"&&(method==="GET"||method==="POST"))return loginPage(request,env);
      const user=await sessionUser(request,env);
      if(path==="/logout")return redirect("/login",{"set-cookie":setCookie("session","",0)});
      if(!user)return redirect("/login");
      const csrf=await csrfToken(request,env);
      if(path==="/"&&method==="GET")return pageResponse(await dashboard(env,csrf),csrf);
      if(path==="/installations/"+path.split("/")[2]+"/toggle"&&method==="POST"){
        const f=await request.formData();if(!await csrfOkay(request,f,env))return new Response("Bad request",{status:400});
        const id=Number(path.split("/")[2]);if(!Number.isInteger(id))return new Response("Not found",{status:404});
        await env.DB.prepare("UPDATE installations SET status=CASE WHEN status='active' THEN 'revoked' ELSE 'active' END WHERE id=?").bind(id).run();return redirect("/");
      }
      if(path==="/releases"&&(method==="GET"||method==="POST")){
        const result=await releasesPage(request,env,user,csrf);
        return result instanceof Response ? result : pageResponse(result,csrf);
      }
      const rm=path.match(/^\/releases\/(\d+)\/toggle$/);if(rm&&method==="POST"){
        const f=await request.formData();if(!await csrfOkay(request,f,env))return new Response("Bad request",{status:400});
        await env.DB.prepare("UPDATE releases SET status=CASE WHEN status='active' THEN 'withdrawn' ELSE 'active' END WHERE id=?").bind(Number(rm[1])).run();return redirect("/releases");
      }
      if(path==="/tokens"&&(method==="GET"||method==="POST"))return pageResponse(await tokensPage(request,env,csrf),csrf);
      return new Response("Not found",{status:404});
    } catch (err) {
      console.error("request failed",err);
      return json({error:"internal server error"},500);
    }
  }
};
