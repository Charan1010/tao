export type Token = {text: string; start_sample: number | null; end_sample: number | null};
export type Page = {text: string; start_sample: number; end_sample: number; tokens: Token[]; timing_kind: string};
export type Camera = {kind: string; scale: number; x: number; y: number};
export type Cue = {
  cue_id: string; parent_shot_id: string; asset_id: string | null; media: string | null; asset_sha256: string | null; asset_status: string;
  start_frame: number; end_frame: number; start_sample: number; end_sample: number;
  camera: Camera; transition: string; verse_group: number | null;
};
export type Verse = {
  id: number; locus: string; work: string; sanskrit: string; english: string;
  translator: string; translation_license: string; source_url: string;
  start_sample: number; end_sample: number;
  read_window: {start_sample: number; end_sample: number; rms_dbfs: number} | null;
};
export type RenderPlan = {
  schema_version: string; episode: string; episode_id: string; fps: number;
  width: number; height: number; sample_rate_hz: number; total_samples: number;
  duration_frames: number; audio: {path: string; sha256: string}; cues: Cue[];
  verse_groups: Verse[]; captions: Page[]; publication_blocked: boolean;
  technical_handoff_ready: boolean; quality_warnings: unknown[]; editor: string;
  motion_mode: string;
};
export const safeMedia = (path: string) => /^media\/(?:narration\.wav|[AI]\d+\.(?:png|jpg))$/.test(path);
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
    ids.add(cue.cue_id); f=cue.end_frame; s=cue.end_sample;
  }
  if (f!==p.duration_frames || s!==p.total_samples) throw Error('Incomplete compiled timeline');
}
