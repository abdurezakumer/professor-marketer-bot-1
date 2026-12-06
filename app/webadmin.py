from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit
from urllib.request import Request, urlopen
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from supabase import Client

from app.ai.base import provider_failure_hint
from app.config import Settings, get_settings
from app.database.client import SupabaseDatabase
from app.ai.schemas import GenerationRequest, StructuredContent
from app.marketing.formatter import format_content
from app.marketing.reviewer import ContentReviewer
from app.referrals.models import ReferralCampaignDraft

logger = logging.getLogger("admin_miniapp")
MAX_BODY_BYTES = 32768
INIT_DATA_MAX_AGE_SECONDS = 24 * 60 * 60


def validate_init_data(
    init_data: str,
    bot_token: str,
    admin_ids: frozenset[int],
    now: int | None = None,
) -> int | None:
    """Validate Telegram's signed Web App payload and return an allowlisted admin ID."""
    if not init_data or len(init_data) > MAX_BODY_BYTES:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        if len(pairs) != len({key for key, _ in pairs}):
            return None
        fields = dict(pairs)
        received_hash = fields.pop("hash", "")
        if not re.fullmatch(r"[0-9a-f]{64}", received_hash):
            return None
        check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
        secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        expected_hash = hmac.new(secret, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(received_hash, expected_hash):
            return None
        current_time = int(time.time()) if now is None else now
        auth_date = int(fields["auth_date"])
        if auth_date > current_time + 60 or current_time - auth_date > INIT_DATA_MAX_AGE_SECONDS:
            return None
        user = json.loads(fields["user"])
        user_id = int(user["id"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    return user_id if user_id in admin_ids else None


_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark light"><title>Marketing admin</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{color-scheme:dark;--bg:#0b1020;--panel:#141b2f;--line:#27324c;--text:#eef2ff;--muted:#95a1bd;--accent:#a78bfa;--green:#55d6b0;--blue:#74b5ff;--amber:#ffc66d;--red:#ff8e9e}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 75% -20%,#25234d 0,transparent 40%),var(--bg);color:var(--text);font:14px/1.5 Inter,ui-sans-serif,system-ui,sans-serif}.shell{width:min(1050px,calc(100% - 28px));margin:0 auto;padding:24px 0 max(32px,env(safe-area-inset-bottom))}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:27px}.brand{display:flex;align-items:center;gap:12px}.mark{width:40px;height:40px;display:grid;place-items:center;border-radius:14px;background:linear-gradient(135deg,#9c7bff,#50d8c4);color:#101528;font-weight:900;font-size:19px}.eyebrow{margin:0;color:var(--accent);font-size:10px;font-weight:800;letter-spacing:.16em;text-transform:uppercase}h1{margin:2px 0 0;font-size:23px;letter-spacing:-.045em}.refresh{border:1px solid var(--line);border-radius:10px;padding:9px 12px;background:#151d32;color:#cbd4eb;font:inherit;font-size:12px;cursor:pointer}
.intro{margin-bottom:14px}.intro h2{font-size:16px;margin:0}.intro p{margin:4px 0 0;color:var(--muted);font-size:12px}.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.metric{position:relative;overflow:hidden;min-height:124px;padding:16px;border:1px solid var(--line);border-radius:16px;background:linear-gradient(145deg,#171f35,#12192b)}.metric:after{content:"";position:absolute;right:-22px;top:-40px;width:100px;height:100px;border-radius:50%;background:var(--glow);filter:blur(20px);opacity:.14}.metric:nth-child(1){--glow:#a78bfa}.metric:nth-child(2){--glow:#74b5ff}.metric:nth-child(3){--glow:#55d6b0}.metric:nth-child(4){--glow:#ffc66d}.metric span,.metric small{display:block;color:var(--muted);font-size:11px}.metric strong{display:block;margin:9px 0 2px;font-size:32px;line-height:1;font-weight:750;letter-spacing:-.06em}.grid{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(260px,.8fr);gap:12px;margin-top:14px}.panel{border:1px solid var(--line);border-radius:16px;background:var(--panel);overflow:hidden}.panel-head{display:flex;align-items:center;justify-content:space-between;padding:15px 17px;border-bottom:1px solid var(--line)}.panel-head h3{margin:0;font-size:13px}.panel-head span{color:var(--muted);font-size:10px}.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left;white-space:nowrap}th{padding:10px 14px;color:#8290aa;font-size:9px;letter-spacing:.12em;text-transform:uppercase}td{padding:12px 14px;border-top:1px solid #202a40;color:#b4bfd5;font-size:11px}.post-title{max-width:260px;overflow:hidden;text-overflow:ellipsis;color:#edf1fb;font-weight:600}.pill{display:inline-block;padding:4px 8px;border-radius:99px;background:#242d43;color:#c4cce0;font-size:9px;font-weight:700}.pending-approval,.revision-requested{background:#3a2c4c;color:#d7bdff}.published,.approved{background:#153b38;color:#8ee4ce}.failed,.reconciliation-required{background:#492b37;color:#ffb2bd}.scheduled{background:#1d3653;color:#a9d4ff}.empty{padding:22px;color:var(--muted);text-align:center;white-space:normal}.attention{padding:6px 16px 10px}.attention-row{display:flex;justify-content:space-between;padding:12px 0;border-bottom:1px solid #202a40;color:#b7c1d6;font-size:11px}.attention-row:last-child{border:0}.attention-row b{font-size:14px;color:#f0f3fb}.error{display:none;margin:0 0 12px;padding:12px 14px;border:1px solid #653546;border-radius:12px;background:#321e2b;color:#ffc3ce;font-size:12px}.error.visible{display:block}.footnote{margin-top:14px;color:#75819a;font-size:10px}
@media(max-width:700px){.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.grid{grid-template-columns:1fr}.shell{padding-top:17px}}@media(max-width:370px){.metric{padding:12px}.metric strong{font-size:27px}h1{font-size:20px}}
</style></head><body><main class="shell"><header><div class="brand"><div class="mark">P</div><div><p class="eyebrow">Telegram mini app</p><h1>Marketing admin</h1></div></div><button class="refresh" id="refresh" type="button">Refresh ↻</button></header>
<div id="error" class="error" role="alert"></div><section class="intro"><h2>Workspace overview</h2><p>Content, publishing, referral and customer activity at a glance.</p></section>
<section class="metrics" aria-label="Key metrics"><article class="metric"><span>Needs review</span><strong data-count="pending_posts">—</strong><small>Content awaiting approval</small></article><article class="metric"><span>Publish queue</span><strong data-count="queued_jobs">—</strong><small>Waiting or retrying</small></article><article class="metric"><span>Active referrals</span><strong data-count="active_campaigns">—</strong><small>Campaigns currently open</small></article><article class="metric"><span>CRM customers</span><strong data-count="customers">—</strong><small>Customer records</small></article></section>
<section class="grid"><article class="panel"><div class="panel-head"><h3>Recent content</h3><span>Latest drafts and publications</span></div><div class="table-wrap"><table><thead><tr><th>Post</th><th>Category</th><th>Status</th><th>Created</th></tr></thead><tbody id="posts"><tr><td colspan="4" class="empty">Loading dashboard…</td></tr></tbody></table></div></article>
<aside class="panel"><div class="panel-head"><h3>Needs attention</h3><span>Open queues</span></div><div class="attention"><div class="attention-row"><span>Failed posts</span><b data-count="failed_posts">—</b></div><div class="attention-row"><span>Need delivery check</span><b data-count="reconciliation_posts">—</b></div><div class="attention-row"><span>Open CRM complaints</span><b data-count="open_complaints">—</b></div><div class="attention-row"><span>CRM follow-ups queued</span><b data-count="crm_followups">—</b></div></div></aside></section>
<p class="footnote">Signed in with Telegram. Access is limited to the bot's administrator allowlist.</p></main>
<script nonce="__NONCE__">
const tg=window.Telegram?.WebApp;const errorBox=document.getElementById('error');
function showError(message){errorBox.textContent=message;errorBox.classList.add('visible')}
function render(data){errorBox.classList.remove('visible');for(const el of document.querySelectorAll('[data-count]')){const value=data[el.dataset.count];el.textContent=value===null||value===undefined?'—':String(value)}
const body=document.getElementById('posts');body.replaceChildren();if(data.recent_posts===null){const row=body.insertRow();const cell=row.insertCell();cell.colSpan=4;cell.className='empty';cell.textContent='Content data is unavailable. Check the Phase 1 migration.';return}if(!data.recent_posts.length){const row=body.insertRow();const cell=row.insertCell();cell.colSpan=4;cell.className='empty';cell.textContent='No content drafts yet.';return}
for(const post of data.recent_posts){const row=body.insertRow();const title=row.insertCell();title.className='post-title';title.textContent=post.title||'Untitled';row.insertCell().textContent=post.category||'—';const status=row.insertCell();const pill=document.createElement('span');pill.className='pill '+String(post.status||'').toLowerCase().replace(/[^a-z0-9]+/g,'-');pill.textContent=String(post.status||'Unknown').replaceAll('_',' ');status.append(pill);row.insertCell().textContent=String(post.created_at||'').slice(0,16).replace('T',' ')}
if(data.data_errors?.length)showError('Some dashboard sections are unavailable. Check that the related Supabase migrations are applied.')}
async function load(){if(!tg||!tg.initData){showError('Open this Mini App from the bot with /admin in Telegram.');return}tg.ready();tg.expand();try{const response=await fetch('/api/admin/dashboard',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({init_data:tg.initData})});if(response.status===401||response.status===403){showError('Telegram verification failed or this account is not an allowed administrator. Close and reopen from /admin.');return}if(!response.ok)throw new Error('dashboard');render(await response.json())}catch(_){showError('Could not load dashboard data. Check the bot server connection and try again.')}}
document.getElementById('refresh').addEventListener('click',load);load();
</script></body></html>"""

_ADMIN_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="dark light"><title>Marketing admin</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script><style>
:root{color-scheme:dark;--bg:#0b1020;--panel:#141b2f;--panel2:#10182b;--line:#27324c;--text:#eef2ff;--muted:#95a1bd;--accent:#a78bfa;--green:#55d6b0;--blue:#74b5ff;--amber:#ffc66d;--red:#ff8e9e}*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 75% -20%,#25234d 0,transparent 40%),var(--bg);color:var(--text);font:14px/1.5 Inter,ui-sans-serif,system-ui,sans-serif}.shell{width:min(1180px,calc(100% - 28px));margin:auto;padding:16px 0 max(30px,env(safe-area-inset-bottom))}header{display:flex;align-items:center;justify-content:space-between;gap:14px;margin-bottom:16px}.brand{display:flex;align-items:center;gap:11px}.mark{width:39px;height:39px;display:grid;place-items:center;border-radius:13px;background:linear-gradient(135deg,#9c7bff,#50d8c4);color:#101528;font-weight:900;font-size:19px}.eyebrow{margin:0;color:var(--accent);font-size:10px;font-weight:800;letter-spacing:.16em;text-transform:uppercase}h1{margin:2px 0 0;font-size:21px;letter-spacing:-.04em}.header-actions{display:flex;align-items:center;gap:8px}.nav{display:flex;gap:7px;overflow-x:auto;padding:4px 0 12px;scrollbar-width:thin}.nav button{flex:0 0 auto}.nav button.active{background:#352c58;border-color:#655199;color:#e3d7ff}.button,button{border:1px solid var(--line);border-radius:10px;padding:9px 12px;background:#19223a;color:#dce4f8;font:inherit;font-size:12px;font-weight:650;cursor:pointer}.button:hover,button:hover{border-color:#5e6c8b;background:#202b47}.button.primary{background:#443771;border-color:#7059aa;color:#f2eaff}.button.good{background:#153b38;border-color:#23675a;color:#a4f0dd}.button.danger{background:#492b37;border-color:#75404e;color:#ffc3ce}.button.small{padding:6px 9px;font-size:11px}.button:disabled,button:disabled{opacity:.55;cursor:wait}.page-head{display:flex;align-items:end;justify-content:space-between;gap:12px;margin:10px 0 14px}.page-head h2{margin:0;font-size:18px}.page-head p{margin:3px 0 0;color:var(--muted);font-size:12px}.error{display:none;margin:0 0 12px;padding:11px 13px;border:1px solid #653546;border-radius:12px;background:#321e2b;color:#ffc3ce;font-size:12px}.error.visible{display:block}.notice{display:none;margin:0 0 12px;padding:10px 12px;border:1px solid #296154;border-radius:12px;background:#132d2c;color:#a4f0dd;font-size:12px}.notice.visible{display:block}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.grid.four{grid-template-columns:repeat(4,minmax(0,1fr))}.card,.panel{border:1px solid var(--line);border-radius:15px;background:linear-gradient(145deg,#171f35,#12192b);padding:15px;min-width:0}.card h3,.panel h3{margin:0 0 6px;font-size:13px}.card p,.muted{margin:3px 0;color:var(--muted);font-size:12px}.metric{min-height:104px}.metric span{display:block;color:var(--muted);font-size:11px}.metric strong{display:block;margin:8px 0 1px;font-size:31px;line-height:1;letter-spacing:-.05em}.row{display:flex;align-items:center;justify-content:space-between;gap:12px}.row.wrap{flex-wrap:wrap}.actions{display:flex;flex-wrap:wrap;gap:7px;margin-top:12px}.items{display:grid;gap:9px;margin-top:12px}.item{padding:13px;border:1px solid var(--line);border-radius:12px;background:#111a2d;min-width:0}.item-title{font-weight:700;overflow-wrap:anywhere}.pill{display:inline-block;padding:3px 8px;border-radius:99px;background:#273149;color:#d3d9e8;font-size:10px;font-weight:700}.pill.good{background:#153b38;color:#8ee4ce}.pill.warn{background:#3a2c4c;color:#d7bdff}.pill.bad{background:#492b37;color:#ffb2bd}.empty{padding:18px;text-align:center;color:var(--muted);border:1px dashed var(--line);border-radius:12px}.field{display:grid;gap:5px;margin:9px 0}.field label{color:#aeb9d1;font-size:11px;font-weight:700}.field input,.field select,.field textarea,select,input,textarea{width:100%;border:1px solid #34415e;border-radius:9px;padding:10px 11px;background:#0c1426;color:var(--text);font:inherit;font-size:13px;outline:none}.field textarea{min-height:90px;resize:vertical}.field input:focus,.field textarea:focus,.field select:focus{border-color:#9479d4}.form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 12px}.toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:8px}.toolbar select{width:auto;min-width:140px}.detail{white-space:pre-wrap;overflow-wrap:anywhere;color:#d4dcef;font-size:12px;background:#0d1527;border:1px solid var(--line);border-radius:11px;padding:12px;max-height:430px;overflow:auto}.content-preview{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.7;color:#e6ebf7}.section-title{margin:18px 0 8px;font-size:13px}.tag{color:#9caaca;font-size:10px}.toast{position:fixed;left:50%;bottom:calc(18px + env(safe-area-inset-bottom));transform:translateX(-50%);max-width:90vw;padding:10px 14px;border:1px solid #3c4b69;border-radius:11px;background:#171f35;color:#eef2ff;font-size:12px;box-shadow:0 8px 28px #0008;z-index:20}.hidden{display:none!important}#view{min-height:300px}.subnav{display:flex;gap:6px;overflow-x:auto;padding:5px 0 10px}.subnav .active{border-color:#655199;background:#352c58;color:#e3d7ff}.pager{display:flex;justify-content:space-between;margin:12px 0}.footnote{margin-top:18px;color:#75819a;font-size:10px}
@media(max-width:760px){.grid.four{grid-template-columns:repeat(2,minmax(0,1fr))}.grid{grid-template-columns:1fr}.form-grid{grid-template-columns:1fr}.shell{width:calc(100% - 20px);padding-top:12px}.page-head{align-items:start;flex-direction:column}.card,.panel{padding:13px}}@media(max-width:370px){h1{font-size:18px}.metric strong{font-size:26px}}
</style></head><body><main class="shell"><header><div class="brand"><div class="mark">P</div><div><p class="eyebrow">Telegram Mini App · Admin</p><h1>Marketing control room</h1></div></div><div class="header-actions"><button class="button small" id="refresh" type="button">Refresh ↻</button></div></header>
<nav class="nav" id="nav"></nav><div id="error" class="error" role="alert"></div><div id="notice" class="notice" role="status"></div><section id="view"></section><p class="footnote">Signed in through Telegram. Every request is checked against the administrator allowlist.</p></main><div id="toast" class="toast hidden" role="status"></div>
<script nonce="__NONCE__">
const tg=window.Telegram?.WebApp,view=document.getElementById('view'),err=document.getElementById('error'),notice=document.getElementById('notice');let tab='overview',pageState={},lastAction=null;const tabs=[['overview','Overview'],['content','Content'],['calendar','Calendar'],['analytics','Analytics'],['strategy','Strategy & AI'],['referrals','Referrals'],['crm','Customers & CRM'],['system','System']];
function node(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=String(text);return e}function btn(label,fn,kind=''){const b=node('button','button '+kind,label);b.type='button';b.addEventListener('click',fn);return b}function field(label,name,value='',type='text',opts={}){const wrap=node('div','field'),l=node('label','',label);l.htmlFor=name;let input;if(opts.options){input=node('select');for(const [v,t] of opts.options){const o=node('option','',t);o.value=v;input.append(o)}input.value=String(value)}else if(type==='textarea'){input=node('textarea');input.value=value??'';if(opts.rows)input.rows=opts.rows}else{input=node('input');input.type=type;input.value=value??''}input.id=name;input.name=name;if(opts.required)input.required=true;if(opts.step)input.step=opts.step;if(opts.min!==undefined)input.min=opts.min;if(opts.max!==undefined)input.max=opts.max;wrap.append(l,input);return wrap}function val(form,key){return form.elements.namedItem(key)?.value??''}function formCard(title,description,submitLabel,onSubmit){const c=node('article','card'),h=node('h3','',title);c.append(h);if(description)c.append(node('p','',description));const f=node('form');f.addEventListener('submit',async e=>{e.preventDefault();await onSubmit(f)});c.append(f);const actions=node('div','actions');const submit=node('button','button primary',submitLabel);submit.type='submit';actions.append(submit);f.append(actions);return [c,f]}function addFields(form,fields){for(const f of fields)form.append(field(...f))}function title(name,desc,actions=[]){view.replaceChildren();const head=node('div','page-head'),left=node('div');left.append(node('h2','',name));if(desc)left.append(node('p','',desc));head.append(left);if(actions.length){const a=node('div','actions');actions.forEach(x=>a.append(x));head.append(a)}view.append(head)}function cardGrid(){const g=node('div','grid');view.append(g);return g}function itemList(items,renderer){if(!items?.length){view.append(node('div','empty','Nothing to show yet.'));return}const list=node('div','items');for(const x of items)list.append(renderer(x));view.append(list)}function pagedList(result,renderer,stateKey,rerender,pageSize=20){const items=result?.items||[],page=Number(pageState[stateKey]||0);itemList(items,renderer);const total=Number.isFinite(Number(result?.total))?Number(result.total):null,hasNext=total!==null?(page+1)*pageSize<total:items.length>=pageSize;if(page>0||hasNext){const nav=node('div','actions');nav.style.justifyContent='center';nav.style.marginTop='12px';nav.append(btn('Previous',()=>{pageState[stateKey]=Math.max(0,page-1);rerender()},'small'),node('span','muted',total===null?`Page ${page+1}`:`Page ${page+1} · ${total} records`),btn('Next',()=>{pageState[stateKey]=page+1;rerender()},'small'));if(page===0)nav.firstChild.disabled=true;if(!hasNext)nav.lastChild.disabled=true;view.append(nav)}}function showError(message){err.textContent=message;err.classList.add('visible')}function clearError(){err.classList.remove('visible')}function flash(message){notice.textContent=message;notice.classList.add('visible');setTimeout(()=>notice.classList.remove('visible'),3500)}function toast(message){const t=document.getElementById('toast');t.textContent=message;t.classList.remove('hidden');setTimeout(()=>t.classList.add('hidden'),2800)}function nice(value){return value===null||value===undefined||value===''?'—':String(value).replaceAll('_',' ')}function jsonBox(value){const pre=node('pre','detail',JSON.stringify(value,null,2));return pre}function dtLocal(value){if(!value)return '';const d=new Date(value);return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16)}function isoFromLocal(value){return new Date(value).toISOString()}async function api(action,params={}){clearError();if(!tg?.initData){throw new Error('Open this Mini App from Telegram using /admin.')}const response=await fetch('/api/admin/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({init_data:tg.initData,action,params})});let result={};try{result=await response.json()}catch{}if(response.status===401||response.status===403)throw new Error('Telegram verification failed. Close this Mini App and reopen it from /admin.');if(!response.ok)throw new Error(result.error||'The request could not be completed.');lastAction=[action,params];return result}async function run(action,params={},success='Saved.'){try{const result=await api(action,params);toast(success);return result}catch(e){showError(e.message||'Request failed.');return null}}function navSetup(){const nav=document.getElementById('nav');nav.replaceChildren();for(const [key,label] of tabs){const b=btn(label,()=>openTab(key));if(tab===key)b.classList.add('active');nav.append(b)}}async function openTab(key){tab=key;navSetup();try{if(key==='overview')await overview();if(key==='content')await contentPage();if(key==='calendar')await calendarPage();if(key==='analytics')await analyticsPage();if(key==='strategy')await strategyPage();if(key==='referrals')await referralsPage();if(key==='crm')await crmPage();if(key==='system')await systemPage()}catch(e){showError(e.message||'Could not load this section.');view.replaceChildren(node('div','empty','Use Refresh to try again.'))}}document.getElementById('refresh').addEventListener('click',()=>openTab(tab));
function metric(label,value,note){const c=node('article','card metric');c.append(node('span','',label),node('strong','',nice(value)),node('p','',note));return c}async function overview(){title('Overview','Content publishing, referral rewards and customer support in one place.');const data=await api('overview');const grid=node('div','grid four');grid.append(metric('Needs review',data.pending_posts,'Content awaiting approval'),metric('Publish queue',data.queued_jobs,'Scheduled or retrying'),metric('Active campaigns',data.active_campaigns,'Referral campaigns'),metric('CRM customers',data.customers,'Customer records'));view.append(grid);const lower=node('div','grid');const a=node('article','card');a.append(node('h3','','Recent content'));const posts=await api('content.list',{page:0});const postItems=posts.items||[];if(!postItems.length)a.append(node('p','muted','No content drafts yet.'));for(const p of postItems.slice(0,6)){const row=node('div','item');row.append(node('div','item-title',p.title||p.topic||'Untitled post'),node('p','muted',`${nice(p.category)} · ${nice(p.status)} · ${nice(p.created_at?.slice(0,16))}`),btn('Open',()=>showPost(p.id),'small'));a.append(row)}const b=node('article','card');b.append(node('h3','','Needs attention'));for(const [label,k] of [['Failed posts','failed_posts'],['Delivery checks','reconciliation_posts'],['Open complaints','open_complaints'],['Follow-ups queued','crm_followups']]){const r=node('div','row');r.style.padding='8px 0';r.append(node('span','muted',label),node('strong','',nice(data[k])));b.append(r)}lower.append(a,b);view.append(lower)}
async function contentPage(){const statuses=[['','All statuses'],['PENDING_APPROVAL','Needs review'],['REVISION_REQUESTED','Revision requested'],['APPROVED','Approved'],['SCHEDULED','Scheduled'],['PUBLISHED','Published'],['REJECTED','Rejected'],['FAILED','Failed'],['RECONCILIATION_REQUIRED','Delivery check']];title('Content pipeline','Generate drafts, review content, schedule or queue publishing.');const toolbar=node('div','toolbar'),sel=node('select');for(const [v,t] of statuses){const o=node('option','',t);o.value=v;sel.append(o)}sel.value=pageState.contentStatus||'';sel.addEventListener('change',()=>{pageState.contentStatus=sel.value;pageState.contentPage=0;contentPage()});toolbar.append(sel);view.append(toolbar);const [c,f]=formCard('Generate new post','AI output is saved as a draft for administrator review.','Generate draft',async form=>{const r=await run('content.generate',{topic:val(form,'topic'),category:val(form,'category'),objective:val(form,'objective'),alternatives:Number(val(form,'alternatives')||1)},'Draft generated.');if(r){pageState.contentStatus='PENDING_APPROVAL';pageState.contentPage=0;await contentPage()}});addFields(f,[['Topic (optional)','topic','','text'],['Category','category','educational_tips'],['Objective','objective','educate'],['Alternatives','alternatives','1','number',{min:1,max:5}]]);view.append(c);const result=await api('content.list',{status:pageState.contentStatus||'',page:pageState.contentPage||0});pagedList(result,p=>{const card=node('article','item'),top=node('div','row wrap');top.append(node('div','item-title',p.title||p.topic||'Untitled post'),node('span','pill '+(p.status==='PUBLISHED'?'good':p.status==='FAILED'?'bad':'warn'),nice(p.status)));card.append(top,node('p','muted',`${nice(p.category)} · ${nice(p.scheduled_at||p.created_at)?.slice(0,16)}`),btn('Open post',()=>showPost(p.id),'small'));return card},'contentPage',contentPage,12)}
async function showPost(id){const p=await api('content.detail',{id});title(p.title||'Content post',`${nice(p.category)} · ${nice(p.status)} · revision ${p.current_revision||'—'}`,[btn('Back to pipeline',()=>contentPage(),'small')]);const box=node('article','card');box.append(node('div','content-preview',p.rendered_content||p.structured_content?.body||'No content body'));const actions=node('div','actions');const act=async(verb,ok)=>{const r=await run('content.transition',{id,verb},ok);if(r)showPost(id)};if(p.status==='PENDING_APPROVAL'){actions.append(btn('Approve',()=>act('approve','Approved.'),'good'),btn('Reject',()=>act('reject','Rejected.'),'danger'),btn('Request revision',()=>act('request_revision','Revision requested.')))}if(p.status==='APPROVED'){actions.append(btn('Publish now',async()=>{if(confirm('Queue this approved post for immediate publishing to the channel?')){const r=await run('content.publish_now',{id},'Queued for publishing.');if(r)showPost(id)}},'primary'),btn('Schedule',()=>schedulePost(id)),btn('Edit body',()=>editPost(id)))}if(['PENDING_APPROVAL','REVISION_REQUESTED','REJECTED'].includes(p.status))actions.append(btn('Edit body',()=>editPost(id)));if(p.status==='SCHEDULED')actions.append(btn('Cancel schedule',async()=>{const r=await run('content.cancel_schedule',{id},'Schedule cancelled.');if(r)showPost(id)},'danger'));if(p.status==='FAILED')actions.append(btn('Return to Approved',async()=>{const r=await run('content.recover',{id},'Returned to Approved.');if(r)showPost(id)}));if(p.status==='RECONCILIATION_REQUIRED'){for(const [v,t] of [['CONFIRMED_PUBLISHED','Confirm published'],['CONFIRMED_NOT_PUBLISHED','Confirm not published'],['CANCEL','Cancel uncertain post']])actions.append(btn(t,async()=>{if(confirm('Confirm this publication outcome? Check the channel first.')){const r=await run('content.reconcile',{id,resolution:v},'Reconciliation saved.');if(r)showPost(id)}}))}if(['PENDING_APPROVAL','REVISION_REQUESTED','REJECTED','APPROVED'].includes(p.status)){const [rc,rf]=formCard('Ask AI to revise','Describe the changes. A new review revision is saved.','Revise with AI',async form=>{const r=await run('content.revise',{id,feedback:val(form,'feedback')},'Revision generated.');if(r)showPost(id)});rf.prepend(field('Revision direction','feedback','','textarea',{required:true}));box.append(rc)}box.append(actions);view.append(box);const rev=node('article','card');rev.style.marginTop='12px';rev.append(node('h3','','Quality review'),jsonBox(p.quality_review||{}),node('h3','section-title','Revision history'),jsonBox(p.revisions||[]));view.append(rev)}async function schedulePost(id){const p=await api('strategy.get');const tz=p.strategy?.default_timezone||'local time';const [c,f]=formCard('Schedule post',`Uses strategy timezone: ${tz}`,'Queue schedule',async form=>{const r=await run('content.schedule',{id,scheduled_at:isoFromLocal(val(form,'scheduled_at'))},'Post scheduled.');if(r)showPost(id)});f.prepend(field('Publication time','scheduled_at','','datetime-local',{required:true}));view.prepend(c)}async function editPost(id){const p=await api('content.detail',{id});const [c,f]=formCard('Edit post body','The title, hook and call to action remain unchanged.','Save revision',async form=>{const r=await run('content.edit',{id,body:val(form,'body')},'Revision saved.');if(r)showPost(id)});f.prepend(field('Replacement body','body',p.structured_content?.body||'','textarea',{required:true,rows:12}));view.prepend(c)}
async function calendarPage(){title('Content calendar','AI suggestions stay proposed until approved. Approved slots only create drafts when you ask.');const [proposal,form]=formCard('Suggest next week','Ask the active model for topic and time suggestions.','Propose calendar',async()=>{const r=await run('calendar.propose',{},'Calendar proposals created.');if(r)calendarPage()});view.append(proposal);const [add,af]=formCard('Add a calendar slot','Create an approved topic slot manually.','Add slot',async f=>{const r=await run('calendar.add',{planned_at:isoFromLocal(val(f,'planned_at')),timezone:val(f,'timezone'),category:val(f,'category'),objective:val(f,'objective'),topic:val(f,'topic')},'Calendar slot added.');if(r)calendarPage()});af.prepend(...[['Planned time','planned_at','','datetime-local',{required:true}],['Timezone','timezone','Africa/Addis_Ababa'],['Category','category','educational_tips'],['Objective','objective','educate'],['Topic','topic','','text',{required:true}]].map(x=>field(...x)));view.append(add);const r=await api('calendar.list',{page:pageState.calendarPage||0});pagedList(r,s=>{const c=node('article','item'),row=node('div','row wrap');row.append(node('div','item-title',s.topic||'Untitled topic'),node('span','pill',nice(s.status)));c.append(row,node('p','muted',`${s.planned_date||''} ${String(s.planned_time||'').slice(0,5)} ${s.timezone||''} · ${nice(s.category)} · ${nice(s.objective)}`),btn('Manage slot',()=>showSlot(s.id),'small'));return c},'calendarPage',calendarPage,20)}async function showSlot(id){const s=await api('calendar.list');const slot=(s.items||[]).find(x=>x.id===id)||await api('calendar.detail',{id});title(slot.topic||'Calendar slot',`${slot.planned_date} ${slot.planned_time} ${slot.timezone} · ${nice(slot.status)}`,[btn('Back to calendar',()=>calendarPage(),'small')]);const c=node('article','card');c.append(node('p','content-preview',slot.topic||''),node('p','muted',`${nice(slot.category)} · ${nice(slot.objective)}`));const a=node('div','actions');if(slot.status==='PROPOSED')a.append(btn('Approve slot',async()=>{const r=await run('calendar.status',{id,verb:'approve'},'Slot approved.');if(r)calendarPage()},'good'));if(slot.status==='APPROVED')a.append(btn('Generate draft',async()=>{const r=await run('calendar.generate',{id},'Draft generated.');if(r)openTab('content')},'primary'));if(['APPROVED','PROPOSED'].includes(slot.status))a.append(btn('Cancel',async()=>{const r=await run('calendar.status',{id,verb:'cancel'},'Slot cancelled.');if(r)calendarPage()},'danger'),btn('Edit',()=>editSlot(slot)));c.append(a);view.append(c)}async function editSlot(s){const [c,f]=formCard('Edit calendar slot','','Save changes',async form=>{const r=await run('calendar.edit',{id:s.id,planned_at:isoFromLocal(val(form,'planned_at')),timezone:val(form,'timezone'),category:val(form,'category'),objective:val(form,'objective'),topic:val(form,'topic')},'Slot updated.');if(r)calendarPage()});f.prepend(...[['Planned time','planned_at',dtLocal(`${s.planned_date}T${s.planned_time}`),'datetime-local',{required:true}],['Timezone','timezone',s.timezone||'Africa/Addis_Ababa'],['Category','category',s.category||''],['Objective','objective',s.objective||''],['Topic','topic',s.topic||'','textarea',{required:true}]].map(x=>field(...x)));view.prepend(c)}
async function analyticsPage(){title('Analytics & reports','Recorded database activity. No impressions or channel views are inferred.');const toolbar=node('div','toolbar');const sel=node('select');for(const [v,t] of [['day','Today'],['week','Last 7 days'],['month','Last 30 days']]){const o=node('option','',t);o.value=v;sel.append(o)}sel.value=pageState.analyticsPeriod||'week';const load=btn('Load report',async()=>{pageState.analyticsPeriod=sel.value;await analyticsPage()},'primary');toolbar.append(sel,load);view.append(toolbar);const data=await api('analytics.get',{period:sel.value});view.append(jsonBox(data));const crmBtn=btn('Open CRM analytics',()=>{tab='crm';navSetup();crmPage('analytics')});view.append(crmBtn)}
const strategyFields=[['business_description','Business description'],['target_audience','Target audience'],['geographic_market','Geographic market'],['brand_voice','Brand voice'],['channel_description','Channel description'],['default_timezone','Business timezone'],['posting_frequency','Posting frequency'],['promotional_content_limit','Promotion limit'],['marketing_objectives','Marketing objectives'],['available_services','Available services'],['language_preferences','Languages'],['content_rules','Content rules JSON'],['approved_ctas','Approved calls to action'],['approved_contact_details','Approved contact details'],['prohibited_claims','Prohibited claims'],['preferred_posting_times','Preferred posting times'],['content_categories','Content categories']];async function strategyPage(){title('Strategy & AI','Manage the approved strategy that guides content generation.');const data=await api('strategy.get'),strategy=data.strategy||{};const providerCard=node('article','card');providerCard.append(node('h3','','Active AI model'));providerCard.append(node('p','muted',`${nice(data.active_provider?.active_provider)} · ${nice(data.active_provider?.active_model_display_name||data.active_provider?.active_model_id)}`),btn('Test current provider',async()=>{const r=await run('settings.provider_test',{},'Provider connection test succeeded.');if(r)toast(`${r.provider} / ${r.model_id} responded.`)},'small'));const [pc,pf]=formCard('Change AI model','Only configured providers and available catalog models can be selected.','Save model',async f=>{const r=await run('settings.provider',{provider:val(f,'provider'),model_id:val(f,'model_id')},'AI model updated.');if(r)strategyPage()});const providers=[...(data.configured_providers||[])].map(x=>[x,x]),selectedProvider=providers.some(x=>x[0]===data.active_provider?.active_provider)?data.active_provider.active_provider:(providers[0]?.[0]||'');const ms=(data.models||[]).filter(x=>(data.configured_providers||[]).includes(x.provider_key));const currentModels=ms.filter(x=>x.provider_key===selectedProvider);pf.prepend(field('Configured provider','provider',selectedProvider,'text',{options:providers}));pf.prepend(field('Available model','model_id',currentModels[0]?.model_id||'','text',{options:currentModels.map(x=>[x.model_id,`${x.provider_key} · ${x.display_name}`])}));const modelSelect=pf.querySelector('[name=model_id]'),providerSelect=pf.querySelector('[name=provider]');providerSelect?.addEventListener('change',()=>{const options=ms.filter(x=>x.provider_key===providerSelect.value);modelSelect.replaceChildren(...options.map(m=>{const o=node('option','',m.display_name);o.value=m.model_id;return o}))});providerCard.append(pc);view.append(providerCard);const grid=node('div','grid');for(const [key,label] of strategyFields){const current=strategy[key];const value=Array.isArray(current)?current.join('; '):typeof current==='object'&&current!==null?JSON.stringify(current,null,2):current??'';const [c,f]=formCard(label,key==='content_rules'?'For lists, separate entries with semicolons. Content rules must be a JSON object.':'', 'Save',async form=>{let value=val(form,'value');if(['marketing_objectives','available_services','language_preferences','approved_ctas','approved_contact_details','prohibited_claims','preferred_posting_times','content_categories'].includes(key))value=value.split(';').map(x=>x.trim()).filter(Boolean);if(key==='content_rules'){try{value=JSON.parse(value)}catch{showError('Content rules need valid JSON.');return}}if(key==='promotional_content_limit')value=Number(value);const r=await run('strategy.update',{field:key,value},`${label} updated.`);if(r)strategyPage()});f.prepend(field(label,'value',value,key==='content_rules'?'textarea':'text',{required:true}));grid.append(c)}view.append(grid)}
const referralTabs=[['campaigns','Campaigns'],['participants','Participants'],['rewards','Rewards'],['withdrawals','Withdrawals'],['risks','Risk review'],['ledger','Ledger'],['analytics','Analytics'],['settings','Settings']];let refTab='campaigns';async function referralsPage(sub){if(sub)refTab=sub;title('Referral management','Campaigns, reward approvals, withdrawal decisions and risk reviews.');const nav=node('div','subnav');for(const [key,label] of referralTabs){const b=btn(label,()=>{refTab=key;referralsPage()},'small');if(refTab===key)b.classList.add('active');nav.append(b)}view.append(nav);if(refTab==='campaigns')return campaignList();if(refTab==='participants')return referralList('referrals.participants','Referral participants');if(refTab==='rewards')return rewardList();if(refTab==='withdrawals')return withdrawalList();if(refTab==='risks')return riskList();if(refTab==='ledger')return referralList('referrals.ledger','Reward ledger');if(refTab==='analytics'){const data=await api('referrals.analytics',{period:pageState.refPeriod||'week'});view.append(node('div','toolbar'));view.lastChild.append(...[['day','Today'],['week','Week'],['month','Month']].map(([v,l])=>btn(l,()=>{pageState.refPeriod=v;referralsPage('analytics')},'small')));view.append(jsonBox(data));return}if(refTab==='settings'){const data=await api('referrals.settings');view.append(jsonBox(data));return}}
async function campaignList(){const actions=[btn('Create campaign',()=>campaignForm(),'primary'),btn('Compare campaigns',()=>campaignComparisonPage(),'small')];const statusSel=node('select');for(const [v,l] of [['','All campaigns'],['DRAFT','Draft'],['SCHEDULED','Scheduled'],['ACTIVE','Active'],['PAUSED','Paused'],['COMPLETED','Completed'],['EXHAUSTED','Exhausted'],['CANCELLED','Cancelled']]){const o=node('option','',l);o.value=v;statusSel.append(o)}statusSel.value=pageState.campaignStatus||'';statusSel.addEventListener('change',()=>{pageState.campaignStatus=statusSel.value;pageState.campaignPage=0;campaignList()});const c=node('div','toolbar');c.append(statusSel,...actions);view.append(c);const r=await api('referrals.campaigns',{status:statusSel.value,page:pageState.campaignPage||0});pagedList(r,x=>{const card=node('article','item'),row=node('div','row wrap');row.append(node('div','item-title',x.name),node('span','pill '+(x.status==='ACTIVE'?'good':'warn'),nice(x.status)));card.append(row,node('p','muted',`${nice(x.reward_type)} · ${x.reward_type==='PERCENTAGE'?x.reward_percentage+'%':x.reward_amount+' '+x.currency} · ${x.campaign_start_at?.slice(0,10)||''} to ${x.campaign_end_at?.slice(0,10)||''}`),btn('Manage',()=>campaignDetail(x.id),'small'));return card},'campaignPage',campaignList,20)}async function campaignComparisonPage(){title('Campaign comparison','Performance by campaign.',[btn('Back to campaigns',()=>campaignList(),'small')]);const r=await api('referrals.compare',{page:pageState.comparePage||0});pagedList(r,x=>{const c=node('article','item');c.append(jsonBox(x));return c},'comparePage',campaignComparisonPage,6)}async function campaignDetail(id){const result=await api('referrals.campaign',{id}),c=result.campaign;title(c.name,'Referral campaign and verified payment performance.');view.append(jsonBox({campaign:c,report:result.report}));const a=node('div','actions');if(['DRAFT','SCHEDULED','PAUSED'].includes(c.status))a.append(btn('Activate',async()=>{const r=await run('referrals.campaign_status',{id,status:'ACTIVE'},'Campaign activated.');if(r)campaignDetail(id)},'good'));if(['ACTIVE','SCHEDULED'].includes(c.status))a.append(btn('Pause',async()=>{const r=await run('referrals.campaign_status',{id,status:'PAUSED'},'Campaign paused.');if(r)campaignDetail(id)},'danger'));if(c.status==='DRAFT')a.append(btn('Edit draft',()=>campaignForm(c)));if(c.status==='ACTIVE')for(const [purpose,label] of [['announcement','Announcement draft'],['faq','FAQ draft'],['reminder','Reminder draft']])a.append(btn(label,async()=>{const r=await run('referrals.campaign_promote',{id,purpose},'Content draft created for review.');if(r)openTab('content')}));a.append(btn('Back to campaigns',()=>referralsPage()));view.append(a)}
function campaignForm(existing){title(existing?'Edit campaign draft':'Create referral campaign','Set reward terms, budget and participant-facing rules.');const [c,f]=formCard(existing?'Update campaign':'New campaign','All terms are validated before saving. A saved draft is not active until explicitly activated.','Save draft',async form=>{const currency=val(form,'currency').toUpperCase(),type=val(form,'reward_type'),start=isoFromLocal(val(form,'campaign_start_at')),end=isoFromLocal(val(form,'campaign_end_at'));const draft={name:val(form,'name'),description:val(form,'description'),objective:val(form,'objective'),reward_type:type,reward_amount:type==='FIXED'?val(form,'reward_value'):null,reward_percentage:type==='PERCENTAGE'?val(form,'reward_value'):null,currency,currency_minor_units:Number(val(form,'currency_minor_units')),minimum_qualifying_amount:val(form,'minimum_qualifying_amount'),minimum_withdrawal_amount:val(form,'minimum_withdrawal_amount'),budget_limit:val(form,'budget_limit')||null,campaign_start_at:start,campaign_end_at:end,eligible_services:val(form,'eligible_services').split(';').map(x=>x.trim()).filter(Boolean),target_audience:val(form,'target_audience'),landing_message:val(form,'landing_message')||null,terms:val(form,'terms'),budget_reserves_pending:val(form,'budget_reserves_pending')==='true',maximum_reward_per_order:val(form,'maximum_reward_per_order')||null,maximum_reward_per_customer:val(form,'maximum_reward_per_customer')||null,maximum_reward_per_referrer:val(form,'maximum_reward_per_referrer')||null,attribution_window_days:Number(val(form,'attribution_window_days')),new_customer_only:val(form,'new_customer_only')==='true',reward_requires_manual_approval:val(form,'reward_requires_manual_approval')==='true',maximum_referrals_per_participant:val(form,'maximum_referrals_per_participant')||null,maximum_referral_posts_per_week:Number(val(form,'maximum_referral_posts_per_week')),minimum_promotion_spacing_hours:Number(val(form,'minimum_promotion_spacing_hours'))};const r=existing?await run('referrals.campaign_update',{id:existing.id,draft},'Campaign draft updated.'):await run('referrals.campaign_create',{draft,activate:false},'Campaign draft created.');if(r)referralsPage('campaigns')});const now=new Date(),end=new Date(now.getTime()+30*86400000);const defs=[['Name','name',existing?.name||'','text',{required:true}],['Description','description',existing?.description||'','textarea',{required:true}],['Objective','objective',existing?.objective||'','text',{required:true}],['Reward type','reward_type',existing?.reward_type||'FIXED','text',{options:[['FIXED','Fixed amount'],['PERCENTAGE','Percentage']]}],['Reward amount or percentage','reward_value',existing?.reward_amount??existing?.reward_percentage??'100','number',{required:true,step:'0.0001'}],['Currency','currency',existing?.currency||'ETB'],['Currency decimal places','currency_minor_units',existing?.currency_minor_units??2,'number',{required:true,min:0,max:4}],['Minimum qualifying purchase','minimum_qualifying_amount',existing?.minimum_qualifying_amount??0,'number',{required:true,step:'0.01'}],['Minimum withdrawal','minimum_withdrawal_amount',existing?.minimum_withdrawal_amount??100,'number',{required:true,step:'0.01'}],['Campaign budget (optional)','budget_limit',existing?.budget_limit??'','number',{step:'0.01'}],['Starts','campaign_start_at',dtLocal(existing?.campaign_start_at)||dtLocal(now),'datetime-local',{required:true}],['Ends','campaign_end_at',dtLocal(existing?.campaign_end_at)||dtLocal(end),'datetime-local',{required:true}],['Eligible services (semicolon list; blank = all)','eligible_services',(existing?.eligible_services||[]).join('; ')],['Target audience','target_audience',existing?.target_audience||'University and college students'],['Landing message (optional)','landing_message',existing?.landing_message||'','textarea'],['Participant-facing terms','terms',existing?.terms||'','textarea',{required:true,rows:6}],['Maximum reward per order','maximum_reward_per_order',existing?.maximum_reward_per_order??'','number',{step:'0.01'}],['Maximum per customer','maximum_reward_per_customer',existing?.maximum_reward_per_customer??'','number',{step:'0.01'}],['Maximum per referrer','maximum_reward_per_referrer',existing?.maximum_reward_per_referrer??'','number',{step:'0.01'}],['Attribution window days','attribution_window_days',existing?.attribution_window_days??30,'number',{min:1,max:365}],['Maximum referrals per participant','maximum_referrals_per_participant',existing?.maximum_referrals_per_participant??'','number',{min:1,max:10000}],['Promotion posts per week','maximum_referral_posts_per_week',existing?.maximum_referral_posts_per_week??2,'number',{min:0,max:20}],['Hours between promotions','minimum_promotion_spacing_hours',existing?.minimum_promotion_spacing_hours??72,'number',{min:0,max:8760}],['Reserve pending rewards in budget','budget_reserves_pending',String(existing?.budget_reserves_pending??true),'text',{options:[['true','Yes'],['false','No']]}],['First-time customers only','new_customer_only',String(existing?.new_customer_only??true),'text',{options:[['true','Yes'],['false','No']]}],['Require manual reward approval','reward_requires_manual_approval',String(existing?.reward_requires_manual_approval??true),'text',{options:[['true','Yes'],['false','No']]}]];for(const d of defs)f.prepend(field(...d));view.prepend(c)}
async function referralList(action,label,stateKey=action.replaceAll('.','_')){title(label);const r=await api(action,{page:pageState[stateKey]||0});pagedList(r,x=>{const c=node('article','item');c.append(jsonBox(x));return c},stateKey,()=>referralList(action,label,stateKey),20)}async function rewardList(){title('Reward approvals');const r=await api('referrals.rewards',{status:'PENDING_APPROVAL',page:pageState.rewardPage||0});pagedList(r,x=>{const c=node('article','item');c.append(node('div','item-title',`${x.reward_amount} ${x.currency} · ${nice(x.status)}`),node('p','muted',`Reward ${String(x.id).slice(0,8)} · risk ${nice(x.risk_status)} · ${x.created_at?.slice(0,16)||''}`));if(x.status==='PENDING_APPROVAL')c.append(btn('Approve reward',async()=>{const r=await run('referrals.reward_approve',{id:x.id},'Reward approved.');if(r)rewardList()},'good'));return c},'rewardPage',rewardList,20)}async function withdrawalList(){title('Withdrawal requests','Payout details are masked here. Review full payout details in the bot private admin flow.');const r=await api('referrals.withdrawals',{page:pageState.withdrawalPage||0});pagedList(r,x=>{const c=node('article','item');c.append(node('div','item-title',`${x.requested_amount} ${x.currency} · ${nice(x.status)}`),node('p','muted',`${x.payout_method} · ${x.payout_details_masked} · requester ${x.telegram_user_id||'unknown'} · ${x.created_at?.slice(0,16)||''}`));if(['RESERVED','UNDER_REVIEW','APPROVED'].includes(x.status)){const f=node('div','form-grid'),decision=field('Decision','decision','APPROVE','text',{options:x.status==='APPROVED'?[['PAID','Mark as paid']]:[['APPROVE','Approve'],['REJECT','Reject']]}),reason=field('Reason (required for rejection)','reason',''),ref=field('Payment reference (required for paid)','payment_reference','');f.append(decision,reason,ref);c.append(f,btn('Save decision',async()=>{const d=f.querySelector('[name=decision]').value;const data={id:x.id,decision:d,reason:f.querySelector('[name=reason]').value,payment_reference:f.querySelector('[name=payment_reference]').value};const r=await run('referrals.withdrawal_decide',data,'Withdrawal decision saved.');if(r)withdrawalList()},'primary'))}return c},'withdrawalPage',withdrawalList,20)}async function riskList(){title('Open risk reviews','Record a reason for each decision.');const r=await api('referrals.risks',{page:pageState.riskPage||0});pagedList(r,x=>{const c=node('article','item');c.append(node('div','item-title',`${nice(x.risk_type)} · ${nice(x.severity)}`),node('p','muted',`User ${x.referred_telegram_user_id||'—'} · ${x.details||''}`));const f=node('div','form-grid');f.append(field('Review reason','reason','','text',{required:true}));c.append(f,btn('Clear',async()=>{const reason=f.querySelector('input').value;const r=await run('referrals.risk_resolve',{id:x.id,outcome:'CLEAR',reason},'Risk marked clear.');if(r)riskList()},'good'),btn('Confirm violation',async()=>{const reason=f.querySelector('input').value;const r=await run('referrals.risk_resolve',{id:x.id,outcome:'CONFIRM_VIOLATION',reason},'Violation recorded.');if(r)riskList()},'danger'));return c},'riskPage',riskList,20)}
const crmTabs=[['customers','Customers'],['orders','Orders'],['complaints','Complaints'],['followups','Follow-ups'],['feedback','Feedback'],['outcomes','Outcomes'],['analytics','Analytics'],['settings','Settings']];let crmTab='customers';async function crmPage(sub){if(sub)crmTab=sub;title('CRM & customer activity','Private customer, order, complaint and follow-up controls.');const nav=node('div','subnav');for(const [key,label] of crmTabs){const b=btn(label,()=>{crmTab=key;crmPage()},'small');if(crmTab===key)b.classList.add('active');nav.append(b)}view.append(nav);if(crmTab==='customers')return customerList();if(crmTab==='orders')return orderList();if(crmTab==='complaints')return complaintList();if(crmTab==='followups')return followupList();if(crmTab==='feedback')return referralList('crm.feedback','Customer feedback','feedbackPage');if(crmTab==='outcomes')return referralList('crm.outcomes','Academic outcomes','outcomePage');if(crmTab==='analytics'){const r=await api('crm.analytics');view.append(jsonBox(r),btn('Generate internal recommendations',async()=>{const a=await run('crm.recommendations',{},'Recommendations generated.');if(a){title('CRM recommendations','Internal hypotheses, not sent to customers.');view.append(jsonBox(a.recommendations))}}));return}if(crmTab==='settings')return crmSettings()}
async function customerList(){const toolbar=node('div','toolbar'),q=field('Find by name, Telegram username, or exact user ID','query',pageState.customerQuery||'');const search=btn('Search',()=>{pageState.customerQuery=q.querySelector('input').value;pageState.customerPage=0;customerList()},'primary');const life=node('select');for(const [v,l] of [['','All customers'],['NEW_LEAD','New leads'],['ACTIVE_LEAD','Active leads'],['FIRST_ORDER','First order'],['ACTIVE_CUSTOMER','Active customers'],['COMPLETED_CUSTOMER','Completed customers'],['REPEAT_CUSTOMER','Repeat customers'],['INACTIVE_CUSTOMER','Inactive customers'],['DO_NOT_CONTACT','Do not contact']]){const o=node('option','',l);o.value=v;life.append(o)}life.value=pageState.customerLifecycle||'';life.addEventListener('change',()=>{pageState.customerLifecycle=life.value;pageState.customerPage=0;customerList()});toolbar.append(q,life,search,btn('Register order',()=>createOrder(),'small'));view.append(toolbar);const r=await api('crm.customers',{query:pageState.customerQuery||'',lifecycle:pageState.customerLifecycle||'',page:pageState.customerPage||0});const desc=view.querySelector('.page-head p');if(desc)desc.textContent=`${r.total||0} records found. Select a customer to view profile and history.`;pagedList(r,x=>{const c=node('article','item'),row=node('div','row wrap');row.append(node('div','item-title',x.display_name||'Customer'),node('span','pill',nice(x.lifecycle_status)));c.append(row,node('p','muted',`Telegram ${x.telegram_user_id} · @${x.telegram_username||'—'} · ${x.submitted_order_count||0} orders · ${nice(x.feedback_status)}`),btn('Open profile',()=>customerDetail(x.id),'small'));return c},'customerPage',customerList,20)}function navForCrm(){const n=node('div','subnav');for(const [key,label] of crmTabs){const b=btn(label,()=>{crmTab=key;crmPage()},'small');if(key===crmTab)b.classList.add('active');n.append(b)}return n}async function customerDetail(id){const x=await api('crm.customer',{id});title(x.display_name||'Customer profile',`Telegram ${x.telegram_user_id} · ${x.telegram_username?'@'+x.telegram_username:'no username'}`,[btn('Back to customers',()=>crmPage('customers'),'small')]);view.append(jsonBox(x));const a=node('div','actions');a.append(btn(x.lifecycle_status==='DO_NOT_CONTACT'?'Allow optional messages':'Exclude from optional messages',async()=>{const excluded=x.lifecycle_status!=='DO_NOT_CONTACT';const r=await run('crm.customer_exclude',{id,excluded},'Customer contact setting updated.');if(r)customerDetail(id)},x.lifecycle_status==='DO_NOT_CONTACT'?'good':'danger'),btn('Register order',()=>createOrder(x.telegram_user_id)));view.append(a)}async function createOrder(customerId=''){const [c,f]=formCard('Register customer order','Records service workflow only; does not record a payment.','Create order',async form=>{const r=await run('crm.order_create',{telegram_user_id:Number(val(form,'telegram_user_id')),service:val(form,'service'),description:val(form,'description')},'Order registered.');if(r)crmPage('orders')});f.prepend(...[['Customer Telegram user ID','telegram_user_id',customerId,'number',{required:true}],['Service category','service','','text',{required:true}],['Order description','description','','textarea',{required:true}]].map(x=>field(...x)));view.prepend(c)}async function orderList(){const r=await api('crm.orders',{page:pageState.orderPage||0});pagedList(r,x=>{const c=node('article','item'),row=node('div','row wrap');row.append(node('div','item-title',`${nice(x.service_category)} · ${nice(x.status)}`),node('span','tag',String(x.id).slice(0,8)));c.append(row,node('p','muted',`Customer ${x.customer_id} · ${x.submitted_at?.slice(0,16)||''}`));const transitions={SUBMITTED:['RECEIVED_BY_ADMIN','CANCELLED'],RECEIVED_BY_ADMIN:['IN_PROGRESS','WAITING_FOR_CUSTOMER','CANCELLED'],IN_PROGRESS:['WAITING_FOR_CUSTOMER','READY_FOR_DELIVERY','CANCELLED'],WAITING_FOR_CUSTOMER:['IN_PROGRESS','READY_FOR_DELIVERY','CANCELLED'],READY_FOR_DELIVERY:['DELIVERED','IN_PROGRESS','CANCELLED']};const s=node('select');for(const v of transitions[x.status]||[x.status]){const o=node('option','',nice(v));o.value=v;s.append(o)}c.append(s,btn('Update status',async()=>{const r=await run('crm.order_status',{id:x.id,status:s.value},'Order updated.');if(r)orderList()},'small'));return c},'orderPage',orderList,20)}async function complaintList(){const toolbar=node('div','toolbar'),status=node('select');for(const [v,l] of [['OPEN','Open'],['UNDER_REVIEW','In review'],['RESOLVED','Resolved'],['CLOSED','Closed'],['','All complaints']]){const o=node('option','',l);o.value=v;status.append(o)}status.value=pageState.complaintStatus||'OPEN';status.addEventListener('change',()=>{pageState.complaintStatus=status.value;pageState.complaintPage=0;complaintList()});toolbar.append(status);view.append(toolbar);const r=await api('crm.complaints',{status:status.value,page:pageState.complaintPage||0});pagedList(r,x=>{const c=node('article','item');c.append(node('div','item-title',`Complaint · ${nice(x.status)} · ${x.created_at?.slice(0,16)||''}`),node('p','content-preview',x.description||''),node('p','muted',`Customer ${x.customer_id} · Order ${x.order_id||'—'}`));const f=field('Resolution note','notes','','textarea');c.append(f);for(const status of ['UNDER_REVIEW','RESOLVED'])c.append(btn(status==='UNDER_REVIEW'?'Mark in review':'Resolve',async()=>{const r=await run('crm.complaint_update',{id:x.id,status,notes:f.querySelector('textarea').value},'Complaint updated.');if(r)complaintList()},status==='RESOLVED'?'good':'small'));return c},'complaintPage',complaintList,20)}async function followupList(){const c=node('div','toolbar'),s=node('select');for(const [v,l] of [['','All'],['SCHEDULED','Scheduled'],['SENT','Sent'],['FAILED','Failed'],['CANCELLED','Cancelled']]){const o=node('option','',l);o.value=v;s.append(o)}s.value=pageState.followupStatus||'SCHEDULED';s.addEventListener('change',()=>{pageState.followupStatus=s.value;pageState.followupPage=0;followupList()});c.append(s);view.append(c);const r=await api('crm.followups',{status:s.value,page:pageState.followupPage||0});pagedList(r,x=>{const card=node('article','item');card.append(node('div','item-title',`${nice(x.follow_up_type)} · ${nice(x.status)}`),node('p','muted',`Job ${String(x.id).slice(0,8)} · Customer ${x.customer_id} · ${x.scheduled_at?.slice(0,16)||''}`));if(x.status==='SCHEDULED')card.append(btn('Cancel follow-up',async()=>{const r=await run('crm.followup_cancel',{id:x.id},'Follow-up cancelled.');if(r)followupList()},'danger small'));return card},'followupPage',followupList,20)}async function crmSettings(){const x=await api('crm.settings'),controls=x.controls||{};const card=node('article','card');card.append(node('h3','','Follow-up controls'),node('p','muted',`Timezone ${controls.timezone||'—'} · paused ${controls.paused?'yes':'no'}`),btn(controls.paused?'Resume follow-ups':'Pause all follow-ups',async()=>{const r=await run('crm.followups_pause',{paused:!controls.paused},'Follow-up control updated.');if(r)crmSettings()},controls.paused?'good':'danger'));view.append(card);itemList(x.settings,s=>{const c=node('article','item');c.append(node('div','item-title',nice(s.follow_up_type)),node('p','muted',`Enabled ${s.enabled?'yes':'no'} · delay ${s.delay_seconds} seconds`));const f=node('div','form-grid');f.append(field('Enabled','enabled',String(s.enabled),'text',{options:[['true','Yes'],['false','No']]}),field('Delay seconds','delay_seconds',s.delay_seconds,'number',{min:0,max:31536000}));c.append(f,btn('Save',async()=>{const r=await run('crm.followup_setting',{follow_up_type:s.follow_up_type,enabled:f.querySelector('[name=enabled]').value==='true',delay_seconds:Number(f.querySelector('[name=delay_seconds]').value)},'Follow-up setting saved.');if(r)crmSettings()},'small'));return c})}
async function systemPage(){title('System status','Worker and publishing queue status.');const x=await api('status.get');view.append(jsonBox(x));const b=node('div','actions');b.append(btn('Test channel permissions',async()=>{const r=await run('status.channel_test',{},'Channel permissions verified.');if(r)toast(`Connected to ${r.channel_title||'channel'}.`)},'primary'),btn('Review failed posts',()=>{tab='content';pageState.contentStatus='FAILED';navSetup();contentPage()}),btn('Review uncertain sends',()=>{tab='content';pageState.contentStatus='RECONCILIATION_REQUIRED';navSetup();contentPage()}));view.append(b)}
if(tg?.initData){tg.ready();tg.expand();tg.setHeaderColor?.('#0b1020');tg.setBackgroundColor?.('#0b1020')}navSetup();openTab('overview').catch(e=>showError(e.message));
</script></body></html>"""

_HTML = _ADMIN_HTML


def _query_count(client: Client, table: str, filters: tuple[tuple[str, object], ...] = (), statuses: tuple[str, ...] | None = None) -> int:
    query = client.table(table).select("id", count="exact").limit(1)
    for column, expected in filters:
        query = query.eq(column, expected)
    if statuses:
        query = query.in_("status", list(statuses))
    result = query.execute()
    return int(getattr(result, "count", 0) or 0)


def _load_dashboard(settings: Settings) -> dict[str, object]:
    metrics: dict[str, object] = {}
    errors: list[str] = []
    try:
        client = SupabaseDatabase(settings).client
    except Exception as exc:
        logger.warning("Mini App dashboard database setup failed (%s)", type(exc).__name__)
        return {"data_errors": ["database"], "recent_posts": None}

    queries = {
        "pending_posts": ("content_posts", (("status", "PENDING_APPROVAL"),), None),
        "queued_jobs": ("scheduled_jobs", (), ("PENDING", "PROCESSING", "RETRY_WAIT")),
        "active_campaigns": ("referral_campaigns", (("status", "ACTIVE"),), None),
        "customers": ("crm_customers", (), None),
        "failed_posts": ("content_posts", (("status", "FAILED"),), None),
        "reconciliation_posts": ("content_posts", (("status", "RECONCILIATION_REQUIRED"),), None),
        "open_complaints": ("crm_customer_complaints", (("status", "OPEN"),), None),
        "crm_followups": ("crm_followup_jobs", (("status", "SCHEDULED"),), None),
    }
    for name, (table, filters, statuses) in queries.items():
        try:
            metrics[name] = _query_count(client, table, filters, statuses)
        except Exception as exc:
            metrics[name] = None
            errors.append(name)
            logger.warning("Mini App dashboard data unavailable: %s (%s)", name, type(exc).__name__)
    try:
        result = client.table("content_posts").select("title,category,status,created_at").order("created_at", desc=True).limit(8).execute()
        metrics["recent_posts"] = getattr(result, "data", None) or []
    except Exception as exc:
        metrics["recent_posts"] = None
        errors.append("recent_posts")
        logger.warning("Mini App dashboard data unavailable: recent_posts (%s)", type(exc).__name__)
    metrics["data_errors"] = errors
    return metrics


def _page(params: dict[str, object]) -> int:
    try:
        return max(0, min(int(params.get("page", 0)), 10000))
    except (TypeError, ValueError):
        return 0


def _text(params: dict[str, object], key: str, default: str = "") -> str:
    value = params.get(key, default)
    return str(value).strip() if value is not None else default


def _aware_datetime(value: object, timezone_name: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
    return parsed


def _telegram_api(token: str, method: str, payload: dict[str, object]) -> dict[str, object]:
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read())
    except Exception as exc:
        raise RuntimeError("Telegram API request failed.") from exc
    if not isinstance(result, dict) or not result.get("ok"):
        description = result.get("description") if isinstance(result, dict) else None
        raise ValueError(str(description or "Telegram rejected the channel check.")[:300])
    data = result.get("result")
    if not isinstance(data, dict):
        raise RuntimeError("Telegram returned an unexpected channel check result.")
    return data


async def _dispatch_action(services: dict[str, object], admin_id: int, action: str, params: dict[str, object]) -> object:
    """Run an allowlisted Mini App read or write against the same repositories as Telegram."""
    content = services["content"]
    settings_repo = services["settings"]
    referrals = services["referrals"]
    crm = services["crm"]
    config = services["config"]
    page = _page(params)

    if config.demo_mode and action in {
        "referrals.campaign_create", "referrals.campaign_update", "referrals.campaign_status",
        "referrals.campaign_promote", "referrals.reward_approve", "referrals.withdrawal_decide",
    }:
        raise ValueError("Referral rewards and payouts are disabled in this free personal demo.")

    if action == "overview":
        return await asyncio.to_thread(_load_dashboard, config)
    if action == "content.list":
        status = _text(params, "status")
        rows = await content.list_posts(status or None, page, 12)
        return {"items": rows, "page": page}
    if action == "content.detail":
        post_id = UUID(_text(params, "id"))
        row = await content.get_post(post_id)
        if not row:
            raise ValueError("Content post not found.")
        row["revisions"] = await content.revisions(post_id)
        return row
    if action == "calendar.list":
        return {"items": await content.calendar_slots(page, 20), "page": page}
    if action == "calendar.detail":
        row = await content.get_calendar_slot(UUID(_text(params, "id")))
        if not row:
            raise ValueError("Calendar slot not found.")
        return row
    if action == "strategy.get":
        strategy = await settings_repo.active_strategy()
        active = await settings_repo.active_provider()
        models = await settings_repo.models()
        return {"strategy": strategy, "active_provider": active, "models": models,
                "configured_providers": [key for key in services["registry"].providers() if services["registry"].is_configured(key)]}
    if action == "analytics.get":
        period = _text(params, "period", "week")
        days = {"day": 1, "week": 7, "month": 30}.get(period)
        if not days:
            raise ValueError("Choose day, week, or month.")
        end = datetime.now(timezone.utc)
        return await services["analytics"].report(end - timedelta(days=days), end)
    if action == "status.get":
        worker = services.get("worker")
        referral_worker = services.get("referral_worker")
        crm_worker = services.get("crm_worker")
        counts = await content.publication_status_counts()
        return {"publication_jobs": counts, "last_published_at": await content.latest_published_at(),
                "active_provider": await settings_repo.active_provider(),
                "channel_configured": bool(config.telegram_channel_id.strip()),
                "scheduler_running": bool(getattr(worker, "running", False)),
                "scheduler_last_poll": getattr(worker, "last_poll_at", None),
                "scheduler_last_error": getattr(worker, "last_error", None),
                "referral_worker_running": bool(referral_worker),
                "referral_worker_last_error": getattr(referral_worker, "last_error", None),
                "crm_worker_running": bool(crm_worker),
                "crm_worker_last_error": getattr(crm_worker, "last_error", None),
                "failed_posts": await content.failed_posts(0, 20),
                "reconciliation_posts": await content.reconciliation_posts(0, 20)}
    if action == "status.channel_test":
        destination = config.telegram_channel_id.strip()
        if not destination:
            raise ValueError("TELEGRAM_CHANNEL_ID is not configured.")
        token = config.telegram_bot_token.get_secret_value()
        try:
            bot = await asyncio.to_thread(_telegram_api, token, "getMe", {})
            chat = await asyncio.to_thread(_telegram_api, token, "getChat", {"chat_id": destination})
            member = await asyncio.to_thread(_telegram_api, token, "getChatMember", {
                "chat_id": destination, "user_id": bot["id"]})
        except ValueError:
            await settings_repo.audit(admin_id, "telegram_channel_test_failed", "telegram_channel", destination,
                                      metadata={"error_type": "channel_permission_check_failed"})
            raise
        except Exception as exc:
            await settings_repo.audit(admin_id, "telegram_channel_test_failed", "telegram_channel", destination,
                                      metadata={"error_type": type(exc).__name__})
            raise ValueError("Telegram could not verify the channel. Check the channel ID and bot permissions.") from exc
        if chat.get("type") != "channel" or member.get("status") not in {"administrator", "creator"} or (
            member.get("status") == "administrator" and not member.get("can_post_messages")
        ):
            await settings_repo.audit(admin_id, "telegram_channel_test_failed", "telegram_channel", destination,
                                      metadata={"error_type": "insufficient_channel_permissions"})
            raise ValueError("The bot must be a channel administrator with permission to post messages.")
        await settings_repo.audit(admin_id, "telegram_channel_test_succeeded", "telegram_channel", destination)
        return {"ok": True, "channel_title": chat.get("title"), "bot_username": bot.get("username"),
                "bot_status": member.get("status"), "can_post_messages": member.get("can_post_messages", True)}

    if action == "referrals.campaigns":
        status = _text(params, "status")
        return {"items": await referrals.list_campaigns(status or None, page, 20), "page": page}
    if action == "referrals.campaign":
        row = await referrals.campaign(UUID(_text(params, "id")))
        if not row:
            raise ValueError("Campaign not found.")
        return {"campaign": row, "report": await referrals.campaign_report(UUID(str(row["id"])))}
    if action == "referrals.analytics":
        period = _text(params, "period", "week")
        return await referrals.analytics(period)
    if action == "referrals.participants":
        return {"items": await referrals.participants(page, 20), "page": page}
    if action == "referrals.rewards":
        status = _text(params, "status")
        return {"items": await referrals.list_rewards(status or None, page, 20), "page": page}
    if action == "referrals.withdrawals":
        status = _text(params, "status")
        return {"items": await referrals.withdrawals(status or None, page, 20), "page": page}
    if action == "referrals.risks":
        return {"items": await referrals.risk_events(page, 20), "page": page}
    if action == "referrals.ledger":
        return {"items": await referrals.ledger_events(page, 20), "page": page}
    if action == "referrals.compare":
        return {"items": await referrals.compare_campaigns(page)}
    if action == "referrals.settings":
        return {"default_currency": config.default_referral_currency,
                "attribution_policy": config.default_referral_attribution_policy,
                "maximum_reward_percentage": config.max_referral_reward_percentage,
                "reward_review_required": config.referral_reward_review_required,
                "risk_review_enabled": config.referral_risk_review_enabled,
                "payout_encryption_configured": bool(config.referral_payout_encryption_key.get_secret_value())}

    if action == "crm.customers":
        rows, count = await crm.search_customers(query=_text(params, "query") or None,
            lifecycle=_text(params, "lifecycle") or None, order_status=_text(params, "order_status") or None,
            service=_text(params, "service") or None, feedback=_text(params, "feedback") or None,
            campaign_id=_text(params, "campaign_id") or None, page=page, page_size=20)
        return {"items": rows, "total": count, "page": page}
    if action == "crm.customer":
        row = await crm.customer_details(_text(params, "id"))
        if not row:
            raise ValueError("Customer not found.")
        return row
    if action == "crm.orders":
        return {"items": await crm.orders(status=_text(params, "status") or None, page=page, page_size=20), "page": page}
    if action == "crm.order":
        row = await crm.get_order(_text(params, "id"))
        if not row:
            raise ValueError("Order not found.")
        return row
    if action == "crm.complaints":
        return {"items": await crm.complaints(status=_text(params, "status") or None, page=page, page_size=20), "page": page}
    if action == "crm.feedback":
        return {"items": await crm.list_feedback(page, 20), "page": page}
    if action == "crm.outcomes":
        return {"items": await crm.list_outcomes(page, 20), "page": page}
    if action == "crm.followups":
        return {"items": await crm.followup_queue(status=_text(params, "status") or None, page=page, page_size=20), "page": page}
    if action == "crm.settings":
        return {"controls": await crm.followup_controls(), "settings": await crm.followup_settings()}
    if action == "crm.analytics":
        end = datetime.now(timezone.utc)
        return await crm.analytics(end - timedelta(days=30), end)
    if action == "crm.recommendations":
        from app.crm.recommendations import generate_crm_recommendations
        now = datetime.now(timezone.utc)
        metrics = await crm.analytics(now - timedelta(days=30), now)
        report = await generate_crm_recommendations(config=config, settings_repository=settings_repo,
            registry=services["registry"], metrics=metrics, usage_logger=services["generator"]._log_usage)
        return {"metrics": metrics, "recommendations": report.model_dump(mode="json")}

    # Mutations. Each operation is separately named and only invokes existing repository rules.
    if action == "content.generate":
        request = GenerationRequest.model_validate({
            "topic": params.get("topic") or None, "category": _text(params, "category", "educational_tips"),
            "objective": _text(params, "objective", "educate"), "alternatives": int(params.get("alternatives", 1)),
        })
        return {"items": await services["generator"].generate(request, admin_id)}
    if action == "content.revise":
        post_id = UUID(_text(params, "id"))
        post = await content.get_post(post_id)
        if not post:
            raise ValueError("Content post not found.")
        feedback = _text(params, "feedback")
        if len(feedback) < 2 or len(feedback) > 2000:
            raise ValueError("Revision direction must be between 2 and 2,000 characters.")
        return await services["generator"].revise(post, feedback, admin_id)
    if action == "content.edit":
        post_id = UUID(_text(params, "id"))
        post = await content.get_post(post_id)
        if not post:
            raise ValueError("Content post not found.")
        body = _text(params, "body")
        if len(body) < 20 or len(body) > 12000:
            raise ValueError("Replacement post body must be between 20 and 12,000 characters.")
        structured = StructuredContent.model_validate(post["structured_content"])
        revised = structured.model_copy(update={"body": body})
        strategy = await settings_repo.active_strategy() or {}
        review = ContentReviewer().review(revised, strategy, await content.recent_summaries())
        updated = await content.save_revision(post_id, revised.model_dump(mode="json"),
            "\n\n---\n\n".join(format_content(revised.model_dump(mode="json"))),
            "Administrator manual edit", post.get("provider_key") or "gemini", post.get("model_id") or "manual", admin_id, review)
        await settings_repo.audit(admin_id, "content_manually_edited", "content_post", str(post_id))
        return updated
    if action == "content.transition":
        post_id = UUID(_text(params, "id"))
        post = await content.get_post(post_id)
        if not post:
            raise ValueError("Content post not found.")
        verb = _text(params, "verb")
        transitions = {"approve": ("PENDING_APPROVAL", "APPROVED"), "reject": ("PENDING_APPROVAL", "REJECTED"),
                       "request_revision": ("PENDING_APPROVAL", "REVISION_REQUESTED")}
        if verb not in transitions:
            raise ValueError("Unsupported content review action.")
        expected, target = transitions[verb]
        if post.get("status") != expected:
            raise ValueError("This post is no longer awaiting that review action.")
        if verb == "approve" and (post.get("quality_review") or {}).get("blocked"):
            raise ValueError("Resolve the blocking content review issues before approving this post.")
        result = await content.transition(post_id, expected, target, admin_id)
        if not result:
            raise ValueError("The post status changed. Refresh the content list and try again.")
        return result
    if action == "content.schedule":
        post_id = UUID(_text(params, "id"))
        strategy = await settings_repo.active_strategy() or {}
        when = _aware_datetime(params.get("scheduled_at"), strategy.get("default_timezone") or config.default_timezone)
        if when <= datetime.now(timezone.utc):
            raise ValueError("Choose a future time.")
        result = await content.schedule(post_id, when, admin_id)
        if not result:
            raise ValueError("Only an approved post can be scheduled.")
        return result
    if action == "content.publish_now":
        post_id = UUID(_text(params, "id"))
        post = await content.get_post(post_id)
        if not post or post.get("status") != "APPROVED":
            raise ValueError("Only approved content can be queued for immediate publishing.")
        result = await content.schedule(post_id, datetime.now(timezone.utc), admin_id)
        if result:
            await settings_repo.audit(admin_id, "publish_now_requested", "content_post", str(post_id))
        return result
    if action == "content.cancel_schedule":
        result = await content.cancel_schedule(UUID(_text(params, "id")), admin_id)
        if not result:
            raise ValueError("This schedule is no longer active.")
        return result
    if action == "content.recover":
        result = await content.recover_failed_publication(UUID(_text(params, "id")), admin_id)
        if not result:
            raise ValueError("This publication is no longer failed.")
        return result
    if action == "content.reconcile":
        resolution = _text(params, "resolution")
        if resolution not in {"CONFIRMED_PUBLISHED", "CONFIRMED_NOT_PUBLISHED", "CANCEL"}:
            raise ValueError("Unsupported publication reconciliation decision.")
        result = await content.resolve_reconciliation(UUID(_text(params, "id")), resolution, admin_id)
        if not result:
            raise ValueError("This publication no longer needs reconciliation.")
        return result

    if action == "calendar.propose":
        return {"items": await services["calendar"].propose_next_week(admin_id)}
    if action == "calendar.status":
        slot_id = UUID(_text(params, "id"))
        slot = await content.get_calendar_slot(slot_id)
        if not slot:
            raise ValueError("Calendar slot not found.")
        verb = _text(params, "verb")
        if verb == "approve":
            ok = await content.set_calendar_status(slot_id, "PROPOSED", "APPROVED", admin_id)
        elif verb == "cancel":
            ok = await content.set_calendar_status(slot_id, str(slot.get("status")), "CANCELLED", admin_id)
        else:
            raise ValueError("Unsupported calendar action.")
        if not ok:
            raise ValueError("This calendar slot has already changed.")
        return {"updated": True}
    if action == "calendar.add":
        strategy = await settings_repo.active_strategy() or {}
        timezone_name = _text(params, "timezone", strategy.get("default_timezone") or config.default_timezone)
        ZoneInfo(timezone_name)
        planned = _aware_datetime(params.get("planned_at"), timezone_name)
        row = await content.add_calendar_slot(planned, timezone_name, _text(params, "category"),
            _text(params, "objective"), _text(params, "topic"), admin_id, strategy.get("id"), "APPROVED")
        if not row:
            raise RuntimeError("Calendar slot could not be saved.")
        return row
    if action == "calendar.edit":
        strategy = await settings_repo.active_strategy() or {}
        timezone_name = _text(params, "timezone", strategy.get("default_timezone") or config.default_timezone)
        ZoneInfo(timezone_name)
        planned = _aware_datetime(params.get("planned_at"), timezone_name)
        ok = await content.update_calendar_slot(UUID(_text(params, "id")), planned, timezone_name,
            _text(params, "category"), _text(params, "objective"), _text(params, "topic"), admin_id)
        if not ok:
            raise ValueError("This calendar slot cannot be edited in its current status.")
        return {"updated": True}
    if action == "calendar.generate":
        slot_id = UUID(_text(params, "id"))
        slot = await content.get_calendar_slot(slot_id)
        if not slot or slot.get("status") != "APPROVED":
            raise ValueError("Only approved calendar slots can generate drafts.")
        generated = await services["generator"].generate(GenerationRequest(
            topic=slot.get("topic"), category=slot.get("category") or "educational_tips",
            objective=slot.get("objective") or "educate", alternatives=1, calendar_slot_id=slot_id), admin_id)
        await content.mark_calendar_generated(slot_id)
        return {"items": generated}

    if action == "referrals.campaign_create":
        draft = ReferralCampaignDraft.model_validate(params.get("draft", {}))
        saved = await referrals.create_campaign(draft, admin_id, uuid4())
        if bool(params.get("activate")):
            saved = await referrals.activate_campaign(UUID(str(saved["id"])), admin_id)
        return saved
    if action == "referrals.campaign_update":
        campaign_id = UUID(_text(params, "id"))
        draft = ReferralCampaignDraft.model_validate(params.get("draft", {}))
        return await referrals.update_campaign_draft(campaign_id, draft, admin_id)
    if action == "referrals.campaign_status":
        status = _text(params, "status")
        return await referrals.set_campaign_status(UUID(_text(params, "id")), status, admin_id)
    if action == "referrals.campaign_promote":
        campaign_id = UUID(_text(params, "id"))
        campaign = await referrals.campaign(campaign_id)
        if not campaign or campaign.get("status") != "ACTIVE" or not await referrals.can_promote(campaign_id):
            raise ValueError("This campaign is paused, expired, exhausted, or at its promotion limit.")
        purpose = _text(params, "purpose", "announcement")
        objectives = {"announcement": "Write the initial campaign announcement.",
                      "faq": "Explain the referral program in a concise FAQ post.",
                      "reminder": "Write a campaign reminder without overstating earnings."}
        if purpose not in objectives:
            raise ValueError("Choose a valid campaign promotion type.")
        generated = await services["generator"].generate(GenerationRequest(
            topic=f"{objectives[purpose]} Campaign: {campaign['name']}", category="referral_campaigns",
            objective=objectives[purpose], alternatives=1, campaign_id=campaign_id,
            campaign_context=referrals.campaign_content_context(campaign)), admin_id)
        return {"items": generated}
    if action == "referrals.reward_approve":
        row = await referrals.approve_reward(UUID(_text(params, "id")), admin_id)
        participant = await referrals.participant_by_id(UUID(str(row["participant_id"])))
        if participant:
            try:
                await asyncio.to_thread(_telegram_api, config.telegram_bot_token.get_secret_value(), "sendMessage", {
                    "chat_id": participant["telegram_user_id"],
                    "text": f"Your referral reward was approved: {row['reward_amount']} {row['currency']}."})
            except Exception as exc:
                logger.info("Mini App referral approval notification failed (%s)", type(exc).__name__)
        return row
    if action == "referrals.withdrawal_decide":
        decision = _text(params, "decision")
        if decision == "REJECT" and len(_text(params, "reason")) < 2:
            raise ValueError("Add a reason when rejecting a withdrawal.")
        if decision == "PAID" and len(_text(params, "payment_reference")) < 1:
            raise ValueError("Add the external payment reference before recording a payout.")
        withdrawal_id = UUID(_text(params, "id"))
        before = await referrals.withdrawal(withdrawal_id)
        row = await referrals.decide_withdrawal(withdrawal_id, decision, admin_id,
            reason=_text(params, "reason") or None, payment_reference=_text(params, "payment_reference") or None)
        if before and before.get("telegram_user_id"):
            user_id = before["telegram_user_id"]
            if decision == "APPROVE":
                message = "Your referral withdrawal was approved. The manual payout is still pending."
            elif decision == "REJECT":
                message = f"Your withdrawal request was declined. Reason: {_text(params, 'reason')[:300]}"
            else:
                message = f"Your withdrawal was marked paid. Amount: {row['requested_amount']} {row['currency']}."
            try:
                await asyncio.to_thread(_telegram_api, config.telegram_bot_token.get_secret_value(), "sendMessage",
                                        {"chat_id": user_id, "text": message})
            except Exception as exc:
                logger.info("Mini App withdrawal notification failed (%s)", type(exc).__name__)
        return row
    if action == "referrals.risk_resolve":
        return await referrals.resolve_risk(UUID(_text(params, "id")), _text(params, "outcome"), admin_id, _text(params, "reason"))

    if action == "crm.customer_exclude":
        ok = await crm.set_customer_exclusion(_text(params, "id"), bool(params.get("excluded")), admin_id)
        if not ok:
            raise ValueError("Customer exclusion setting was not changed.")
        return {"updated": True}
    if action == "crm.order_create":
        user_id = int(params.get("telegram_user_id", 0))
        service_name = _text(params, "service")
        description = _text(params, "description")
        if user_id <= 0 or not service_name or not description:
            raise ValueError("Telegram user ID, service, and description are required.")
        result = await crm.create_order(user_id, service_name, description, admin_id)
        if not result:
            raise ValueError("Order could not be created. Confirm the customer has started the bot.")
        return result
    if action == "crm.order_status":
        allowed = {"RECEIVED_BY_ADMIN", "IN_PROGRESS", "WAITING_FOR_CUSTOMER", "READY_FOR_DELIVERY", "DELIVERED", "CANCELLED"}
        status = _text(params, "status")
        if status not in allowed:
            raise ValueError("Unsupported order status.")
        row = await crm.update_order_status(_text(params, "id"), status, admin_id)
        if not row:
            raise ValueError("Order status was not updated.")
        return row
    if action == "crm.complaint_update":
        status = _text(params, "status")
        if status not in {"OPEN", "UNDER_REVIEW", "RESOLVED"}:
            raise ValueError("Unsupported complaint status.")
        row = await crm.update_complaint(_text(params, "id"), status, admin_id, _text(params, "notes") or None)
        if not row:
            raise ValueError("Complaint could not be updated.")
        return row
    if action == "crm.followup_cancel":
        if not await crm.cancel_followup(_text(params, "id"), admin_id):
            raise ValueError("Follow-up is no longer scheduled.")
        return {"updated": True}
    if action == "crm.followups_pause":
        paused = bool(params.get("paused"))
        if not await crm.pause_followups(paused, admin_id):
            raise ValueError("Follow-up controls could not be updated.")
        return {"paused": paused}
    if action == "crm.followup_setting":
        delay = max(0, min(int(params.get("delay_seconds", 0)), 31536000))
        row = await crm.update_followup_setting(_text(params, "follow_up_type"), bool(params.get("enabled")), delay, admin_id)
        if not row:
            raise ValueError("Follow-up setting could not be updated.")
        return row

    if action == "strategy.update":
        field = _text(params, "field")
        value = params.get("value")
        list_fields = {"marketing_objectives", "available_services", "language_preferences", "approved_ctas",
                       "approved_contact_details", "prohibited_claims", "preferred_posting_times", "content_categories"}
        if field in list_fields and not isinstance(value, list):
            value = [item.strip() for item in str(value or "").split(";") if item.strip()]
        if field == "content_rules" and not isinstance(value, dict):
            import json as _json
            value = _json.loads(str(value))
            if not isinstance(value, dict):
                raise ValueError("Content rules must be a JSON object.")
        if field == "promotional_content_limit":
            value = int(value)
            if not 0 <= value <= 100:
                raise ValueError("Promotion limit must be from 0 to 100.")
        if isinstance(value, str) and len(value) > 4000:
            raise ValueError("Strategy text exceeds the 4,000 character limit.")
        if field == "default_timezone":
            ZoneInfo(str(value))
        result = await settings_repo.update_strategy_field(field, value, admin_id)
        if not result:
            raise RuntimeError("Strategy was not updated.")
        return result
    if action == "settings.provider":
        provider = _text(params, "provider")
        model_id = _text(params, "model_id")
        if provider not in services["registry"].providers() or not services["registry"].is_configured(provider):
            raise ValueError("Choose a configured AI provider.")
        model = await settings_repo.model(provider, model_id)
        if not model or not model.get("enabled") or model.get("availability_status") != "AVAILABLE":
            raise ValueError("Choose an enabled, available model from the catalog.")
        services["registry"].validate_model(provider, model)
        row = await settings_repo.set_active_provider(provider, model_id, model.get("display_name") or model_id, admin_id)
        if not row:
            raise RuntimeError("AI provider setting was not saved.")
        return row
    if action == "settings.provider_test":
        active = await settings_repo.active_provider()
        provider_key = active["active_provider"]
        if not services["registry"].is_configured(provider_key):
            raise ValueError(f"{provider_key.title()} is selected, but its API key is not configured.")
        try:
            response = await services["registry"].create(provider_key).test_connection(active["active_model_id"])
        except Exception as exc:
            await settings_repo.audit(admin_id, "ai_provider_test_failed", "ai_provider_settings", "global",
                                      new={"provider": provider_key, "model_id": active["active_model_id"],
                                           "error_type": type(exc).__name__,
                                           "error_code": getattr(exc, "error_code", None)})
            raise ValueError(f"Provider test failed: {provider_failure_hint(exc)} The active selection was not changed.") from exc
        await settings_repo.audit(admin_id, "ai_provider_test_succeeded", "ai_provider_settings", "global",
                                  new={"provider": provider_key, "model_id": active["active_model_id"]})
        return {"ok": True, "provider": provider_key, "model_id": active["active_model_id"],
                "request_status": getattr(getattr(response, "request_status", None), "value", None)}

    raise ValueError("Unknown administrator action.")


class MiniAppRequestHandler(BaseHTTPRequestHandler):
    server_version = "TelegramAdminMiniApp"
    sys_version = ""

    @property
    def settings(self) -> Settings:
        return self.server.settings  # type: ignore[attr-defined]

    def _headers(self, status: HTTPStatus, content_type: str, body: bytes, nonce: str | None = None) -> None:
        self.send_response(status.value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        script_policy = f"'nonce-{nonce}' https://telegram.org" if nonce else "'none'"
        self.send_header("Content-Security-Policy", f"default-src 'none'; script-src {script_policy}; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path in {"/", "/admin", "/admin/"}:
            nonce = secrets.token_urlsafe(18)
            body = _HTML.replace("__NONCE__", nonce).encode("utf-8")
            self._headers(HTTPStatus.OK, "text/html; charset=utf-8", body, nonce)
            return
        if path == "/healthz":
            self._headers(HTTPStatus.OK, "text/plain; charset=utf-8", b"ok")
            return
        self._headers(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"not found")

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path not in {"/api/admin/dashboard", "/api/admin/action"}:
            self._headers(HTTPStatus.NOT_FOUND, "application/json", b'{"error":"not_found"}')
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = MAX_BODY_BYTES + 1
        if length < 1 or length > MAX_BODY_BYTES:
            self._headers(HTTPStatus.BAD_REQUEST, "application/json", b'{"error":"invalid_request"}')
            return
        try:
            body = json.loads(self.rfile.read(length))
            init_data = body.get("init_data") if isinstance(body, dict) else None
        except (json.JSONDecodeError, UnicodeDecodeError):
            init_data = None
        admin_id = validate_init_data(
            init_data,
            self.settings.telegram_bot_token.get_secret_value(),
            self.settings.admin_ids,
        ) if isinstance(init_data, str) else None
        if admin_id is None:
            self._headers(HTTPStatus.UNAUTHORIZED, "application/json", b'{"error":"telegram_auth_required"}')
            return
        try:
            if path == "/api/admin/dashboard":
                data = _load_dashboard(self.settings)
            else:
                action = body.get("action")
                params = body.get("params", {})
                if not isinstance(action, str) or len(action) > 80 or not isinstance(params, dict):
                    self._headers(HTTPStatus.BAD_REQUEST, "application/json", b'{"error":"invalid_action"}')
                    return
                data = asyncio.run(_dispatch_action(self.server.services, admin_id, action, params))  # type: ignore[attr-defined]
            payload = json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":")).encode("utf-8")
            self._headers(HTTPStatus.OK, "application/json; charset=utf-8", payload)
        except ValueError as exc:
            payload = json.dumps({"error": str(exc)[:500]}, ensure_ascii=False).encode("utf-8")
            self._headers(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", payload)
        except Exception as exc:
            logger.error("Mini App administrator action failed (%s)", type(exc).__name__)
            self._headers(HTTPStatus.SERVICE_UNAVAILABLE, "application/json", b'{"error":"admin_action_unavailable"}')

    def log_message(self, format: str, *args: object) -> None:
        logger.info("Telegram Mini App request from %s", self.client_address[0])


class MiniAppHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], settings: Settings, services: dict[str, object] | None = None) -> None:
        super().__init__(address, MiniAppRequestHandler)
        self.settings = settings
        self.services = services or {}


def start_admin_server(settings: Settings, services: dict[str, object] | None = None) -> tuple[MiniAppHTTPServer, threading.Thread]:
    server = MiniAppHTTPServer((settings.web_host, settings.web_port), settings, services)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, name="telegram-admin-miniapp", daemon=True)
    thread.start()
    logger.info("Telegram Admin Mini App server listening at http://%s:%s", settings.web_host, settings.web_port)
    return server, thread


def stop_admin_server(server: MiniAppHTTPServer, thread: threading.Thread | None = None) -> None:
    server.shutdown()
    server.server_close()
    if thread:
        thread.join(timeout=2)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    server = MiniAppHTTPServer((settings.web_host, settings.web_port), settings)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
