import React, {useEffect, useState} from 'react';
import {
  AbsoluteFill, Audio, Composition, Img, cancelRender, continueRender, delayRender,
  interpolate, registerRoot, staticFile, useCurrentFrame, useVideoConfig, Easing,
} from 'remotion';
import '@fontsource/noto-sans/400.css';
import '@fontsource/noto-sans/600.css';
import '@fontsource/noto-sans-devanagari/400.css';
import '@fontsource/noto-sans-devanagari/600.css';
import {assertPlan, verseLeadInPicture, type Atmosphere, type Cinematic, type Cue, type Page, type RenderPlan, type Verse} from './plan';
const clamp = {extrapolateLeft:'clamp' as const,extrapolateRight:'clamp' as const};
const gold='#f5c87e';
const cream='#fff5e2';

function Fonts() {
  const [handle] = useState(()=>delayRender('Load local Noto fonts'));
  useEffect(()=>{
    Promise.all([
      document.fonts.load('400 52px "Noto Sans"', 'Śreyas karma'),
      document.fonts.load('600 52px "Noto Sans"', 'Śreyas karma'),
      document.fonts.load('400 64px "Noto Sans Devanagari"', 'कर्मण्येवाधिकारस्ते'),
      document.fonts.load('600 64px "Noto Sans Devanagari"', 'कर्मण्येवाधिकारस्ते'),
    ]).then(()=>continueRender(handle)).catch(cancelRender);
  },[handle]);
  return null;
}

const ease = (t:number, kind:string) => kind==='smooth' ? t*t*(3-2*t) :
  kind==='in' ? t*t : kind==='out' ? 1-(1-t)*(1-t) : t;
const lerp = (a:number,b:number,t:number) => a+(b-a)*t;
function cinematicCamera(cue:Cue, progress:number) {
  const keys=cue.cinematic!.camera.keyframes;
  const at=keys.findIndex(k=>k.at>=progress);
  if(at<=0) return keys[at===0 ? 0 : keys.length-1];
  const a=keys[at-1], b=keys[at];
  const t=ease((progress-a.at)/(b.at-a.at),a.ease);
  // The safe crop region is convex in scale,x,y. Interpolate all three
  // together so no intermediate frame can expose a canvas edge.
  return {scale:lerp(a.scale,b.scale,t), x:lerp(a.x,b.x,t), y:lerp(a.y,b.y,t)};
}
const atmosphereColors={warm:'244,182,99',cool:'133,181,225',neutral:'239,234,220'};
function AtmosphereLayer({layer,progress}:{layer:Atmosphere;progress:number}) {
  if(progress<layer.from || progress>layer.to || layer.opacity===0) return null;
  const local=(progress-layer.from)/(layer.to-layer.from);
  const alpha=layer.opacity*Math.min(1,local*10,(1-local)*10);
  const rgb=atmosphereColors[layer.color];
  const x=layer.x*100,y=layer.y*100;
  const radius=layer.size*75;
  const color=(opacity:number)=>`rgba(${rgb},${opacity})`;
  const styles:Record<string,string> = {
    vignette:`radial-gradient(ellipse at ${x}% ${y}%,transparent ${radius/2}%,rgba(6,7,11,.95) 100%)`,
    haze:`radial-gradient(ellipse at ${x}% ${y}%,${color(.85)},transparent ${radius+20}%)`,
    light:`conic-gradient(from 205deg at ${x}% ${y}%,transparent 0deg,${color(.85)} 10deg,transparent 46deg,transparent 360deg)`,
    glow:`radial-gradient(circle at ${x}% ${y}%,${color(1)},${color(.28)} ${radius/2}%,transparent ${radius}%)`,
    grain:`repeating-linear-gradient(121deg,${color(.18)} 0px,transparent 1px,transparent 4px)`,
    gradient:`linear-gradient(${Math.round(180*layer.x+45)}deg,${color(.86)},transparent ${30+60*layer.size}%)`,
  };
  if(layer.kind==='dust') return <AbsoluteFill style={{pointerEvents:'none',opacity:alpha}}>
    {Array.from({length:18},(_,i)=>{
      // A fixed non-random arrangement, with very slow frame-driven drift.
      const u=((i*37+11)%101)/100-.5,v=((i*73+9)%103)/102-.5;
      const px=Math.min(.99,Math.max(.01,layer.x+u*layer.size));
      const py=Math.min(.99,Math.max(.01,layer.y+v*layer.size-.035*local));
      const diameter=2+(i%4)*1.4;
      return <div key={i} style={{position:'absolute',left:`${px*100}%`,top:`${py*100}%`,
        width:diameter,height:diameter,borderRadius:'50%',background:color(.75),
        boxShadow:`0 0 7px ${color(.5)}`,opacity:.4+.5*Math.sin(Math.PI*(local+i/18))**2}}/>;
    })}
  </AbsoluteFill>;
  return <AbsoluteFill style={{pointerEvents:'none',opacity:alpha,background:styles[layer.kind]}}/>;
}
function Still({cue,frame,opacity=1,clipPath}:{cue:Cue;frame:number;opacity?:number;clipPath?:string}) {
  const {width,height}=useVideoConfig();
  if(!cue.media)return null;
  const timelineProgress=interpolate(frame,[cue.start_frame,Math.max(cue.start_frame+1,cue.end_frame-1)],[0,1],clamp);
  const progress=interpolate(frame,[cue.start_frame,Math.max(cue.start_frame+1,cue.end_frame-1)],[0,1],
    {...clamp,easing:Easing.inOut(Easing.sin)});
  const {camera}=cue;
  const shotCamera=cue.cinematic?cinematicCamera(cue,timelineProgress):null;
  const scale=shotCamera?.scale ?? (camera.kind==='push'?1+(camera.scale-1)*progress:camera.scale);
  const dx=(shotCamera?.x ?? camera.x*(2*progress-1))*width;
  const dy=(shotCamera?.y ?? camera.y*(2*progress-1))*height;
  return <AbsoluteFill style={{overflow:'hidden',opacity,clipPath}}>
    <Img src={staticFile(cue.media)} style={{width:'100%',height:'100%',objectFit:'cover',
      transform:`translate(${dx}px,${dy}px) scale(${scale})`,transformOrigin:'center'}}/>
    {cue.cinematic?.atmosphere.map((layer,i)=><AtmosphereLayer key={i} layer={layer} progress={timelineProgress}/>)}
  </AbsoluteFill>;
}
function Caption({page,sample,verse,style='classic'}:{page:Page;sample:number;verse:boolean;style?:Cinematic['caption']}) {
  const minimal=style==='minimal', film=style==='cinematic';
  return <div style={{position:'absolute',left:90,right:150,bottom:verse?180:290,
    display:'flex',justifyContent:'center',pointerEvents:'none'}}>
    <div style={{color:cream,fontFamily:'Noto Sans',fontWeight:600,fontSize:49,
      lineHeight:1.28,textAlign:'center',padding:minimal?'12px 20px':'20px 28px',borderRadius:minimal?8:22,
      background:verse?(minimal||film?'rgba(31,21,11,.82)':'rgba(31,21,11,.74)'):minimal?'rgba(6,7,11,.74)':film?'rgba(18,16,14,.88)':'rgba(10,10,12,.76)',
      borderTop:film?'2px solid #b89962':undefined,
      maxWidth:'100%',textShadow:'0 2px 4px #000'}}>
      {page.tokens.map((t,i)=><React.Fragment key={i}>{i?' ':''}
        <span style={{color:t.start_sample!==null && t.end_sample!==null &&
          sample>=t.start_sample && sample<t.end_sample?gold:cream}}>{t.text}</span>
      </React.Fragment>)}
    </div>
  </div>;
}

function VerseCard({verse,sample,rate,page,style='classic',caption='classic'}:{verse:Verse;sample:number;rate:number;page:Page|undefined;style?:Cinematic['verse'];caption?:Cinematic['caption']}) {
  const parchment=style==='parchment', midnight=style==='midnight';
  const panel=parchment?'radial-gradient(ellipse at 50% 35%,#513b25 0%,#231911 85%)':
    midnight?'radial-gradient(ellipse at 50% 35%,#263249 0%,#121624 70%,#0b1019 100%)':
    'radial-gradient(ellipse at 50% 40%,#35251b 0%,#191316 65%,#100f14 100%)';
  const r=verse.read_window;
  // Split only at natural verse punctuation; display exact complete original
  // characters. The line break is typography, not a rewritten quotation.
  const source=verse.sanskrit;
  const at=source.indexOf('।');
  const lines=at>=0 && at<source.length-1?[source.slice(0,at+1),source.slice(at+1)]:[source];
  return <AbsoluteFill style={{background:panel,
    color:cream,fontFamily:'Noto Sans'}}>
    <div style={{position:'absolute',top:155,bottom:160,left:70,right:128,border:midnight?'2px solid #526981':parchment?'3px double #ae8c55':'2px solid #88623b',
      borderRadius:parchment?5:16}}/>
    <div style={{position:'absolute',top:240,left:120,right:178,textAlign:'center',color:gold,
      fontWeight:600,fontSize:35,letterSpacing:2}}>{verse.work}</div>
    <div style={{position:'absolute',top:298,left:120,right:178,textAlign:'center',fontSize:29,
      color:'#d5b68d'}}>{verse.locus}</div>
    <div lang="sa" style={{position:'absolute',top:440,left:112,right:170,
      textAlign:'center',fontFamily:'Noto Sans Devanagari',fontSize:source.length>110?52:59,fontWeight:400,lineHeight:1.75,
      textWrap:'balance'}}>
      {lines.map((line,i)=>{
        const reveal=r && sample<r.start_sample ? 0 : r && sample<r.end_sample
          ?interpolate(sample,[r.start_sample+i*rate*1.15,
            r.start_sample+i*rate*1.15+rate*.55],[0,1],clamp):1;
        return <div key={i} style={{opacity:reveal,whiteSpace:'pre-wrap'}}>{line}</div>;
      })}
    </div>
    {r && sample>=r.start_sample && sample<r.end_sample?
      <div style={{position:'absolute',bottom:330,left:120,right:178,textAlign:'center',
        color:'#d0b58d',fontSize:30,letterSpacing:2}}>{r.kind==='spoken_recitation'?'LISTEN TO THE VERSE':'READ THE VERSE'}</div>:
      page?<Caption page={page} sample={sample} verse style={caption}/>:null}
  </AbsoluteFill>;
}

function Film({plan}:{plan:RenderPlan}) {
  const frame=useCurrentFrame();
  const sample=Math.floor(frame*plan.sample_rate_hz/plan.fps);
  const idx=plan.cues.findIndex(c=>frame>=c.start_frame && frame<c.end_frame);
  if(idx<0) throw Error('Frame not covered by compiled cue');
  const cue=plan.cues[idx], previous=plan.cues[idx-1];
  const verse=plan.verse_groups.find(v=>v.id===cue.verse_group);
  const page=plan.captions.find(c=>sample>=c.start_sample && sample<c.end_sample);
  const leadInPicture=verseLeadInPicture(plan.cues,idx,verse,sample);
  const dissolve=cue.transition==='dissolve' && previous?.media && cue.media
    ?interpolate(frame,[cue.start_frame,Math.min(cue.end_frame-1,cue.start_frame+11)],[0,1],clamp):1;
  const cinematicTransition=cue.cinematic?.transition;
  const blend=cinematicTransition && cinematicTransition.kind!=='cut' && previous?.media && cue.media
    ?interpolate(frame,[cue.start_frame,cue.start_frame+cinematicTransition.frames],[0,1],clamp):1;
  const kind=cinematicTransition?.kind;
  const filmFade=interpolate(frame,[0,10,plan.duration_frames-15,plan.duration_frames-1],[0,1,1,0],clamp);
  return <AbsoluteFill style={{backgroundColor:'#100f14'}}>
    <Fonts/>
    <Audio src={staticFile(plan.audio.path)} volume={1} playbackRate={1}/>
    <AbsoluteFill style={{opacity:filmFade}}>
      {leadInPicture ? <>
        <Still cue={leadInPicture} frame={leadInPicture.end_frame-1}/>
        <AbsoluteFill style={{background:'linear-gradient(transparent 55%,rgba(0,0,0,.22) 80%,rgba(0,0,0,.38))'}}/>
        {page && <Caption page={page} sample={sample} verse={false} style={leadInPicture.cinematic?.caption}/>}
      </>:verse ? <VerseCard verse={verse} sample={sample} rate={plan.sample_rate_hz} page={page} style={cue.cinematic?.verse} caption={cue.cinematic?.caption}/> :
        <>
          {cue.cinematic ? <>
            {blend<1 && previous && <Still cue={previous} frame={previous.end_frame-1}
              opacity={kind==='dip'?Math.max(0,1-2*blend):1}/>}
            <Still cue={cue} frame={frame}
              opacity={kind==='dip'?Math.max(0,2*blend-1):kind==='dissolve'?blend:1}
              clipPath={kind==='wipe'&&blend<1?`inset(0 ${(1-blend)*100}% 0 0)`:undefined}/>
          </>:<>
            {dissolve<1 && previous && <Still cue={previous} frame={previous.end_frame-1}/>}
            <Still cue={cue} frame={frame} opacity={dissolve}/>
          </>}
          <AbsoluteFill style={{background:'linear-gradient(transparent 55%,rgba(0,0,0,.22) 80%,rgba(0,0,0,.38))'}}/>
          {page && <Caption page={page} sample={sample} verse={false} style={cue.cinematic?.caption}/>}
        </>}
    </AbsoluteFill>
  {plan.demo && <div style={{position:'absolute', top:42, left:42, padding:'14px 20px',
      borderRadius:8, background:'rgba(12,17,24,.88)', color:'#f6e6c1', fontSize:28,
      fontFamily:'Noto Sans', fontWeight:700, letterSpacing:1.4, zIndex:100}}>
      DEMO · SYNTHETIC MEDIA
    </div>}
    </AbsoluteFill>;
}
const Root=()=> <Composition id="TaoEpisode" component={Film} width={1080} height={1920}
  fps={30} durationInFrames={1}
  defaultProps={{plan:null as unknown as RenderPlan}}
  calculateMetadata={({props})=>{
    assertPlan(props.plan);
    return {durationInFrames:props.plan.duration_frames,fps:props.plan.fps};
  }}/>;
registerRoot(Root);
