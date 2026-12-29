import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {stripTypeScriptTypes} from 'node:module';

// The renderer package is CommonJS but its bundled .ts files use ES modules.
// Load the self-contained plan module as ESM using Node 24's type stripper.
const planSource=readFileSync(new URL('./src/plan.ts',import.meta.url),'utf8');
const {verseLeadInPicture}=await import('data:text/javascript;base64,'+
  Buffer.from(stripTypeScriptTypes(planSource)).toString('base64'));

const picture={cue_id:'S001',media:'media/A001.jpg',verse_group:null,start_frame:0,end_frame:30};
const verse1={cue_id:'S002',media:null,verse_group:0,start_frame:30,end_frame:45};
const verse2={cue_id:'S003',media:null,verse_group:0,start_frame:45,end_frame:90};
const recitation={id:0,read_window:{kind:'spoken_recitation',start_sample:48000,end_sample:64000}};
const cues=[picture,verse1,verse2];

test('spoken verse lead-in holds prior picture across the entire verse group, then releases at the measured onset',()=>{
  // 24 kHz / 30 fps: the second verse cue begins at sample 36000, the
  // measured recitation begins at frame 60/sample 48000.
  assert.equal(verseLeadInPicture(cues,1,recitation,24000),picture);
  assert.equal(verseLeadInPicture(cues,2,recitation,47200),picture);
  assert.equal(verseLeadInPicture(cues,2,recitation,47999),picture);
  assert.equal(verseLeadInPicture(cues,2,recitation,48000),undefined);
  assert.equal(verseLeadInPicture(cues,2,recitation,64000),undefined);
  assert.equal(picture.end_frame,30);
  assert.equal(verse2.end_frame,90);
});
test('silent reading, no measured onset, other cue, and absent previous picture preserve the original card behavior',()=>{
  assert.equal(verseLeadInPicture(cues,1,{id:0,read_window:null},24000),undefined);
  assert.equal(verseLeadInPicture(cues,1,{id:0,read_window:{start_sample:48000,end_sample:64000}},24000),undefined);
  assert.equal(verseLeadInPicture(cues,0,recitation,0),undefined);
  assert.equal(verseLeadInPicture(cues,0,undefined,0),undefined);
  assert.equal(verseLeadInPicture([verse1,verse2],1,recitation,36000),undefined);
  assert.equal(verseLeadInPicture([{...verse1,verse_group:1},verse2],1,recitation,36000),undefined);
  assert.equal(verseLeadInPicture([picture,{...verse1,verse_group:1},verse2],2,recitation,36000),undefined);
});
