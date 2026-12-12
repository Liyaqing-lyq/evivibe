"""Full before/after source comparison page for the EviVibe console.

Rendered by ``/compare?case=<case_id>`` (human-PR gold standard) or
``/compare?work=<work_id>`` (a locally imported work). The page never invents
a "fixed" version: when no human patch exists, the right column states that
plainly and shows the rule-based improvement suggestions instead.
"""
from __future__ import annotations

_IP_FACE = """<img src="/assets/ip-mascot.png" alt="" width="40" height="40"
  style="object-fit:contain;filter:drop-shadow(0 0 9px rgba(57,198,255,.45))">"""

_CSS = """
:root{color-scheme:dark;--bg:#060c18;--panel:#0c1728;--panel2:#101f34;
--ink:#e8f4ff;--muted:#8aa6c4;--faint:#5f7f9e;--line:rgba(96,178,255,.16);
--brand:#39c6ff;--brand2:#1d7bff;--soft:rgba(57,198,255,.10);
--del:#ff7c86;--add:#5ee6a8;--warn:#f3c674;
font-family:-apple-system,BlinkMacSystemFont,system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--ink)}
body{background-image:radial-gradient(900px 420px at 18% -10%,rgba(29,123,255,.16),transparent 70%),
radial-gradient(760px 420px at 92% 4%,rgba(57,198,255,.10),transparent 70%);min-height:100vh}
a{color:var(--brand);text-decoration:none}
.wrap{max-width:1440px;margin:0 auto;padding:0 28px 90px}
header{position:sticky;top:0;z-index:20;background:rgba(6,12,24,.82);backdrop-filter:blur(22px);
border-bottom:1px solid var(--line)}
.hbar{max-width:1440px;margin:0 auto;padding:14px 28px;display:flex;align-items:center;gap:16px}
.ipface{width:44px;height:44px;display:grid;place-items:center;flex:0 0 auto;
filter:drop-shadow(0 0 12px rgba(57,198,255,.42))}
.htitle{font-size:17px;font-weight:600;letter-spacing:-.02em}
.hsub{font-size:11px;color:var(--muted);margin-top:3px}
.hbar .grow{flex:1}
.btn{border:1px solid var(--line);background:var(--panel);color:var(--ink);
padding:8px 15px;border-radius:10px;font-size:12px;cursor:pointer;transition:.2s}
.btn:hover{border-color:var(--brand);background:var(--soft)}
.btn.main{background:linear-gradient(135deg,#2688ff,#39c6ff);border-color:transparent;color:#04101f;font-weight:600}
.lead{margin:30px 0 0;padding:18px 22px;border:1px solid var(--line);border-radius:18px;
background:linear-gradient(120deg,rgba(29,123,255,.10),rgba(57,198,255,.03));display:flex;gap:16px;align-items:flex-start}
.lead .bubble{flex:1}
.lead h1{margin:0 0 6px;font-size:19px;font-weight:600;letter-spacing:-.02em;line-height:1.45}
.lead p{margin:0;font-size:12.5px;color:var(--muted);line-height:1.8}
.meta{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0 0}
.chip{font-size:11.5px;padding:5px 11px;border-radius:980px;border:1px solid var(--line);
background:var(--panel);color:var(--muted)}
.chip b{color:var(--ink);font-weight:500}
.chip.ok{color:var(--add);border-color:rgba(94,230,168,.3)}
.chip.warn{color:var(--warn);border-color:rgba(243,198,116,.3)}
.files{display:flex;gap:8px;flex-wrap:wrap;margin:26px 0 16px}
.files button{border:1px solid var(--line);background:var(--panel);color:var(--muted);
font-family:ui-monospace,Consolas,monospace;font-size:11.5px;padding:8px 13px;border-radius:9px;cursor:pointer}
.files button:hover{color:var(--ink);border-color:var(--brand)}
.files button.active{color:#04101f;background:linear-gradient(135deg,#2688ff,#39c6ff);border-color:transparent;font-weight:600}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.pane{border:1px solid var(--line);border-radius:16px;overflow:hidden;background:var(--panel);
box-shadow:0 10px 40px rgba(0,0,0,.30)}
.pane.after{border-color:rgba(94,230,168,.22)}
.pane.before{border-color:rgba(255,124,134,.18)}
.pane-h{display:flex;align-items:center;gap:10px;padding:12px 16px;
border-bottom:1px solid var(--line);background:var(--panel2);font-size:12px}
.pane-h .dot{width:7px;height:7px;border-radius:50%;background:var(--del)}
.pane.after .pane-h .dot{background:var(--add)}
.pane-h b{font-weight:600}
.pane-h .hint{color:var(--faint);font-size:11px;margin-left:auto}
.code{margin:0;padding:14px 0;overflow:auto;max-height:620px;
font-family:ui-monospace,Consolas,"SFMono-Regular",monospace;font-size:11.5px;line-height:1.75}
.code .ln{display:flex;white-space:pre;min-height:20px}
.code .ln:hover{background:rgba(57,198,255,.045)}
.code .n{flex:0 0 54px;text-align:right;padding-right:14px;color:var(--faint);
user-select:none;border-right:1px solid rgba(96,178,255,.09)}
.code .t{padding-left:16px;color:#c9dcf0;white-space:pre}
.code .ln.del{background:rgba(255,124,134,.10)} .code .ln.del .t{color:#ffb3b9}
.code .ln.add{background:rgba(94,230,168,.10)} .code .ln.add .t{color:#adf4d1}
.empty{padding:44px 22px;color:var(--muted);font-size:12.5px;line-height:1.9}
.diffbox{margin-top:22px;border:1px solid var(--line);border-radius:16px;overflow:hidden;background:var(--panel)}
.diffbox h3{margin:0;padding:14px 18px;font-size:13px;font-weight:600;border-bottom:1px solid var(--line);background:var(--panel2)}
.diffbox .code{max-height:420px}
.suggest{margin-top:22px;display:grid;gap:12px}
.sg{border:1px solid var(--line);border-left:2px solid var(--brand);border-radius:12px;
padding:15px 18px;background:var(--panel)}
.sg .t{font-size:13px;font-weight:600;margin-bottom:6px}
.sg .d{font-size:12px;color:var(--muted);line-height:1.85}
.sg .row{display:flex;gap:10px;align-items:center;margin-top:10px;flex-wrap:wrap}
.sg .lvl{font-size:11px;color:var(--warn)}
.ipbar{margin-top:28px;display:flex;gap:14px;align-items:center;padding:17px 20px;
border:1px solid var(--line);border-radius:16px;background:linear-gradient(120deg,rgba(57,198,255,.08),transparent)}
.ipbar .txt{flex:1;font-size:12.5px;line-height:1.8;color:var(--muted)}
.ipbar .txt b{color:var(--ink);font-weight:600}
.hint{color:var(--muted);font-size:12px}
@media(max-width:900px){.cols{grid-template-columns:1fr}.wrap{padding:0 16px 70px}}
"""

_JS = r"""
const Q = new URLSearchParams(location.search);
const CASE = Q.get('case') || '', WORK = Q.get('work') || '';
const FINDING = Q.get('finding') || '';
let DATA = null, ACTIVE = 0;

function esc(s){const d=document.createElement('div');d.textContent=s==null?'':String(s);return d.innerHTML}
function linesHtml(rows, cls){
  if(!rows || !rows.length) return '<div class="empty">暂无内容</div>';
  return '<pre class="code">' + rows.map(r=>{
    const c = r.type ? ' ' + r.type : (cls || '');
    return '<div class="ln'+c+'"><span class="n">'+esc(r.n)+'</span><span class="t">'+esc(r.text)+'</span></div>';
  }).join('') + '</pre>';
}
function renderFiles(){
  const el=document.getElementById('files');
  const fs=(DATA.files||[]);
  if(!fs.length){el.innerHTML='<span class="hint">没有可展示的源码范围。</span>';return}
  el.innerHTML=fs.map((f,i)=>'<button class="'+(i===ACTIVE?'active':'')+'" onclick="pick('+i+')">'+esc(f.path||('#'+(i+1)))+'</button>').join('');
}
function pick(i){ACTIVE=i;renderFiles();renderPane();}
function renderPane(){
  const f=(DATA.files||[])[ACTIVE]||{};
  document.getElementById('pane-before').innerHTML=
    '<div class="pane-h"><span class="dot"></span><b>改前源码</b><span class="hint">'+esc(f.path||'')+' · 评审输入范围</span></div>'+
    linesHtml(f.before?f.before.map(x=>({type:'',n:x.n,text:x.text})):[]);
  const after=document.getElementById('pane-after');
  if(DATA.kind==='human-pr' && f.after && f.after.length){
    after.innerHTML='<div class="pane-h"><span class="dot"></span><b>改后源码</b><span class="hint">人工真实改动 · '+f.hunks_applied+' 个 hunk 已应用</span></div>'+
      '<pre class="code">'+f.after.map(x=>'<div class="ln"><span class="n">'+esc(x.n)+'</span><span class="t">'+esc(x.text)+'</span></div>').join('')+'</pre>';
  }else{
    const msgs=(DATA.messages||[]).filter(m=>m.kind==='finding');
    after.innerHTML='<div class="pane-h"><span class="dot"></span><b>改后源码</b><span class="hint">无人工改动基准</span></div>'+
      '<div class="empty">'+esc(DATA.note||'该记录没有可还原的改后源码，系统不会虚构一份「修好的代码」。')+
      '<br><br>下面是 EviVibe 给出的逐条修改建议，可对照左侧真实源码自行改写。'+
      (msgs.length?'<br><br>共 '+msgs.length+' 条建议。':'')+'</div>';
  }
  const d=document.getElementById('diff');
  if(f.rows && f.rows.length){
    d.innerHTML='<h3>逐行改动对照 · '+esc(f.path||'')+' <span class="hint">（红删 / 绿增）</span></h3>'+
      linesHtml(f.rows.map(r=>({type:r.type==='ctx'?'':r.type,n:r.n,text:r.text})));
  }else{
    d.innerHTML='<h3>逐行改动对照</h3><div class="empty">该源码没有人工改动基准，因此没有逐行 diff。左侧为提交的真实源码，右侧为修改建议。</div>';
  }
  const s=document.getElementById('suggest');
  const msgs=(DATA.messages||[]).filter(m=>m.kind==='finding');
  const findings=DATA.findings||[];
  if(DATA.kind==='human-pr' && findings.length){
    s.innerHTML=findings.map((x,i)=>'<div class="sg"><div class="t">'+(i+1)+'. '+esc(x.title||'')+'</div>'+
      '<div class="d">'+esc(x.detail||'')+(x.suggestion?'<br><b>建议：</b>'+esc(x.suggestion):'')+
      (x.evidence_snippet?'<br><span class="hint">证据：'+esc(String(x.evidence_snippet).slice(0,160))+'</span>':'')+'</div>'+
      '<div class="row"><span class="lvl">'+esc(x.severity||'')+' · '+esc(x.category||'')+'</span>'+
      '<a class="btn" href="/?feedback=1&finding='+encodeURIComponent(x.title||'')+'">这条意见有误？</a></div></div>').join('');
  }else if(msgs.length){
    s.innerHTML=msgs.map((m,i)=>'<div class="sg"><div class="t">'+(i+1)+'. '+esc(m.title||'')+'</div>'+
      '<div class="d">'+esc(m.text||'')+(m.action?'<br><b>建议：</b>'+esc(m.action):'')+'</div>'+
      '<div class="row"><span class="lvl">'+esc(m.level||'')+' · '+esc(m.dimension||'')+'</span>'+
      '<a class="btn" href="/?feedback=1&finding='+encodeURIComponent(m.title||'')+'">这条意见有误？</a></div></div>').join('');
  }else{s.innerHTML='<div class="hint">暂无修改建议。</div>'}
}
async function boot(){
  const url='/api/compare?'+(CASE?'case='+encodeURIComponent(CASE):'work='+encodeURIComponent(WORK));
  try{
    DATA=await (await fetch(url)).json();
  }catch(e){document.getElementById('lead-txt').textContent='数据加载失败：'+e;return}
  if(DATA.error){document.getElementById('lead-txt').textContent=DATA.error;return}
  document.getElementById('lead-title').textContent=DATA.title||DATA.work_id||DATA.case_id||'源码对照';
  const sub=DATA.kind==='human-pr'
    ? '左侧是系统实际读到的修改前源码，右侧是人类开发者最终提交的改后代码。两边都不是模型生成的。'
    : '左侧是你提交的真实源码。没有人工改动基准时，右侧不会虚构一份「修好的代码」，只给出逐条修改建议。';
  document.getElementById('lead-txt').textContent=sub;
  const a=DATA.align||{}, sc=DATA.scope||{}, fs=DATA.files||[];
  const nDel=fs.reduce((s,x)=>s+(x.n_del||0),0), nAdd=fs.reduce((s,x)=>s+(x.n_add||0),0);
  let chips=[];
  if(DATA.kind==='human-pr'){
    chips=['<span class="chip">'+esc(DATA.repo)+' <b>#'+esc(DATA.pr)+'</b></span>',
      '<span class="chip">base_sha <b>'+esc(String(DATA.sha||'').slice(0,10))+'</b></span>',
      '<span class="chip '+(a.hit_removed?'ok':'warn')+'">'+(a.hit_removed?'命中人工改动':'未命中人工改动')+'</span>',
      '<span class="chip">评审意见 <b>'+(DATA.findings||[]).length+'</b> 条</span>',
      '<span class="chip">输入范围 <b>'+esc(sc.n_files!=null?sc.n_files:fs.length)+'</b> 文件</span>',
      '<span class="chip">'+nDel+' 行删除 / '+nAdd+' 行新增</span>'];
  }else{
    chips=['<span class="chip">本地作品 <b>'+esc(DATA.work_id||'')+'</b></span>',
      '<span class="chip">已展示 <b>'+fs.length+'</b> 个源码文件</span>',
      '<span class="chip warn">无人工改动基准</span>'];
  }
  document.getElementById('meta').innerHTML=chips.join('');
  renderFiles();renderPane();
  if(FINDING){
    const i=(DATA.findings||[]).findIndex(x=>String(x.line_start||x.line||'')===FINDING);
    if(i>=0) setTimeout(()=>{const el=document.querySelectorAll('.sg')[i];if(el)el.scrollIntoView({behavior:'smooth',block:'center'})},260);
  }
}
boot();
"""


def render_compare_page(case_id: str = "", work_id: str = "",
                        finding_id: str = "", theme: str = "dark") -> str:
    return """<!DOCTYPE html>
<html lang="zh" data-theme="dark">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>EviVibe · 源码对照</title>
<style>%s</style></head>
<body>
<header><div class="hbar">
  <span class="ipface">%s</span>
  <div><div class="htitle">改前 / 改后源码对照</div>
  <div class="hsub">EviVibe · 证据绑定评审 · 源码级复核</div></div>
  <span class="grow"></span>
  <a class="btn" href="/">返回评测台</a>
  <a class="btn" href="/?feedback=1">反馈意见</a>
</div></header>
<div class="wrap">
  <div class="lead">
    <span class="ipface">%s</span>
    <div class="bubble"><h1 id="lead-title">正在载入…</h1>
      <p id="lead-txt">正在读取评测输入范围与人工改动…</p>
      <div class="meta" id="meta"></div></div>
  </div>
  <div class="files" id="files"></div>
  <div class="cols">
    <div class="pane before" id="pane-before"></div>
    <div class="pane after" id="pane-after"></div>
  </div>
  <div class="diffbox" id="diff"></div>
  <div class="suggest" id="suggest"></div>
  <div class="ipbar">
    <span class="ipface">%s</span>
    <div class="txt"><b>看不懂某条意见，或者认为它写错了？</b><br>
    可以把它标记成一条反馈，选择分类并附上反证；反馈会被分诊、复核、沉淀为回归样本，
    但不会悄悄改掉这次的原始评分。</div>
    <a class="btn main" href="/?feedback=1">去反馈入口</a>
  </div>
</div>
<script>%s</script>
</body></html>""" % (_CSS, _IP_FACE, _IP_FACE, _IP_FACE, _JS)
