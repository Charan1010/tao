import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {bundle} from '@remotion/bundler';
import {openBrowser, renderMedia, renderStill, selectComposition} from '@remotion/renderer';
const root=path.dirname(fileURLToPath(import.meta.url));
const args=process.argv.slice(2);
const out=path.resolve(args[0] ?? '.');
const scale=Number(args[1] ?? '0.5');
const concurrency=Number(args[2] ?? '3');
if(![0.5,1,0.25].includes(scale) || !Number.isInteger(concurrency) || concurrency<1 || concurrency>8)
  throw Error('Invalid render options');
const plan=JSON.parse(fs.readFileSync(path.join(out,'render_plan.json'),'utf8'));
const inputProps={plan};
const browserExecutable=process.env.TAO_CHROMIUM || undefined;
// Some restricted local runners allow a loopback HTTP server but not network
// interface enumeration. Advertise only the known loopback, never discover
// or expose external interfaces. Remotion's local static server binds 127.0.0.1.
try { os.networkInterfaces(); } catch (error) {
  if (error.code !== 'ERR_SYSTEM_ERROR' || error.info?.syscall !== 'uv_interface_addresses') throw error;
  console.log('Network interface enumeration unavailable; using local loopback only.');
  os.networkInterfaces=()=>({lo:[{address:'127.0.0.1',netmask:'255.0.0.0',
    family:'IPv4',mac:'00:00:00:00:00:00',internal:true,cidr:'127.0.0.1/8'}]});
}
const browserOptions={browserExecutable,chromiumOptions:{disableWebSecurity:false}};
console.log('Bundling',plan.episode);
const serveUrl=await bundle({entryPoint:path.join(root,'src/index.tsx'),
  publicDir:path.join(out,'public'),onProgress:p=>{if(p===100)console.log('Bundled Remotion');}});
let browser;
try{
  browser=await openBrowser('chrome',browserOptions);
  const options={...browserOptions,puppeteerInstance:browser};
  const composition=await selectComposition({serveUrl,id:'TaoEpisode',inputProps,...options});
  console.log('Browser and composition ready',plan.episode);
  const stills=Array.from(new Set([30,...plan.cues.map(c=>Math.min(c.end_frame-1,c.start_frame+Math.floor((c.end_frame-c.start_frame)/2))),
    ...plan.verse_groups.filter(v=>v.read_window).map(v=>Math.floor((v.read_window.start_sample+v.read_window.end_sample)/2*plan.fps/plan.sample_rate_hz))]));
  const previewDir=path.join(out,'frames');fs.mkdirSync(previewDir,{recursive:true});
  for(const frame of stills)if(frame>=0&&frame<plan.duration_frames)
    await renderStill({composition,serveUrl,inputProps,frame,scale,output:path.join(previewDir,`frame-${String(frame).padStart(5,'0')}.png`),...options});
  console.log('Preview stills ready',plan.episode);
  let last=-1;
  // Server telemetry is voluntary for Free License users; no remote license key/usage event.
  await renderMedia({composition,serveUrl,inputProps,codec:'h264',audioCodec:'aac',
    pixelFormat:'yuv420p',enforceAudioTrack:true,outputLocation:path.join(out,'review.mp4'),scale,concurrency,crf:24,
    sampleRate:plan.sample_rate_hz,...options,
    onProgress:({progress})=>{const pct=Math.floor(progress*100);if(pct>=last+5){last=pct;console.log('Render',pct+'%');}}});
  console.log('Rendered',out);
} finally {
  if(browser) await browser.close({silent:true});
  fs.rmSync(serveUrl,{recursive:true,force:true});
}
