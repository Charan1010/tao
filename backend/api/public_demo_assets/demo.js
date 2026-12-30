"use strict";

const $ = (id) => document.getElementById(id);
const stages = [
  ["Seed", "Give a philosophical idea its first form as a reel.", "✳︎"],
  ["Planner", "Break the seed into a focused sequence of research objectives.", "◈"],
  ["Researcher", "Follow the recorded knowledge graph and cited sources.", "◎"],
  ["Scriptwriter", "Build a grounded narrative from the recorded evidence.", "▤"],
  ["Storyboard", "Translate the approved script into planned visual shots.", "▧"],
  ["Audio", "Hear the original narration and measured waveform.", "∿"],
  ["Image generation", "See selected imagery and typeset verse cards.", "◇"],
  ["Final reel", "Watch the previously rendered result.", "▷"],
];
const services = ["GPT", "Viśvarūpa MCP", "Azure Speech", "FLUX", "Remotion"];
function recordedService() {
  if (!record) return null;
  if (current === 1) return step < record.objectives.length ? 0 : null;
  if (current === 2) {
    const frame=researchFrames()[step];
    return frame?.events.length ? 1 : 0;
  }
  if (current === 3) return step < record.scenes.length ? 0 : null;
  if (current === 4) return 0;
  if (current === 5) return 2;
  if (current === 6) return step < record.images.length ? 3 : null;
  if (current === 7) return 4;
  return null;
}
let selected = "", record = null, current = 0, step = 0, paused = false, timer = null;
let done = new Set();
const element = (tag, text = "", cls = "") => {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const svg = (tag, attrs) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
};
const media = (role) => "/public-demo/media?" + new URLSearchParams({sample: selected, role});
function heading(parent, text, cls = "eyebrow") { parent.append(element("div", text, cls)); }
function card(title, body, cls = "read-card") {
  const node = element("article", "", cls);
  node.append(element("h3", title));
  if (body) node.append(element("p", body));
  return node;
}
function activity(container, title, label = "RECORDED STAGE") {
  const node = element("div", "", "activity-scene");
  node.append(element("span", "◈", "agent-orb"));
  const copy = element("div");
  heading(copy, label); copy.append(element("strong", title)); node.append(copy); container.append(node);
}
function controls() {
  $("pause").disabled = !record || current === 7;
  $("restart").disabled = !record;
  $("pause").textContent = paused ? "▶ Resume" : "Ⅱ Pause";
  $("pause").setAttribute("aria-label", paused ? "Resume walkthrough" : "Pause walkthrough");
  $("completion").textContent = done.size + "/8";
  $("stages").replaceChildren(...stages.flatMap(([name, , glyph], i) => {
    const button = element("button", "", "rail-item" + (current === i && record ? " current" : "") + (done.has(i) ? " done" : ""));
    button.type = "button"; button.disabled = !record;
    button.setAttribute("aria-current", current === i && record ? "step" : "false");
    const body = element("span");
    body.append(element("small", "M" + i), element("strong", name));
    button.append(element("span", glyph, "rail-glyph"), body, element("i"));
    button.addEventListener("click", () => {
      paused = true; show(i, true);
    });
    return i === 3 ? [button, element("div", "Human approval · recorded", "rail-approval")] : [button];
  }));
  const service=recordedService();
  $("services").replaceChildren(...services.map((name, i) => {
    const selected=service===i;
    const chip=element("span",name,"service-chip"+(selected?" recorded":"")+(selected&&!paused&&current!==7?" illuminated":""));
    chip.dataset.service=name;
    chip.title=name+(selected?" · Recorded stage activity; no new invocation":" · Not the current recorded activity");
    chip.setAttribute("aria-label",chip.title); chip.prepend(element("i"));
    return chip;
  }));
}
function stop() { clearTimeout(timer); timer = null; }
function schedule() {
  stop(); if (!record || paused || current === 7) return;
  let delay = [2100, 3000, 850, 4200, 4500, 6000, 2500][current];
  // Keep recorded results on screen long enough to understand them; this is
  // presentation timing only, independent of the original provider latency.
  if (current === 2) {
    const frames = researchFrames();
    if (!frames[step]?.events.length || frames[step + 1]?.objective !== frames[step]?.objective) delay = 1800;
  }
  if (step + 1 >= stepsFor(current)) delay += [0,2500,3200,2000,1500,0,3500][current];
  // Deliberately paced presentation, not inferred model execution time.
  timer = setTimeout(() => {
    if (step + 1 < stepsFor(current)) { step += 1; render(); schedule(); }
    else { done.add(current); show(current + 1); }
  }, delay);
}
function stepsFor(number) {
  if (!record) return 1;
  if (number === 0) return 4;
  if (number === 1) return Math.max(1, record.objectives.length) + 1;
  if (number === 2) return Math.max(1, researchFrames().length);
  if (number === 3) return Math.max(1, record.scenes.length) + 1;
  if (number === 4) return Math.max(1, (record.shots || []).length);
  if (number === 6) return Math.max(1, record.images.length) + 1;
  return 1;
}
function show(number, inspect = false) {
  stop(); current = number; step = inspect && number !== 4 ? stepsFor(number) - 1 : 0;
  if (number === 7) done.add(7);
  render(); schedule();
}
function seedScene(container) {
  const scene = element("div", "", "seed-scene");
  const symbol = svg("svg", {viewBox:"0 0 220 180", role:"img", "aria-label":"Creative seed"});
  symbol.append(svg("ellipse",{cx:110,cy:135,rx:85,ry:21,fill:"currentColor",opacity:".09"}));
  symbol.append(svg("ellipse",{cx:110,cy:122,rx:12,ry:19,transform:"rotate(24 110 122)",fill:"currentColor"}));
  symbol.append(svg("path",{d:"M110 140Q90 153 82 160M110 140Q130 152 142 159M110 124Q96 85 115 47Q120 30 129 18",stroke:"currentColor","stroke-width":5,fill:"none","stroke-linecap":"round",class:step===0?"seed-growing-stem":""}));
  symbol.append(svg("path",{d:"M114 63Q72 63 66 29Q97 23 114 63M118 47Q152 47 163 13Q127 20 118 47",fill:"currentColor",class:step===0?"seed-growing-leaf":""}));
  const copy = element("div","", "seed-copy");
  heading(copy,"YOUR CREATIVE SEED"); copy.append(element("h3",record.question));
  const messages = [
    "Planting the creative seed",
    "Recorded question captured",
    record.objectives.length + " recorded research objectives ahead",
    "Recorded creative brief ready for Planner",
  ];
  const reveal = element("div","","seed-reveal");
  heading(reveal,"RECORDED CREATIVE BRIEF");
  reveal.append(element("p",messages[Math.min(step,3)],"cinema-credit"));
  copy.append(reveal);
  const progress=element("div","","seed-progress");
  messages.forEach((_,i)=>progress.append(element("i","",i<=step?"grown":"")));
  copy.append(progress);
  scene.append(symbol,copy); container.append(scene);
}
function planner(container) {
  activity(container, step >= record.objectives.length ? "Handing recorded objectives to the Researcher" : "Research objective " + (step + 1) + " recorded");
  const grid = element("div", "", "objective-grid");
  record.objectives.forEach((q,i) => grid.append(card("Research Objective " + (i + 1), i <= step ? q : "Next recorded objective", "question-card" + (i <= step ? (i===step?" output-enter":"") : " waiting"))));
  container.append(grid);
}
function researchFrames() {
  const frames = [];
  for (let i=0;i<record.objectives.length;i++) {
    const events = record.research?.[i]?.events || [];
    frames.push({objective:i, events:[]});
    events.forEach((_,n) => frames.push({objective:i,events:events.slice(0,n+1)}));
  }
  return frames;
}
function graph(events) {
  const nodeMap = new Map(), edgeMap = new Map();
  const previousNodes = new Set(), previousEdges = new Set();
  for (const event of events.slice(0,-1)) {
    for (const node of event.nodes) previousNodes.add(node.id);
    for (const edge of event.edges) previousEdges.add(JSON.stringify(edge));
  }
  for (const event of events) {
    for (const node of event.nodes) nodeMap.set(node.id,node);
    for (const edge of event.edges) edgeMap.set(JSON.stringify(edge),edge);
  }
  const nodes = [...nodeMap.values()].slice(-15);
  const root = element("div", "", "graph-box");
  heading(root,"VIŚVARŪPA · RECORDED GRAPH");
  if (!nodes.length) { root.append(element("p","Recorded graph relationships appear as the retrieved evidence is replayed.","muted")); return root; }
  const graphic=svg("svg",{viewBox:"0 0 520 340",role:"img","aria-label":"Actual returned nodes and links from the recorded research"});
  const positions=new Map();
  nodes.forEach((n,i)=>{
    const angle=(i-1)*2*Math.PI/Math.max(1,nodes.length-1)-Math.PI/2;
    positions.set(n.id,i===0?[260,170]:[260+171*Math.cos(angle),170+122*Math.sin(angle)]);
  });
  for (const edge of edgeMap.values()){
    const a=positions.get(edge.source), b=positions.get(edge.target); if (!a||!b)continue;
    graphic.append(svg("line",{x1:a[0],y1:a[1],x2:b[0],y2:b[1],class:"graph-edge"+(previousEdges.has(JSON.stringify(edge))?"":" graph-enter")}));
  }
  for (const node of nodes){
    const p=positions.get(node.id); graphic.append(svg("circle",{cx:p[0],cy:p[1],r:node.kind==="verse"?8:10,class:(node.kind==="verse"?"verse-node":"graph-node")+(previousNodes.has(node.id)?"":" graph-enter")}));
    const label=svg("text",{x:p[0],y:p[1]+23,"text-anchor":"middle",class:previousNodes.has(node.id)?"":" graph-enter"});label.textContent=node.label.slice(0,22);graphic.append(label);
  }
  root.append(graphic,element("p",nodeMap.size+" returned nodes · "+edgeMap.size+" returned links","muted"));return root;
}
function researcher(container) {
  const frames=researchFrames(), frame=frames[Math.min(step,Math.max(0,frames.length-1))] || {objective:0,events:[]};
  const track=element("div","","research-track");
  record.objectives.forEach((_,i)=>{
    const button=element("button","Research Objective "+(i+1),"research-tab"+(i===frame.objective?" selected":""));
    button.type="button";button.setAttribute("aria-pressed",String(i===frame.objective));
    button.addEventListener("click",()=>{
      paused=true;stop();
      const index=frames.findLastIndex(item=>item.objective===i);
      if(index>=0)step=index;
      render();
    });
    track.append(button);
  });
  container.append(track);
  const active=card("Research Objective "+(frame.objective+1),record.objectives[frame.objective]||"Recorded research","active-question");
  container.append(active);
  const last=frame.events.at(-1);
  activity(container,last?.tool==="get_entity_network"?"Recorded entity network returned":last?.tool==="get_verse"?"Recorded verse retrieved":last?"Recorded evidence":"Reviewing the recorded research objective","RESEARCHER · PLAYBACK");
  const layout=element("div","","research-grid"), index=element("div","","research-index");
  const allEvents=frames.slice(0,step+1).flatMap(f=>f.events);
  const entities=new Map(), loci=new Set();
  for(const e of allEvents) {
    for(const node of e.nodes) {
      if(node.kind==="entity")entities.set(node.label,node.label);
      // Exact retrieved loci are counted from attributed verse receipts below.
    }
    if(e.verse?.locus)loci.add(e.verse.locus);
  }
  heading(index,"RECORDED RESEARCH REGISTRY");
  const counts=element("div","","registry-counts");
  counts.append(element("span",entities.size+" entity labels"),element("span",loci.size+" verse locations"));
  index.append(counts);
  heading(index,"RECORDED VERSES");
  const verses=frame.events.filter(e=>e.verse).map(e=>e.verse);
  for (const verse of verses.slice(-3)) {
    const c=card(verse.locus||verse.language,verse.text,"source-card");
    c.append(element("small",verse.attribution+" · "+verse.licence,"muted"));index.append(c);
  }
  heading(index,"DISCOVERED SOURCE LOCATIONS");
  for(const locus of [...loci].slice(-12)) index.append(element("p",locus,"source-ref"));
  heading(index,"RECORDED ENTITY INDEX");
  for(const label of [...entities.values()].slice(-12))index.append(element("span",label,"entity-pill"));
  if(step===frames.length-1){
    heading(index,"FINAL VERIFIED SOURCE LOCATIONS");
    for(const source of record.sources)index.append(element("p",[source.work,source.locus].filter(Boolean).join(" · "),"source-ref"));
  }
  layout.append(graph(frame.events),index);container.append(layout);
}
function track(container, count, label) {
  const bar=element("div","","scene-track");
  for(let i=0;i<count;i++){
    const b=element("button",label+" "+(i+1),i===step?"current-shot":"");
    b.type="button";b.setAttribute("aria-pressed",String(i===step));
    b.addEventListener("click",()=>{paused=true;step=i;stop();render();});bar.append(b);
  }
  container.append(bar);
}
function script(container) {
  heading(container,"REEL SCRIPT");
  container.append(element("h3",record.title||"Recorded script","script-title"));
  track(container,record.scenes.length,"Scene");
  const scene=record.scenes[Math.min(step,record.scenes.length-1)];
  if(scene){
    activity(container,"Recorded scene "+Math.min(step+1,record.scenes.length)+" of "+record.scenes.length,"SCRIPTWRITER");
    container.append(card(scene.purpose||"Scene",scene.narration,"script-card output-enter"));
    for(const quote of scene.quotes||[]){
      const view=card(quote.locus+" · "+quote.language,quote.text,"source-card");
      view.append(element("small",quote.attribution+" · "+quote.licence,"muted"));
      container.append(view);
    }
  }
  const gate=element("div","","approval");
  heading(gate,"HUMAN APPROVAL GATE");
  gate.append(element("p",step>=record.scenes.length?"Approved in the original recording. This public replay does not submit an approval or start a job.":"Recorded approval follows the completed script.")); if(step>=record.scenes.length)gate.classList.add("output-enter"); container.append(gate);
}
function storyboard(container) {
  const shots=record.shots||[];heading(container,record.shot_count+" RECORDED SHOTS");
  if(!shots.length){container.append(card("Recorded storyboard","Original shot details are not available in this public excerpt."));return;}
  track(container,shots.length,"Shot");const shot=shots[Math.min(step,shots.length-1)];
  activity(container,"Recorded shot "+(step+1)+" of "+shots.length,"STORYBOARD AGENT");
  container.append(card("Narration",shot.narration,"script-card output-enter"));
  const grid=element("div","","shot-parameters");
  [["Framing",shot.framing],["Motion",shot.motion],["Transition",shot.transition],["Verse overlay",shot.verse_locus]].filter(([,v])=>v).forEach(([k,v])=>grid.append(card(k,v)));
  container.append(grid);
}
function player(container,role) {
  const node=element(role==="reel"?"video":"audio");
  node.controls=true;node.preload="metadata";node.src=media(role);
  if(role==="reel")node.playsInline=true;
  node.addEventListener("play",()=>{paused=true;stop();controls();});
  container.append(node);
}
function audio(container) {
  activity(container,"Azure Speech narration · measured waveform","RECORDED AUDIO");
  const panel=element("div","","audio-panel");heading(panel,"MEASURED NARRATION");
  const peaks=record.waveform||[];
  if(peaks.length){
    const graphic=svg("svg",{viewBox:"0 0 800 160",role:"img",class:"waveform waveform-enter","aria-label":"Waveform measured from the original WAV"});
    peaks.forEach((v,i)=>{if(typeof v==="number"&&Number.isFinite(v)){const x=i*800/peaks.length;graphic.append(svg("line",{x1:x,x2:x,y1:80-Math.max(1,v*76),y2:80+Math.max(1,v*76),class:"wave-peak"}));}});panel.append(graphic);
  }else panel.append(element("p","Measured waveform unavailable; listen to the recorded narration below.","muted"));
  player(panel,"narration");container.append(panel);
}
function images(container) {
  activity(container,"Selected images and verse blocks from the recorded storyboard","RECORDED IMAGE GENERATION");
  const strip=element("div","","image-sequence");strip.tabIndex=0;strip.setAttribute("aria-label","Recorded storyboard filmstrip");
  const roles=record.images;
  const planned=record.visual_shots?.length?record.visual_shots:record.shots?.length?record.shots:[];
  // Preserve the actual shot order and include additional approved stills
  // without inventing a shot ID for assets not referenced by the manifest.
  const referenced=new Set(planned.map(shot=>shot.image));
  const ordered=[...planned,...roles.filter(role=>!referenced.has(role)).map(image=>({image,extra:true}))];
  const revealOrder=[...new Set(ordered.map(shot=>shot.image).filter(role=>roles.includes(role)))];
  ordered.forEach((shot,i)=>{
    const tile=element("article","","film-tile");heading(tile,shot.extra?"RECORDED STILL":"SHOT "+String(i+1).padStart(2,"0"));
    const roleIndex=revealOrder.indexOf(shot.image);
    if(shot.image&&roleIndex>=0&&roleIndex<=step){const img=element("img","",roleIndex===step?"image-enter":"");img.src=media(shot.image);img.alt=shot.extra?"Additional recorded selected visual":"Recorded selected visual for shot "+(i+1);tile.append(img);}
    else {
      const block=element("div",shot.verse_card?["VERSE BLOCK",shot.verse_locus].filter(Boolean).join(" · "):roleIndex>=0?"Next recorded image":"Not included in public image excerpt","verse-card");
      if(shot.verse_card){
        const quote=shot.quotes?.[0];
        if(quote)block.append(element("small",quote.text),element("small",quote.attribution+" · "+quote.licence));
      }
      tile.append(block);
    }
    if(shot.framing)tile.append(element("small",shot.framing));strip.append(tile);
  });
  container.append(strip,element("p",roles.length+" approved recorded stills · no images are being generated now.","muted"));
  if(!paused)requestAnimationFrame(()=>{const currentImage=strip.querySelector(".image-enter");if(currentImage)strip.scrollLeft=Math.max(0,currentImage.closest(".film-tile").offsetLeft-strip.offsetLeft-strip.clientWidth/3);});
}
function finalReel(container) {
  activity(container,"Previously rendered reel ready","RECORDED REMOTION OUTPUT");
  const screen=element("div","","reel-screen");player(screen,"reel");container.append(screen,element("p","Recorded example · no new inference or rendering.","muted"));
}
function render() {
  const stage=$("stage");stage.replaceChildren();stage.dataset.stage="M"+current;
  const head=element("div","","stage-head");
  head.append(element("span",stages[current][2]+"  M"+current+" / 07","stage-mark"),element("span",current===7?"Recorded result ready":"Presenting recorded results","badge"));
  stage.append(head,element("h2",stages[current][0]),element("p",stages[current][1],"stage-description"));
  const content=element("div","","stage-content");
  [seedScene,planner,researcher,script,storyboard,audio,images,finalReel][current](content);
  stage.append(content); controls();
}
async function get(url) {
  const response=await fetch(url,{credentials:"omit",cache:"no-store"});
  if(!response.ok)throw new Error("Public demo unavailable");
  return response.json();
}
async function init() {
  controls();const config=await get("/public-demo/config");
  if(config.mode!=="public-demo"||!config.read_only)throw new Error("Invalid demo configuration");
  for(const sample of config.samples){
    if(!["gita","katha"].includes(sample.id))continue;
    const option=element("option",sample.question);option.value=sample.id;$("sample").append(option);
  }
  $("sample").disabled=false;$("start").disabled=false;
}
$("start").addEventListener("click",async()=>{
  stop();$("stage").replaceChildren();$("start").disabled=true;$("sample").disabled=true;$("error").textContent="";
  try{
    selected=$("sample").value;
    record=await get("/public-demo/data?"+new URLSearchParams({sample:selected}));
    done=new Set();paused=false;$("welcome").hidden=true;$("walkthrough").hidden=false;show(0);
  }catch{record=null;$("error").textContent="Recorded example is unavailable."; $("walkthrough").hidden=true;$("welcome").hidden=false;controls();}
  finally{$("start").disabled=false;$("sample").disabled=false;}
});
$("pause").addEventListener("click",()=>{paused=!paused;controls();schedule();});
$("restart").addEventListener("click",()=>{if(record){done=new Set();paused=false;show(0);}});
init().catch(()=>{$("error").textContent="Recorded examples are unavailable.";});
