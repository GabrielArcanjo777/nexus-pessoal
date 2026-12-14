"""Página de login do painel (padrão de página: formulário dedicado).

Regras de formulário aplicadas: rótulo visível em todo campo, validação só no
primeiro blur, erro some ao focar/digitar, botão de enviar nunca desabilitado,
`autocomplete` correto e mensagem de erro que diz como resolver.
"""
from __future__ import annotations

import html

# Estilo compartilhado pela página pública de login.
PUBLIC_CSS = """/*__NEXUS_FONT_FACES__*/
:root{color-scheme:dark;--bg:#090811;--panel:#100e1a;--panel2:#141022;--line:rgba(194,169,244,.18);--line2:rgba(194,169,244,.3);
--text:#f5f1ff;--muted:#c0b8d0;--dim:#9188a5;--violet:#b58af5;--accent:#8c5bd0;--accent-line:#a879e8;--danger:#ff9aa8;--good:#7fd6a4}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%;background:radial-gradient(ellipse at 78% 0%,rgba(105,69,162,.16),transparent 40%),var(--bg);color:var(--text);font:15px/1.6 var(--font-text);overflow-x:clip}
a{color:#d8c2ff}a:hover{color:#efe4ff}
:focus-visible{outline:2px solid #c2a9f4;outline-offset:2px}
.brand{display:inline-flex;align-items:baseline;gap:10px;text-decoration:none;color:var(--text)}
.brand strong{font:700 24px/1 var(--font-display);letter-spacing:-.03em}
.brand small{font:500 10px var(--font-mono);letter-spacing:.14em;color:var(--dim)}
.eyebrow{font:500 11px var(--font-mono);letter-spacing:.16em;color:#d0b1ff;text-transform:uppercase}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:44px;padding:0 18px;border-radius:8px;font:600 14px var(--font-text);text-decoration:none;cursor:pointer;border:1px solid var(--line2);background:transparent;color:var(--text)}
.btn:hover{border-color:#c2a9f4;color:var(--text)}
.btn.primary{background:var(--accent);border-color:var(--accent-line);color:#fff}.btn.primary:hover{background:#9a68e0}
@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
"""

LOGIN_HTML = """<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Entrar · NEXUS</title>
<style>__PUBLIC_CSS__
body{min-height:100vh;display:grid;grid-template-columns:minmax(0,1.05fr) minmax(360px,.95fr)}
.side{position:relative;display:flex;flex-direction:column;justify-content:space-between;gap:24px;padding:36px 40px;border-right:1px solid var(--line);
background:linear-gradient(180deg,rgba(9,7,18,.55),rgba(9,7,18,.92)),#0d0a19 url('/assets/nexus-mountain.jpg') center 42%/cover no-repeat}
.side h2{font:500 clamp(30px,3.4vw,44px)/1.08 var(--font-display);letter-spacing:-.03em;margin:10px 0 10px;max-width:520px}
.side h2 span{background:linear-gradient(100deg,#e4d5ff,#b58af5 72%,#a7dce2);-webkit-background-clip:text;background-clip:text;color:transparent}
.side p{color:#d3cadf;margin:0;max-width:460px}
.form-side{display:grid;place-items:center;padding:32px 24px}
main{width:100%;max-width:400px}
h1{font:500 30px/1.15 var(--font-display);letter-spacing:-.02em;margin:0 0 8px}
p.lead{color:var(--muted);margin:0 0 24px}
.field{margin-bottom:16px}
label{display:block;font:500 11px var(--font-mono);letter-spacing:.1em;text-transform:uppercase;color:#bdb2ce;margin-bottom:6px}
input{width:100%;height:46px;padding:0 13px;border:1px solid rgba(194,169,244,.26);border-radius:8px;background:#0b0912;color:var(--text);font:15px var(--font-text)}
input:focus-visible{outline:2px solid #c2a9f4;outline-offset:1px;border-color:transparent}
input[aria-invalid="true"]{border-color:var(--danger)}
.error{color:var(--danger);font-size:14px;margin:6px 0 0}
button#submit{width:100%;min-height:46px;border:1px solid var(--accent-line);border-radius:8px;background:var(--accent);color:#fff;font:600 15px var(--font-text);cursor:pointer;margin-top:6px}
button#submit:hover{background:#9a68e0}
button[aria-busy="true"]{opacity:.75;cursor:progress}
#form-error{margin:16px 0 0}
.note{color:var(--dim);font-size:14px;margin:24px 0 0}
.links{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:28px;padding-top:18px;border-top:1px solid var(--line);font-size:14px}
code{font:500 12px var(--font-mono);background:rgba(255,255,255,.06);padding:1px 5px;border-radius:4px;overflow-wrap:anywhere}
@media(max-width:860px){body{grid-template-columns:1fr}.side{border-right:0;border-bottom:1px solid var(--line);padding:22px 20px;min-height:0;background:linear-gradient(180deg,rgba(9,7,18,.5),rgba(9,7,18,.9)),#0d0a19 url('/assets/nexus-mountain.jpg') center 12%/cover no-repeat}.side h2{font-size:28px}.side .hide-sm{display:none}.form-side{place-items:start center;padding:28px 18px 40px}}
</style>
</head>
<body>
<aside class="side"><a class="brand" href="/"><strong>NEXUS</strong><small>INTELIGÊNCIA DE PROJETOS</small></a>
<div><div class="eyebrow">Workspace inteligente</div><h2>Não recomece do zero.<br><span>O contexto continua.</span></h2>
<p class="hide-sm">Projetos, memória e integrações num só lugar, com os dados no seu servidor.</p></div>
<span class="hide-sm"></span></aside>
<div class="form-side"><main>
<h1>Entrar no NEXUS</h1>
<p class="lead">Use a conta criada pelo dono desta instância.</p>
__NEXUS_BOOTSTRAP_NOTE__
<form id="login" novalidate>
  <div class="field">
    <label for="email">Email</label>
    <input id="email" name="email" type="email" autocomplete="username" required aria-describedby="email-error">
    <p id="email-error" class="error" role="alert" hidden>Digite um email como nome@dominio.com.</p>
  </div>
  <div class="field">
    <label for="password">Senha</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required aria-describedby="password-error">
    <p id="password-error" class="error" role="alert" hidden>Digite sua senha.</p>
  </div>
  <button type="submit" id="submit">Entrar</button>
  <p id="form-error" class="error" role="alert" hidden></p>
</form>
<p class="note">Esqueceu a senha? Quem opera o servidor pode redefinir com <code>python -m agent reset-password</code>.</p>
</main></div>
<script>
const token="__NEXUS_CSRF_TOKEN__";
const rules={email:v=>/^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$/.test(v),password:v=>v.length>0};
const touched={};
function show(id,bad){const input=document.getElementById(id),msg=document.getElementById(id+"-error");
  input.setAttribute("aria-invalid",bad?"true":"false");msg.hidden=!bad;}
for(const id of Object.keys(rules)){
  const input=document.getElementById(id);
  input.addEventListener("blur",()=>{touched[id]=true;show(id,!rules[id](input.value.trim()));});
  input.addEventListener("focus",()=>{if(input.getAttribute("aria-invalid")==="true")show(id,false);});
  input.addEventListener("input",()=>{document.getElementById("form-error").hidden=true;
    if(input.getAttribute("aria-invalid")==="true")show(id,false);});
}
document.getElementById("login").addEventListener("submit",async event=>{
  event.preventDefault();
  let first=null;
  for(const id of Object.keys(rules)){const v=document.getElementById(id).value.trim();
    const bad=!rules[id](v);show(id,bad);if(bad&&!first)first=id;}
  if(first){const el=document.getElementById(first);el.scrollIntoView({block:"center"});el.focus();
    show(first,true);return;}
  const button=document.getElementById("submit"),formError=document.getElementById("form-error");
  button.setAttribute("aria-busy","true");button.textContent="Entrando…";
  try{
    const response=await fetch("/api/auth/login",{method:"POST",credentials:"same-origin",
      headers:{"Content-Type":"application/json","X-Nexus-CSRF":token},
      body:JSON.stringify({email:document.getElementById("email").value.trim(),
                           password:document.getElementById("password").value})});
    if(response.ok){location.replace(/^#plan(-pending|-error)?$/.test(location.hash)?"/"+location.hash:"/");return;}
    const data=await response.json().catch(()=>({}));
    formError.textContent=response.status===429
      ?"Muitas tentativas seguidas. Aguarde alguns minutos e tente de novo."
      :(data.error||"Não foi possível entrar. Confira email e senha e tente de novo.");
    formError.hidden=false;
  }catch(_){formError.textContent="O painel não respondeu. Confira se o NEXUS está rodando e tente de novo.";formError.hidden=false;}
  finally{button.removeAttribute("aria-busy");button.textContent="Entrar";}
});
</script>
</body>
</html>
"""

_BOOTSTRAP_NOTE = (
    '<p class="note" role="status" style="margin:0 0 24px">Ainda não existe conta nesta instância. '
    'No terminal, crie o dono com <code>python -m agent create-admin --workspace &lt;pasta&gt; '
    '--email voce@exemplo.com --name "Seu nome"</code> e volte a esta página.</p>'
)

SESSION_BAR = """<style>
#nexus-session-bar{display:flex;gap:8px;align-items:center;justify-content:space-between;font:inherit;font-size:12px;line-height:1.4;color:inherit;border:1px solid rgba(194,169,244,.16);border-radius:10px;background:rgba(255,255,255,.03);padding:8px 10px;min-width:0}
#nexus-session-bar>span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;opacity:.8}
#nexus-logout{flex:none;min-height:36px;padding:0 12px;border:1px solid rgba(255,255,255,.28);border-radius:8px;background:transparent;color:inherit;font:inherit;cursor:pointer}
#nexus-logout:hover{border-color:rgba(255,255,255,.5)}#nexus-logout:focus-visible{outline:2px solid #c2a9f4;outline-offset:2px}
#nexus-session-bar.in-side{margin-top:10px;padding:5px 6px 5px 10px}#nexus-session-bar.in-side #nexus-logout{min-height:32px}
@media(max-width:820px){#nexus-session-bar #nexus-logout,#nexus-session-bar.in-side #nexus-logout{min-height:44px}}
.nexus-account{position:relative}
.nexus-account>button.avatar{cursor:pointer;font:inherit;font-size:12px;font-weight:600;letter-spacing:.02em}
.nexus-account>button.avatar:focus-visible{outline:2px solid #c2a9f4;outline-offset:2px}
#nexus-account-menu{position:absolute;right:0;top:calc(100% + 8px);z-index:40;min-width:240px;max-width:min(320px,calc(100vw - 24px));padding:8px;background:#130f21;border:1px solid rgba(194,169,244,.24);border-radius:12px;box-shadow:0 14px 40px rgba(0,0,0,.45);display:grid;gap:4px}
#nexus-account-menu[hidden]{display:none}
#nexus-account-menu .who{padding:8px 10px 10px;border-bottom:1px solid rgba(194,169,244,.14);margin-bottom:4px;font-size:12px;line-height:1.45;overflow-wrap:anywhere}
#nexus-account-menu .who b{display:block;font-size:13px;color:#f5f0ff}
#nexus-account-menu .who span{opacity:.72}
#nexus-account-menu a,#nexus-account-menu button{display:flex;align-items:center;width:100%;min-height:40px;padding:0 10px;border:0;border-radius:8px;background:transparent;color:inherit;font:inherit;font-size:13px;text-align:left;text-decoration:none;cursor:pointer}
#nexus-account-menu a:hover,#nexus-account-menu button:hover,#nexus-account-menu a:focus-visible,#nexus-account-menu button:focus-visible{background:rgba(140,91,208,.18);outline:none}
@media(max-width:820px){#nexus-account-menu a,#nexus-account-menu button{min-height:44px}}
#nexus-session-bar.in-main{margin:0 0 14px}

</style>
<div id="nexus-session-bar" role="region" aria-label="Sessão">
<span title="__NEXUS_USER__ · __NEXUS_ROLE__">__NEXUS_USER__ · __NEXUS_ROLE__</span>
<button type="button" id="nexus-logout">Sair</button>
</div>
<script>
// A barra entra no fluxo da página (rodapé da barra lateral no desktop, topo do conteúdo no
// celular) em vez de flutuar: assim nunca cobre botões nem o menu inferior.
(()=>{const bar=document.getElementById("nexus-session-bar");
  const side=document.querySelector(".sidebar, aside");const main=document.querySelector("main, .main")||document.body;
  const place=()=>{const fixed=!side||getComputedStyle(side).position==="fixed";
    if(fixed){if(bar.parentElement!==main||main.firstElementChild!==bar){main.prepend(bar);}bar.className="in-main";}
    else{if(bar.parentElement!==side)side.appendChild(bar);bar.className="in-side";}};
  const avatar=document.querySelector(".top-actions .avatar");
  if(!avatar){place();matchMedia("(max-width:820px)").addEventListener("change",place);return;}
  // Telas com avatar: a sessão vira o menu da conta (iniciais, plano e Sair) e a barra sai da página.
  const label=bar.querySelector("span").textContent;const email=label.split(" · ")[0];const role=label.split(" · ").slice(1).join(" · ");
  const initials=(email.split("@")[0].split(/[._+-]+/).filter(Boolean).slice(0,2).map(p=>p[0]).join("")||"?").toUpperCase();
  const wrap=document.createElement("div");wrap.className="nexus-account";
  const btn=document.createElement("button");btn.type="button";btn.className="avatar";btn.textContent=initials;
  btn.setAttribute("aria-haspopup","menu");btn.setAttribute("aria-expanded","false");btn.setAttribute("aria-controls","nexus-account-menu");btn.setAttribute("aria-label","Conta de "+email);
  const menu=document.createElement("div");menu.id="nexus-account-menu";menu.setAttribute("role","menu");menu.hidden=true;
  const who=document.createElement("div");who.className="who";const b=document.createElement("b");b.textContent=email;const r=document.createElement("span");r.textContent="Papel: "+role;who.append(b,r);
  const logout=document.getElementById("nexus-logout");logout.setAttribute("role","menuitem");logout.textContent="Sair da conta";
  menu.append(who,logout);avatar.replaceWith(wrap);wrap.append(btn,menu);bar.remove();
  const items=()=>[...menu.querySelectorAll('[role="menuitem"]')];
  function toggle(open){menu.hidden=!open;btn.setAttribute("aria-expanded",String(open));if(open)items()[0].focus();}
  btn.addEventListener("click",ev=>{ev.stopPropagation();toggle(menu.hidden);});
  document.addEventListener("click",ev=>{if(!wrap.contains(ev.target))toggle(false);});
  menu.addEventListener("keydown",ev=>{const list=items(),i=list.indexOf(document.activeElement);
    if(ev.key==="Escape"){toggle(false);btn.focus();}
    else if(ev.key==="ArrowDown"){ev.preventDefault();list[(i+1)%list.length].focus();}
    else if(ev.key==="ArrowUp"){ev.preventDefault();list[(i-1+list.length)%list.length].focus();}});
  })();
(()=>{const original=window.fetch.bind(window);
  window.fetch=async(...args)=>{const response=await original(...args);
    const url=String(args[0]&&args[0].url||args[0]);
    if(response.status===401&&!url.includes("/api/auth/"))location.replace("/login");
    return response;};})();
document.getElementById("nexus-logout").addEventListener("click",async()=>{
  await fetch("/api/auth/logout",{method:"POST",credentials:"same-origin",
    headers:{"Content-Type":"application/json","X-Nexus-CSRF":"__NEXUS_CSRF_TOKEN__","X-Nexus-Auth-CSRF":"__NEXUS_AUTH_CSRF__"},
    body:"{}"}).catch(()=>{});
  location.replace("/login");
});
</script>
"""


def render_login(csrf_token: str, *, has_users: bool) -> str:
    from .typography import with_fonts
    return with_fonts(LOGIN_HTML
            .replace("__PUBLIC_CSS__", PUBLIC_CSS)
            .replace("__NEXUS_BOOTSTRAP_NOTE__", "" if has_users else _BOOTSTRAP_NOTE)
            .replace("__NEXUS_CSRF_TOKEN__", csrf_token))


def inject_session_bar(page: str, *, email: str, roles, csrf_token: str, auth_csrf: str) -> str:
    role = "somente leitura" if set(roles) <= {"viewer"} else ", ".join(sorted(roles))
    bar = (SESSION_BAR
           .replace("__NEXUS_USER__", html.escape(email))
           .replace("__NEXUS_ROLE__", html.escape(role))
           .replace("__NEXUS_CSRF_TOKEN__", csrf_token)
           .replace("__NEXUS_AUTH_CSRF__", auth_csrf))
    if "</body>" in page:
        return page.replace("</body>", bar + "</body>", 1)
    return page + bar


__all__ = ["PUBLIC_CSS", "inject_session_bar", "render_login"]
