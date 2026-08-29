"""Build the brain's connection graph — no LLM required.

The embeddings ARE the connections: for every note, we ask the Moss index
"what else is most similar to this?" and the nearest neighbors become edges.
Each lookup is a local ~2ms query, so a 1,000-note brain connects in seconds
and costs nothing.

Outputs:
  graph.json — nodes (notes) + weighted edges (similarity links)
  graph.html — self-contained interactive visualization (open in a browser)
"""

import json
import re
from collections import defaultdict
from pathlib import Path

from moss import QueryOptions

_SOURCE_RE = re.compile(r"^\[([^\]—]+?)(?:\s+—.*)?\]")


def _source_of(doc) -> str:
    m = _SOURCE_RE.match(doc.text)
    return m.group(1).strip() if m else "unknown"


async def build_graph(session, neighbors: int = 6, min_weight: float = 0.35):
    """Query each note against the index; similar notes become edges."""
    docs = await session.get_docs()
    by_source: dict[str, list] = defaultdict(list)
    for d in docs:
        by_source[_source_of(d)].append(d)

    edges: dict[tuple[str, str], float] = defaultdict(float)
    sources = sorted(by_source)
    for src in sources:
        # representative text: first chunk (usually title + intro)
        probe = by_source[src][0].text[:1500]
        results = await session.query(probe, QueryOptions(top_k=neighbors + 4))
        for hit in results.docs:
            other = _source_of(hit)
            if other == src or other == "unknown":
                continue
            a, b = sorted((src, other))
            key: tuple[str, str] = (a, b)
            edges[key] = max(edges[key], float(hit.score))

    edge_list = [
        {"a": a, "b": b, "w": round(w, 3)}
        for (a, b), w in edges.items()
        if w >= min_weight
    ]
    degree: dict[str, int] = defaultdict(int)
    for e in edge_list:
        degree[e["a"]] += 1
        degree[e["b"]] += 1
    nodes = [
        {"id": s, "chunks": len(by_source[s]), "degree": degree.get(s, 0)}
        for s in sources
    ]
    return {"nodes": nodes, "edges": edge_list}


_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>brain graph</title>
<style>html,body{margin:0;height:100%;background:#0a0718;overflow:hidden;font-family:system-ui}
canvas{position:absolute;inset:0}#tip{position:absolute;pointer-events:none;background:rgba(20,15,45,.95);
color:#d9ceff;padding:6px 10px;border-radius:8px;font-size:12px;display:none;border:1px solid rgba(150,110,255,.3)}
#hud{position:absolute;top:12px;left:14px;color:#8b7fc0;font-size:12px}</style></head><body>
<canvas id="c"></canvas><div id="tip"></div><div id="hud"></div>
<script>
const DATA = __DATA__;
const cv=document.getElementById('c'),ctx=cv.getContext('2d'),tip=document.getElementById('tip');
let W,H;function rs(){W=cv.width=innerWidth*devicePixelRatio;H=cv.height=innerHeight*devicePixelRatio;
cv.style.width=innerWidth+'px';cv.style.height=innerHeight+'px';}addEventListener('resize',rs);rs();
document.getElementById('hud').textContent=DATA.nodes.length+' notes · '+DATA.edges.length+' connections';
const N=DATA.nodes.map(n=>({...n,x:(Math.random()-.5)*W*.6+W/2,y:(Math.random()-.5)*H*.6+H/2,vx:0,vy:0}));
const idx=Object.fromEntries(N.map((n,i)=>[n.id,i]));
const E=DATA.edges.map(e=>({a:idx[e.a],b:idx[e.b],w:e.w})).filter(e=>e.a!==undefined&&e.b!==undefined);
let zoom=1,panX=0,panY=0,drag=null,hover=null;
function step(){
  for(const e of E){const a=N[e.a],b=N[e.b];let dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1;
    const f=Math.max(-4,Math.min(4,(d-190*devicePixelRatio)*.003*e.w));
    dx/=d;dy/=d;
    a.vx+=dx*f;a.vy+=dy*f;b.vx-=dx*f;b.vy-=dy*f;}
  for(let i=0;i<N.length;i++)for(let j=i+1;j<N.length;j++){
    const a=N[i],b=N[j];let dx=b.x-a.x,dy=b.y-a.y,d2=dx*dx+dy*dy;
    if(d2<1&&(d2=1))dx=1;
    if(d2<9e4*devicePixelRatio*devicePixelRatio){
      const d=Math.sqrt(d2),f=Math.min(3,2400*devicePixelRatio/d2);
      dx/=d;dy/=d;a.vx-=dx*f;a.vy-=dy*f;b.vx+=dx*f;b.vy+=dy*f;}}
  for(const n of N){n.vx+=(W/2-n.x)*.0006;n.vy+=(H/2-n.y)*.0006;
    n.vx=Math.max(-30,Math.min(30,n.vx*.85));n.vy=Math.max(-30,Math.min(30,n.vy*.85));
    if(n!==drag){n.x+=n.vx;n.y+=n.vy;}}
}
function draw(){
  ctx.clearRect(0,0,W,H);ctx.save();ctx.translate(panX,panY);ctx.scale(zoom,zoom);
  for(const e of E){const a=N[e.a],b=N[e.b];
    const hl=hover!==null&&(e.a===hover||e.b===hover);
    ctx.strokeStyle=hl?'rgba(255,140,220,.75)':`rgba(140,100,255,${.08+e.w*.25})`;
    ctx.lineWidth=(hl?1.6:e.w)*devicePixelRatio*.9;
    ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();}
  N.forEach((n,i)=>{const r=(1.6+Math.min(n.degree,12)*.35)*devicePixelRatio;
    const hl=hover===i;
    const g=ctx.createRadialGradient(n.x,n.y,0,n.x,n.y,r*2.4);
    g.addColorStop(0,hl?'rgba(255,160,230,.7)':'rgba(160,110,255,.5)');
    g.addColorStop(1,'rgba(120,80,255,0)');
    ctx.fillStyle=g;ctx.beginPath();ctx.arc(n.x,n.y,r*2.4,0,7);ctx.fill();
    ctx.fillStyle=hl?'#ffd9f4':'#cbb8ff';ctx.beginPath();ctx.arc(n.x,n.y,r,0,7);ctx.fill();});
  ctx.restore();step();
  frame++;if(!userMoved)fit();           // auto-frame until the user pans/zooms
  requestAnimationFrame(draw);
}
let frame=0,userMoved=false;
function fit(){
  let x0=1e9,x1=-1e9,y0=1e9,y1=-1e9;
  for(const n of N){x0=Math.min(x0,n.x);x1=Math.max(x1,n.x);y0=Math.min(y0,n.y);y1=Math.max(y1,n.y);}
  const bw=x1-x0||1,bh=y1-y0||1;
  zoom=Math.min(W/bw,H/bh)*.88;
  panX=W/2-(x0+bw/2)*zoom;panY=H/2-(y0+bh/2)*zoom;
}
function pick(mx,my){const x=(mx*devicePixelRatio-panX)/zoom,y=(my*devicePixelRatio-panY)/zoom;
  let best=null,bd=1e9;N.forEach((n,i)=>{const d=Math.hypot(n.x-x,n.y-y);
    if(d<28*devicePixelRatio&&d<bd){bd=d;best=i;}});return best;}
cv.onmousemove=e=>{if(drag){drag.x=(e.clientX*devicePixelRatio-panX)/zoom;drag.y=(e.clientY*devicePixelRatio-panY)/zoom;return;}
  hover=pick(e.clientX,e.clientY);
  if(hover!==null){const n=N[hover];tip.style.display='block';tip.style.left=e.clientX+14+'px';
    tip.style.top=e.clientY+10+'px';tip.textContent=n.id+' · '+n.degree+' links';}
  else tip.style.display='none';};
cv.onmousedown=e=>{const i=pick(e.clientX,e.clientY);if(i!==null)drag=N[i];};
cv.onmouseup=()=>drag=null;
cv.onwheel=e=>{e.preventDefault();userMoved=true;const f=e.deltaY<0?1.1:.9;
  panX=e.clientX*devicePixelRatio-(e.clientX*devicePixelRatio-panX)*f;
  panY=e.clientY*devicePixelRatio-(e.clientY*devicePixelRatio-panY)*f;zoom*=f;};
draw();
</script></body></html>"""


_LINKS_HEADER = "## Related (moss-brain)"


def write_links(graph: dict, vault: Path, max_links: int = 6) -> int:
    """Write discovered connections into vault notes as [[wikilinks]] so
    Obsidian's graph view shows the Moss-built brain. Idempotent: replaces
    any previous moss-brain block. Returns number of files updated."""
    per_note: dict[str, list[tuple[float, str]]] = {}
    for e in graph["edges"]:
        per_note.setdefault(e["a"], []).append((e["w"], e["b"]))
        per_note.setdefault(e["b"], []).append((e["w"], e["a"]))

    updated = 0
    for source, links in per_note.items():
        fp = vault / source
        if fp.suffix != ".md":
            fp = fp.with_suffix(".md")
        if not fp.exists():
            continue
        links.sort(reverse=True)
        names = []
        for _, other in links[:max_links]:
            stem = Path(other).stem
            if stem not in names:
                names.append(stem)
        text = fp.read_text(encoding="utf-8", errors="ignore")
        # drop any previous moss-brain block (idempotent re-runs)
        if _LINKS_HEADER in text:
            text = re.split(re.escape(_LINKS_HEADER), text)[0].rstrip()
        block = "\n\n" + _LINKS_HEADER + "\n" + "\n".join(f"- [[{n}]]" for n in names) + "\n"
        fp.write_text(text + block, encoding="utf-8")
        updated += 1
    return updated


def write_outputs(graph: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    gj = out_dir / "graph.json"
    gh = out_dir / "graph.html"
    gj.write_text(json.dumps(graph, indent=1), encoding="utf-8")
    gh.write_text(_HTML.replace("__DATA__", json.dumps(graph)), encoding="utf-8")
    return gj, gh
