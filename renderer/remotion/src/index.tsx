import React, {useEffect, useState} from 'react';
import {
  AbsoluteFill, Audio, Composition, Img, cancelRender, continueRender, delayRender,
  interpolate, registerRoot, staticFile, useCurrentFrame, useVideoConfig, Easing,
} from 'remotion';
import '@fontsource/noto-sans/400.css';
import '@fontsource/noto-sans/600.css';
import '@fontsource/noto-sans-devanagari/400.css';
import '@fontsource/noto-sans-devanagari/600.css';
import {assertPlan, type Cue, type Page, type RenderPlan, type Verse} from './plan';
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

function Still({cue,frame,opacity=1}:{cue:Cue;frame:number;opacity?:number}) {
  if(!cue.media)return null;
  const {width,height}=useVideoConfig();
  const progress=interpolate(frame,[cue.start_frame,Math.max(cue.start_frame+1,cue.end_frame-1)],[0,1],
    {...clamp,easing:Easing.inOut(Easing.sin)});
  const {camera}=cue;
  const scale=camera.kind==='push'?1+(camera.scale-1)*progress:camera.scale;
  const dx=camera.x*width*(2*progress-1),dy=camera.y*height*(2*progress-1);
  return <AbsoluteFill style={{overflow:'hidden',opacity}}>
    <Img src={staticFile(cue.media)} style={{width:'100%',height:'100%',objectFit:'cover',
      transform:`translate(${dx}px,${dy}px) scale(${scale})`,transformOrigin:'center'}}/>
  </AbsoluteFill>;
}

function Caption({page,sample,verse}:{page:Page;sample:number;verse:boolean}) {
  return <div style={{position:'absolute',left:90,right:150,bottom:verse?180:290,
    display:'flex',justifyContent:'center',pointerEvents:'none'}}>
    <div style={{color:cream,fontFamily:'Noto Sans',fontWeight:600,fontSize:49,
      lineHeight:1.28,textAlign:'center',padding:'20px 28px',borderRadius:22,
      background:verse?'rgba(31,21,11,.74)':'rgba(10,10,12,.76)',
      maxWidth:'100%',textShadow:'0 2px 4px #000'}}>
      {page.tokens.map((t,i)=><React.Fragment key={i}>{i?' ':''}
        <span style={{color:t.start_sample!==null && t.end_sample!==null &&
          sample>=t.start_sample && sample<t.end_sample?gold:cream}}>{t.text}</span>
      </React.Fragment>)}
    </div>
  </div>;
}

function VerseCard({verse,sample,rate,page}:{verse:Verse;sample:number;rate:number;page:Page|undefined}) {
  const r=verse.read_window;
  // Split only at natural verse punctuation; display exact complete original
  // characters. The line break is typography, not a rewritten quotation.
  const source=verse.sanskrit;
  const at=source.indexOf('।');
  const lines=at>=0 && at<source.length-1?[source.slice(0,at+1),source.slice(at+1)]:[source];
  return <AbsoluteFill style={{background:'radial-gradient(ellipse at 50% 40%,#35251b 0%,#191316 65%,#100f14 100%)',
    color:cream,fontFamily:'Noto Sans'}}>
    <div style={{position:'absolute',top:155,bottom:160,left:70,right:128,border:'2px solid #88623b',
      borderRadius:16}}/>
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
        color:'#d0b58d',fontSize:30,letterSpacing:2}}>READ THE VERSE</div>:
      page?<Caption page={page} sample={sample} verse/>:null}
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
  const dissolve=cue.transition==='dissolve' && previous?.media && cue.media
    ?interpolate(frame,[cue.start_frame,Math.min(cue.end_frame-1,cue.start_frame+11)],[0,1],clamp):1;
  const filmFade=interpolate(frame,[0,10,plan.duration_frames-15,plan.duration_frames-1],[0,1,1,0],clamp);
  return <AbsoluteFill style={{backgroundColor:'#100f14'}}>
    <Fonts/>
    <Audio src={staticFile(plan.audio.path)} volume={1} playbackRate={1}/>
    <AbsoluteFill style={{opacity:filmFade}}>
      {verse ? <VerseCard verse={verse} sample={sample} rate={plan.sample_rate_hz} page={page}/> :
        <>
          {dissolve<1 && previous && <Still cue={previous} frame={previous.end_frame-1}/>}
          <Still cue={cue} frame={frame} opacity={dissolve}/>
          <AbsoluteFill style={{background:'linear-gradient(transparent 55%,rgba(0,0,0,.22) 80%,rgba(0,0,0,.38))'}}/>
          {page && <Caption page={page} sample={sample} verse={false}/>}
        </>}
    </AbsoluteFill>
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
