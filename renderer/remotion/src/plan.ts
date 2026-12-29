export type Token = {text: string; start_sample: number | null; end_sample: number | null};
export type Page = {text: string; start_sample: number; end_sample: number; tokens: Token[]; timing_kind: string};
export type Camera = {kind: string; scale: number; x: number; y: number};
export type Keyframe = {at: number; scale: number; x: number; y: number; ease: 'linear'|'smooth'|'in'|'out'};
export type Atmosphere = {
  kind: 'vignette'|'haze'|'light'|'grain'|'glow'|'dust'|'gradient';
  color: 'warm'|'cool'|'neutral'; x: number; y: number; size: number; opacity: number;
  from: number; to: number;
};
export type Cinematic = {
  camera: {keyframes: Keyframe[]};
  transition: {kind:'cut'|'dissolve'|'dip'|'wipe'; frames:number};
  atmosphere: Atmosphere[];
  caption:'classic'|'minimal'|'cinematic';
  verse:'classic'|'parchment'|'midnight';
  intention:string;
};
export type Cue = {
  cue_id: string; parent_shot_id: string; asset_id: string | null; media: string | null; asset_sha256: string | null; asset_status: string;
  start_frame: number; end_frame: number; start_sample: number; end_sample: number;
  camera: Camera; transition: string; verse_group: number | null;
  cinematic?: Cinematic;
};
export type Verse = {
  id: number; locus: string; work: string; sanskrit: string; english: string;
  translator: string; translation_license: string; source_url: string;
  start_sample: number; end_sample: number;
  read_window: {start_sample: number; end_sample: number; rms_dbfs: number; kind?: "spoken_recitation"} | null;
};
export type RenderPlan = {
  schema_version: string; episode: string; episode_id: string; fps: number;
  width: number; height: number; sample_rate_hz: number; total_samples: number;
  duration_frames: number; audio: {path: string; sha256: string}; cues: Cue[];
  verse_groups: Verse[]; captions: Page[]; publication_blocked: boolean;
  technical_handoff_ready: boolean; quality_warnings: unknown[]; editor: string;
  motion_mode: string; demo?: boolean;
};

/**
 * During the spoken verse lead-in, hold the preceding picture at its final
 * frame. The cue/sample clock and the verse text reveal remain authoritative:
 * never shift narration, cut boundaries, or an already-started recitation.
 * Only borrow the picture adjacent to this contiguous verse group; if there
 * is no such picture (e.g. the film begins with a verse), keep the verse card.
 */
export function verseLeadInPicture(cues: Cue[], index: number, verse: Verse | undefined, sample: number): Cue | undefined {
  const read = verse?.read_window;
  if (verse === undefined || read?.kind !== 'spoken_recitation' || sample >= read.start_sample ||
      cues[index]?.verse_group !== verse.id) return undefined;
  let prior = index - 1;
  while (prior >= 0 && cues[prior].verse_group === verse.id) prior--;
  const picture = cues[prior];
  return picture?.media && picture.verse_group === null ? picture : undefined;
}

export const safeMedia = (path: string) => /^media\/(?:narration\.wav|[AI]\d+\.(?:png|jpg))$/.test(path);
const within = (n: number, lo: number, hi: number) => Number.isFinite(n) && n>=lo && n<=hi;
function assertCinematic(c: Cinematic, frames: number, mode: string) {
  if(!c || typeof c!=='object' || !['template','creative'].includes(mode) ||
    !c.camera || !Array.isArray(c.camera.keyframes) || !Array.isArray(c.atmosphere) ||
    !c.transition || !['cut','dissolve','dip','wipe'].includes(c.transition.kind) ||
    !Number.isInteger(c.transition.frames) ||
    !within(c.transition.frames,0,Math.min(30,Math.floor(frames/3))) ||
    (c.transition.kind==='cut' ? c.transition.frames!==0 : c.transition.frames<2) ||
    !['classic','minimal','cinematic'].includes(c.caption) ||
    !['classic','parchment','midnight'].includes(c.verse) ||
    (typeof c.intention!=='string' || c.intention.length<1 || c.intention.length>400))
    throw Error('Invalid cinematic controls');
  const keys=c.camera.keyframes;
  if(keys.length<2 || keys.length>(mode==='creative'?5:2) ||
    keys[0]?.at!==0 || keys[keys.length-1]?.at!==1 ||
    c.atmosphere.length>(mode==='creative'?3:1))
    throw Error('Invalid cinematic keyframe or effect count');
  let previous=-1;
  for(const k of keys) {
    if(!k || !within(k.at,0,1) || k.at<=previous ||
      !within(k.scale,1,1.3) || !within(k.x,-(k.scale-1)/2-1e-8,(k.scale-1)/2+1e-8) ||
      !within(k.y,-(k.scale-1)/2-1e-8,(k.scale-1)/2+1e-8) ||
      !['linear','smooth','in','out'].includes(k.ease))
      throw Error('Unsafe cinematic camera');
    previous=k.at;
  }
  if(c.atmosphere.reduce((total,a)=>total+a.opacity,0)>.4) throw Error('Combined atmosphere intensity exceeds safe limit');
  for(const a of c.atmosphere) {
    if(!a || !['vignette','haze','light','grain','glow','dust','gradient'].includes(a.kind) ||
      !['warm','cool','neutral'].includes(a.color) ||
      !within(a.x,0,1) || !within(a.y,0,1) || !within(a.size,.1,1) ||
      !within(a.opacity,0,.25) || !within(a.from,0,1) || !within(a.to,0,1) || a.from>=a.to)
      throw Error('Unsafe cinematic atmosphere');
  }
}
export function assertPlan(p: RenderPlan) {
  if (p.schema_version!=='m7-render-v1' || !p.technical_handoff_ready ||
      p.fps!==30 || p.width!==1080 || p.height!==1920 ||
      !Number.isInteger(p.sample_rate_hz) || p.sample_rate_hz<=0 ||
      !Number.isInteger(p.total_samples) || p.total_samples<=0 ||
      p.duration_frames!==Math.ceil(p.total_samples*p.fps/p.sample_rate_hz) ||
      p.audio.path!=='media/narration.wav') throw Error('Invalid compiled M7 header');
  const frameAt=(sample:number)=>Math.floor((sample*p.fps*2+p.sample_rate_hz)/(2*p.sample_rate_hz));
  let f=0,s=0;
  const ids = new Set<string>();
  const verseStyle=new Map<number,string>();
  let priorCue:Cue|undefined;
  for (const cue of p.cues) {
    if (ids.has(cue.cue_id) || cue.start_frame!==f || cue.start_sample!==s ||
        cue.end_frame<=f || cue.end_sample<=s ||
        cue.start_frame!==frameAt(cue.start_sample) ||
        cue.end_frame!==(cue.end_sample===p.total_samples?p.duration_frames:frameAt(cue.end_sample)) ||
        !Number.isInteger(cue.end_frame) || !Number.isInteger(cue.end_sample) ||
        (cue.media!==null ? (!safeMedia(cue.media)||cue.media===p.audio.path) : cue.verse_group===null) ||
        !['static','push','drift'].includes(cue.camera.kind) ||
        !['cut','dissolve'].includes(cue.transition) ||
        ![cue.camera.scale,cue.camera.x,cue.camera.y].every(Number.isFinite) ||
        cue.camera.scale<1 || cue.camera.scale>1.12 ||
        Math.abs(cue.camera.x)>(cue.camera.scale-1)/2 ||
        Math.abs(cue.camera.y)>(cue.camera.scale-1)/2 ||
        (cue.verse_group!==null && !p.verse_groups.some(v=>v.id===cue.verse_group)))
      throw Error('Invalid compiled cue '+cue.cue_id);
    if(cue.cinematic!==undefined) {
      assertCinematic(cue.cinematic,cue.end_frame-cue.start_frame,p.motion_mode);
      const c=cue.cinematic;
      if(c.transition.kind!=='cut' && (!cue.media || !priorCue?.media))
        throw Error('Cinematic transition requires neighboring picture cues');
      if(cue.verse_group!==null && (c.atmosphere.length>0 || c.transition.kind!=='cut' ||
        c.camera.keyframes.some(k=>k.scale!==1 || k.x!==0 || k.y!==0)))
        throw Error('Verse typography cannot alter verified reading interval or add picture effects');
    }
    if(cue.verse_group!==null) {
      const style=cue.cinematic?.verse || 'classic';
      const prior=verseStyle.get(cue.verse_group);
      if(prior!==undefined && style!==prior) throw Error('Inconsistent verse group styling');
      verseStyle.set(cue.verse_group,style);
    }
    priorCue=cue;
    ids.add(cue.cue_id); f=cue.end_frame; s=cue.end_sample;
  }
  if (f!==p.duration_frames || s!==p.total_samples) throw Error('Incomplete compiled timeline');
}
