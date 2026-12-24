from __future__ import annotations
import json

_TPL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"/><title>__TITLE__</title>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<style>
:root{--bg:#0b0d10;--panel:#14181f;--bd:#262d3a;--fg:#e6edf3;--mu:#8b949e;--ac:#2f81f7;--ok:#2ea043;--wn:#d29922;--er:#f85149}
*{box-sizing:border-box}
html,body{margin:0;padding:0;height:100%;background:var(--bg);color:var(--fg);font-family:system-ui,-apple-system,Segoe UI,Arial,sans-serif;overflow:__OVF__}
header.top{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 16px;background:var(--panel);border-bottom:1px solid var(--bd)}
.brand{font-weight:700;font-size:16px;margin-right:6px}
#bar{display:flex;gap:6px;flex-wrap:wrap;flex:1;align-items:center}
.tag{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border:1px solid var(--bd);border-radius:999px;background:#1a2029;color:var(--mu);font-size:12.5px;cursor:pointer;user-select:none}
.tag:hover{border-color:#445065;color:var(--fg)}
.tag.active{background:rgba(47,129,247,.18);color:#79c0ff;border-color:var(--ac)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--ok)}.dot.stale{background:var(--wn)}
.ctrls{display:flex;gap:6px;align-items:center}
.btn,select.btn{cursor:pointer;background:#1f2630;color:var(--fg);border:1px solid var(--bd);border-radius:7px;padding:4px 9px;font-size:12px}
.btn:hover{background:#2b3442}.btn.active{background:var(--ac);border-color:var(--ac);color:#fff}
.btn.danger:hover{background:rgba(248,81,73,.2);border-color:var(--er);color:#ff7b72}
#grid{display:grid;gap:12px;padding:__PAD__;grid-template-columns:__GCOLS__;grid-auto-rows:__GROWS__;height:__GH__}
.tile{background:var(--panel);border:1px solid var(--bd);border-radius:10px;display:flex;flex-direction:column;overflow:hidden;min-height:260px;transition:border-color .12s}
.tile.focused{border-color:var(--ac);box-shadow:0 0 0 1px rgba(47,129,247,.3)}
.tile.single{height:100%;border-radius:0;border:none}
.head{display:flex;align-items:center;gap:6px;padding:7px 10px;background:#11151b;border-bottom:1px solid var(--bd);flex-wrap:wrap}
.title{font-weight:600;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.meta{font-size:11.5px;color:var(--mu);font-family:ui-monospace,Consolas,monospace;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.stage{position:relative;flex:1;background:#050608;overflow:hidden;aspect-ratio:__ASP__;cursor:crosshair;user-select:none;touch-action:none}
canvas.view{width:100%;height:100%;display:block}
.hud{position:absolute;left:8px;bottom:8px;pointer-events:none;background:rgba(11,13,16,.82);border:1px solid rgba(255,255,255,.12);border-radius:6px;padding:3px 8px;font-size:11px;color:#d0d7de;font-family:ui-monospace,Consolas,monospace;display:flex;gap:8px;align-items:center;opacity:0;transition:opacity .12s}
.stage:hover .hud{opacity:1}
.sw{width:11px;height:11px;border-radius:3px;border:1px solid rgba(255,255,255,.4);display:inline-block}
.empty{grid-column:1/-1;text-align:center;padding:60px 20px;color:var(--mu);border:1px dashed var(--bd);border-radius:12px}
</style></head><body>__TOP__<div id="grid"></div>
<script>
const SINGLE=__SINGLE__, INIT=__INIT__, MIMES={1:'image/jpeg',2:'image/webp',3:'image/png'};
const CID=Math.random().toString(36).slice(2,8), BMAP={0:'left',1:'middle',2:'right'};
const grid=document.getElementById('grid'), viewers=new Map();
let streams=[], activeTile=null;
function focusTile(t){if(activeTile===t)return;if(activeTile?.tile)activeTile.tile.classList.remove('focused');activeTile=t;if(t?.tile&&!SINGLE)t.tile.classList.add('focused');}
const wsUrl=(p)=>(location.protocol==='https:'?'wss://':'ws://')+location.host+p;
function syncUrl(){
  if(SINGLE)return;
  const u=new URL(location.href), n=Array.from(viewers.keys()).join(',');
  n?u.searchParams.set('names',n):u.searchParams.delete('names');
  history.replaceState(null,'',u.toString());
}
class Tile{
  constructor(name){
    this.name=name;this.closed=false;this.paused=false;this.busy=false;this.buf=null;this.bmp=null;
    this.w=0;this.h=0;this.sc=1;this.px=0;this.py=0;this.drag=false;this.dx=0;this.dy=0;this.tm=null;
    this.panMode=false;this.downX=0;this.downY=0;this.lastMv=0;this.lastMouse=null;this.ptsBuf=[];
    this.pc=document.createElement('canvas');this.pc.width=this.pc.height=1;
    this.pctx=this.pc.getContext('2d',{willReadFrequently:true});
    this._dom();this.connect();
  }
  _dom(){
    const el=(t,c,tx)=>{const e=document.createElement(t);if(c)e.className=c;if(tx)e.textContent=tx;return e;};
    const tile=el('div',SINGLE?'tile single':'tile'), head=el('div','head');
    const title=el('span','title',this.name), meta=el('span','meta','Connecting…');
    head.append(title,meta);
    const btn=(l,tip,c,fn)=>{const b=el('button','btn'+(c?' '+c:''),l);b.title=tip;b.onclick=fn;head.appendChild(b);return b;};
    const bPan=btn('Lock','Toggle Lock vs Pan/Zoom','',()=>{this.panMode=!this.panMode;bPan.classList.toggle('active',this.panMode);bPan.textContent=this.panMode?'Pan':'Lock';});
    const bP=btn('Pause','Pause/Resume','',()=>{this.paused=!this.paused;bP.classList.toggle('active',this.paused);bP.textContent=this.paused?'Resume':'Pause';});
    btn('1:1','Reset Zoom/Pan','',()=>this.reset());
    btn('PNG','Save PNG Screenshot','',()=>this.shot());
    btn('⛶','Fullscreen','',()=>{const el=SINGLE?document.documentElement:this.tile;document.fullscreenElement?document.exitFullscreen():el.requestFullscreen?.();});
    if(!SINGLE){
      btn('Open','Open full tab','',()=>window.open('/viewer?name='+encodeURIComponent(this.name),'_blank'));
      btn('Hide','Hide tile','',()=>stop(this.name));
      btn('×','Remove channel','danger',async()=>{await fetch('/api/streams/'+encodeURIComponent(this.name),{method:'DELETE'}).catch(()=>{});stop(this.name);});
    }
    const st=el('div','stage'), cv=el('canvas','view'), hud=el('div','hud'), sw=el('span','sw'), ht=el('span','','Wheel: Zoom | Drag: Pan | DblClick: Reset');
    hud.append(sw,ht);st.append(cv,hud);tile.append(head,st);grid.appendChild(tile);
    this.tile=tile;this.meta=meta;this.st=st;this.cv=cv;this.ctx=cv.getContext('2d',{alpha:false});this.sw=sw;this.ht=ht;
    if(!activeTile)focusTile(this);
    this.ro=new ResizeObserver(()=>this.draw());this.ro.observe(st);
    st.addEventListener('contextmenu',(e)=>e.preventDefault());
    st.addEventListener('mouseenter',()=>focusTile(this));
    st.addEventListener('wheel',(e)=>{
      focusTile(this);if(!this.w)return;
      const r=st.getBoundingClientRect(), mx=e.clientX-r.left, my=e.clientY-r.top;
      if(this.panMode||e.ctrlKey){
        e.preventDefault();
        const nx=Math.min(64,Math.max(0.1,this.sc*(e.deltaY<0?1.22:1/1.22))), f=this._fit(r.width,r.height);
        this.px=mx-f.ox-((mx-f.ox-this.px)/this.sc)*nx;this.py=my-f.oy-((my-f.oy-this.py)/this.sc)*nx;this.sc=nx;this.draw();
      }
      this._emit('wheel',this._minfo(e,r,e.deltaY),null);
    },{passive:false});
    st.addEventListener('pointerdown',(e)=>{
      e.preventDefault();focusTile(this);this.downX=e.clientX;this.downY=e.clientY;this.ptsBuf=[];
      try{st.setPointerCapture(e.pointerId);}catch(_){}
      if((e.button===0&&this.panMode)||e.button===1){this.drag=true;this.dx=e.clientX-this.px;this.dy=e.clientY-this.py;}
      this._emit('mousedown',this._minfo(e,st.getBoundingClientRect(),0,true),null);
    });
    const endPtr=(e,isUp)=>{
      const was=this.drag;this.drag=false;
      try{if(st.hasPointerCapture(e.pointerId))st.releasePointerCapture(e.pointerId);}catch(_){}
      if(isUp&&(e.target===cv||st.contains(e.target)||was||this.ptsBuf.length)){
        const r=st.getBoundingClientRect(), mi=this._minfo(e,r,0,true);
        if(mi&&this.ptsBuf.length){this.ptsBuf.push([mi.x,mi.y]);mi.points=this.ptsBuf.splice(0);}
        this._emit('mouseup',mi,null);
        if(Math.hypot(e.clientX-this.downX,e.clientY-this.downY)<=4&&mi)this._emit('click',mi,null);
      }
      this.ptsBuf=[];
    };
    st.addEventListener('pointerup',(e)=>endPtr(e,true));
    st.addEventListener('pointercancel',(e)=>endPtr(e,false));
    st.addEventListener('pointermove',(e)=>{
      if(this.drag){this.px=e.clientX-this.dx;this.py=e.clientY-this.dy;this.draw();}
      const r=st.getBoundingClientRect(), pressed=(e.buttons||0)!==0, now=performance.now();
      if(pressed&&this.w&&this.h&&!this.drag){
        const evs=e.getCoalescedEvents?e.getCoalescedEvents():null, list=(evs&&evs.length)?evs:[e];
        for(const ce of list){
          const p=this._proj(ce.clientX,ce.clientY,r), prev=this.ptsBuf[this.ptsBuf.length-1];
          if(!prev||prev[0]!==p.ix||prev[1]!==p.iy)this.ptsBuf.push([p.ix,p.iy]);
        }
        const mi=this._minfo(e,r,0,false);
        if(mi&&now-this.lastMv>=8){
          this.lastMv=now;
          if(this.ptsBuf.length)mi.points=this.ptsBuf.splice(0);
          this._emit('mousemove',mi,null);
        }
      }else{
        const mi=this._minfo(e,r,0,true);
        if(mi&&now-this.lastMv>=35){this.lastMv=now;this._emit('mousemove',mi,null);}
      }
    });
    st.addEventListener('dblclick',(e)=>{if(this.panMode)this.reset();this._emit('dblclick',this._minfo(e,st.getBoundingClientRect(),0),null);});
  }
  reset(){this.sc=1;this.px=0;this.py=0;this.draw();}
  _fit(cw,ch){
    if(!this.w||!this.h)return{ox:0,oy:0,b:1};
    const b=Math.min(cw/this.w,ch/this.h);return{ox:(cw-this.w*b)*.5,oy:(ch-this.h*b)*.5,b};
  }
  _proj(cx,cy,r){
    const mx=cx-r.left, my=cy-r.top, f=this._fit(r.width,r.height), ef=f.b*this.sc;
    const rx=Math.floor((mx-f.ox-this.px)/ef), ry=Math.floor((my-f.oy-this.py)/ef);
    return{ix:Math.max(0,Math.min(this.w-1,rx)),iy:Math.max(0,Math.min(this.h-1,ry)),inside:(rx>=0&&ry>=0&&rx<this.w&&ry<this.h)};
  }
  _minfo(e,r,delta,readRgb=true){
    if(!this.w||!this.h)return null;
    const {ix,iy,inside}=this._proj(e.clientX,e.clientY,r);
    let rgb=null;
    if(this.bmp&&inside&&readRgb){
      this.pctx.drawImage(this.bmp,ix,iy,1,1,0,0,1,1);
      const d=this.pctx.getImageData(0,0,1,1).data;
      rgb=[d[0],d[1],d[2]];this.sw.style.background=`rgb(${d[0]},${d[1]},${d[2]})`;
      this.ht.textContent=`(${ix}, ${iy}) R:${d[0]} G:${d[1]} B:${d[2]} [${this.sc.toFixed(1)}x]`;
    }else if(inside){this.ht.textContent=`(${ix}, ${iy}) [${this.sc.toFixed(1)}x]`;}
    else{this.ht.textContent=`Zoom ${this.sc.toFixed(2)}x`;}
    return (this.lastMouse={x:ix,y:iy,norm:[+(ix/Math.max(1,this.w)).toFixed(5),+(iy/Math.max(1,this.h)).toFixed(5)],rgb,button:BMAP[e.button]||'none',buttons:e.buttons||0,delta:delta||0,inside,ctrl:e.ctrlKey,shift:e.shiftKey,alt:e.altKey});
  }
  _emit(type,mouse,key){if(this.ws?.readyState===1){try{this.ws.send(JSON.stringify({type,name:this.name,client:{id:CID},mouse,key}));}catch(_){}}}
  connect(){
    if(this.closed)return;clearTimeout(this.tm);
    const ws=new WebSocket(wsUrl('/ws/view/'+encodeURIComponent(this.name)));
    ws.binaryType='arraybuffer';this.ws=ws;
    ws.onmessage=(e)=>{if(!this.paused&&e.data instanceof ArrayBuffer){this.buf=e.data;if(!this.busy)this._pump();}};
    ws.onclose=()=>{if(!this.closed){this.meta.textContent=(this.w?`${this.w}×${this.h} • `:'')+'Reconnecting…';this.tm=setTimeout(()=>this.connect(),800);}};
    ws.onerror=()=>{try{ws.close();}catch(_){}};
  }
  async _pump(){
    this.busy=true;
    while(this.buf&&!this.closed&&!this.paused){
      const b=this.buf;this.buf=null;if(b.byteLength<=24)continue;
      const dv=new DataView(b,0,24);if(dv.getUint8(0)!==0x46||dv.getUint8(1)!==0x50)continue;
      const w=dv.getUint16(8,true),h=dv.getUint16(10,true),fps=dv.getUint16(12,true)/10,m=MIMES[dv.getUint8(14)]||'image/jpeg';
      const pay=new Uint8Array(b,24);
      try{
        const bmp=await createImageBitmap(new Blob([pay],{type:m}));
        if(this.bmp)this.bmp.close();
        this.bmp=bmp;this.w=w||bmp.width;this.h=h||bmp.height;
        this.meta.textContent=`${this.w}×${this.h} • ${fps.toFixed(1)} FPS • ${Math.round(pay.byteLength/1024)} KB`;
        this.draw();
      }catch(_){}
    }
    this.busy=false;
  }
  draw(){
    const r=this.st.getBoundingClientRect(), dpr=window.devicePixelRatio||1;
    const cw=Math.max(1,Math.round(r.width*dpr)), ch=Math.max(1,Math.round(r.height*dpr));
    if(this.cv.width!==cw||this.cv.height!==ch){this.cv.width=cw;this.cv.height=ch;}
    const c=this.ctx;c.setTransform(1,0,0,1,0,0);c.fillStyle='#050608';c.fillRect(0,0,cw,ch);
    if(!this.bmp)return;
    const f=this._fit(r.width,r.height), ef=f.b*this.sc;
    c.imageSmoothingEnabled=(ef<3.0);
    c.setTransform(ef*dpr,0,0,ef*dpr,(f.ox+this.px)*dpr,(f.oy+this.py)*dpr);
    c.drawImage(this.bmp,0,0);
  }
  shot(){
    if(!this.bmp)return;
    const c=document.createElement('canvas');c.width=this.w;c.height=this.h;c.getContext('2d').drawImage(this.bmp,0,0);
    const a=document.createElement('a');a.download=`${this.name}-${new Date().toISOString().replace(/[:.]/g,'-')}.png`;
    a.href=c.toDataURL('image/png');a.click();
  }
  destroy(){
    this.closed=true;clearTimeout(this.tm);try{this.ro.disconnect();}catch(_){}
    if(this.ws){try{this.ws.close();}catch(_){}}if(this.bmp){try{this.bmp.close();}catch(_){}}this.tile.remove();
    if(activeTile===this)focusTile(viewers.values().next().value||null);
  }
}
function start(n){if(!n||viewers.has(n))return;const e=grid.querySelector('.empty');if(e)e.remove();viewers.set(n,new Tile(n));syncTags();syncUrl();}
function stop(n){const v=viewers.get(n);if(v){v.destroy();viewers.delete(n);}syncTags();syncUrl();emptyHint();}
function emptyHint(){
  if(SINGLE||viewers.size>0||grid.querySelector('.empty'))return;
  const d=document.createElement('div');d.className='empty';
  d.textContent=streams.length?'Click any channel badge above to view stream.':'Waiting for streams… Call pub.show("name", frame) in Python.';
  grid.appendChild(d);
}
function syncTags(){
  const bar=document.getElementById('bar');if(!bar)return;bar.innerHTML='';
  streams.forEach((it)=>{
    const n=typeof it==='string'?it:it.name, t=document.createElement('span');
    t.className='tag'+(viewers.has(n)?' active':'');
    const dot=document.createElement('span');dot.className='dot'+((typeof it==='object'&&it.age>5)?' stale':'');
    const tx=document.createElement('span');tx.textContent=(typeof it==='object'&&it.w)?`${n} (${it.w}×${it.h})`:n;
    t.append(dot,tx);t.onclick=()=>viewers.has(n)?stop(n):start(n);bar.appendChild(t);
  });
  emptyHint();
}
['keydown','keyup'].forEach((evT)=>window.addEventListener(evT,(e)=>{const tg=e.target?.tagName;if(tg==='INPUT'||tg==='TEXTAREA'||tg==='SELECT')return;const t=activeTile||viewers.values().next().value;if(t)t._emit(evT,t.lastMouse,{name:e.key,code:e.code,repeat:!!e.repeat,ctrl:e.ctrlKey,shift:e.shiftKey,alt:e.altKey});}));
if(SINGLE){if(INIT[0])start(INIT[0]);}else{
  let auto=INIT.length>0;INIT.forEach(start);emptyHint();
  const applyCol=(v)=>{grid.style.gridTemplateColumns=(v==='fit')?'repeat(auto-fit,minmax(460px,1fr))':`repeat(auto-fill,minmax(${v},1fr))`;};
  applyCol(document.getElementById('colSize').value);
  document.getElementById('colSize').onchange=(e)=>applyCol(e.target.value);
  document.getElementById('btnAll').onclick=()=>streams.forEach((s)=>start(typeof s==='string'?s:s.name));
  document.getElementById('btnClr').onclick=()=>fetch('/api/streams?stale=10',{method:'DELETE'}).catch(()=>{});
  const es=new EventSource('/api/sockets/names');
  es.addEventListener('streams',(ev)=>{
    streams=JSON.parse(ev.data);
    if(!auto&&viewers.size===0&&streams.length>0){auto=true;streams.forEach((s)=>start(typeof s==='string'?s:s.name));}
    syncTags();
  });
}
</script></body></html>
"""

_TOP = """<header class="top"><span class="brand">FramePublisher</span><div id="bar"></div><div class="ctrls">
<select id="colSize" class="btn" title="Tile Layout"><option value="fit" selected>Auto Fit</option><option value="320px">Small</option><option value="460px">Medium</option><option value="680px">Large</option><option value="100%">Full Width</option></select>
<button id="btnAll" class="btn">Show All</button>
<button id="btnClr" class="btn danger" title="Remove idle channels (>10s)">Clear Stale</button>
</div></header>"""


def render_index_html(initial_names: list[str] | None = None) -> str:
    names = [n for n in (initial_names or []) if n]
    return (
        _TPL.replace("__TITLE__", "FramePublisher").replace("__OVF__", "auto")
        .replace("__PAD__", "14px").replace("__GH__", "auto").replace("__ASP__", "16 / 9")
        .replace("__GCOLS__", "repeat(auto-fit,minmax(460px,1fr))").replace("__GROWS__", "auto")
        .replace("__TOP__", _TOP).replace("__SINGLE__", "false")
        .replace("__INIT__", json.dumps(names, ensure_ascii=False))
    )


def render_viewer_html(name: str) -> str:
    safe = f"Viewer — {name}".replace("<", "").replace(">", "")
    return (
        _TPL.replace("__TITLE__", safe).replace("__OVF__", "hidden")
        .replace("__PAD__", "0").replace("__GH__", "100vh").replace("__ASP__", "auto")
        .replace("__GCOLS__", "1fr").replace("__GROWS__", "1fr")
        .replace("__TOP__", "").replace("__SINGLE__", "true")
        .replace("__INIT__", json.dumps([name], ensure_ascii=False))
    )
