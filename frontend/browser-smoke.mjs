// Real Chromium against the local API; no provider keys or external website.
import { spawn } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import assert from "node:assert/strict";

const base = "http://127.0.0.1:8138";
const profile = await mkdtemp(join(tmpdir(), "tao-browser-"));
const chrome = spawn(
  process.env.TAO_CHROMIUM,
  [
    "--headless=new",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--remote-debugging-port=0",
    "--user-data-dir=" + profile,
    "about:blank",
  ],
  { stdio: "ignore" },
);
let ws;
let recording = false;
let captureLoop;
const recordingDir = "runs/studio-recording";
const recordedFrames = [];
async function stopRecording() {
  recording = false;
  await captureLoop;
  if (!recordedFrames.length) throw Error("No browser frames captured");
  const entries = ["ffconcat version 1.0"];
  for (let i = 0; i < recordedFrames.length; i++) {
    const frame = recordedFrames[i];
    entries.push("file '" + frame.name + "'");
    const duration = i + 1 < recordedFrames.length ? (recordedFrames[i+1].ts - frame.ts) / 1000 : 1;
    entries.push("duration " + Math.min(4, Math.max(0.04, duration)).toFixed(3));
  }
  entries.push("file '" + recordedFrames.at(-1).name + "'");
  await writeFile(join(recordingDir, "frames.ffconcat"), entries.join("\n") + "\n");
}
async function waitFor(fn, ms = 120000) {
  const until = Date.now() + ms;
  let error;
  while (Date.now() < until) {
    try {
      const v = await fn();
      if (v) return v;
    } catch (e) {
      error = e;
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw Error("Timed out: " + String(error ?? fn));
}
try {
  const port = await waitFor(
    async () =>
      Number(
        (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split(
          "\n",
        )[0],
      ),
    30000,
  );
  const targets = await (
    await fetch(`http://127.0.0.1:${port}/json/list`)
  ).json();
  ws = new WebSocket(
    targets.find((t) => t.type === "page").webSocketDebuggerUrl,
  );
  await new Promise((r, j) => {
    ws.onopen = r;
    ws.onerror = j;
  });
  const pending = new Map();
  let seq = 0;
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) {
      const [r, j] = pending.get(m.id);
      pending.delete(m.id);
      m.error ? j(Error(m.error.message)) : r(m.result);
    }
  };
  const call = (method, params = {}) =>
    new Promise((r, j) => {
      const id = ++seq;
      pending.set(id, [r, j]);
      ws.send(JSON.stringify({ id, method, params }));
    });
  const evaluate = async (expression) => {
    const result = await call("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (result.exceptionDetails) throw Error(result.exceptionDetails.text);
    return result.result.value;
  };
  const screenshot = async (stage) => {
    await evaluate(
      `document.getElementById("${stage}").scrollIntoView({behavior:"instant",block:"start"})`,
    );
    await new Promise((r) => setTimeout(r, 2000));
    const screen = await call("Page.captureScreenshot", { format: "png" });
    await mkdir("runs/studio-screenshots", { recursive: true });
    await writeFile(
      `runs/studio-screenshots/${stage}.png`,
      Buffer.from(screen.data, "base64"),
    );
  };
  await call("Page.enable");
  await call("Runtime.enable");
  await call("Emulation.setDeviceMetricsOverride", {
    width: 1440,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await mkdir(recordingDir, {recursive: true});
  await call("Page.navigate", { url: base });
  await waitFor(() =>
    evaluate(
      "document.querySelector('select#question') && !document.querySelector('.new-episode button').disabled",
    ),
  );
  assert.match(await evaluate("document.body.innerText"), /RECORDED DEMO/);
  recording = true;
  captureLoop = (async () => {
    while (recording && recordedFrames.length < 1000) {
      try {
        const frame = await call("Page.captureScreenshot", {format:"jpeg", quality:80});
        const name = "frame-" + String(recordedFrames.length).padStart(5,"0") + ".jpg";
        await writeFile(join(recordingDir,name), Buffer.from(frame.data,"base64"));
        recordedFrames.push({name, ts: Date.now()});
      } catch (err) { console.warn("Screen capture retry", String(err)); }
      await new Promise(r => setTimeout(r, 200));
    }
  })();
  await new Promise(r=>setTimeout(r,2000));
  await evaluate("document.querySelector('.new-episode button').click()");
  await waitFor(() =>
    evaluate("Boolean(document.querySelector('#M3 .approval input'))"),
  );
  assert.match(
    await evaluate("document.querySelector('#M3').innerText"),
    /HUMAN APPROVAL GATE/,
  );
  assert.equal(
    await evaluate("document.querySelector('#M3 .approval button').disabled"),
    true,
  );
  assert.ok(
    await evaluate("document.querySelectorAll('#M2 .graph-node').length>0"),
  );
  await screenshot("M0");
  await screenshot("M1");
  await screenshot("M2");
  await waitFor(() =>
    evaluate(
      "Boolean(document.querySelector('#M3 .sanskrit')) && [...document.fonts].some(f=>f.family.includes('Tao Devanagari') && f.status==='loaded')",
    ),
  );
  assert.ok(
    await evaluate(
      "document.querySelector('#M3 .sanskrit').textContent.length > 0",
    ),
  );
  await screenshot("M3");
  await evaluate("document.querySelector('#M3 .approval input').click()");
  await waitFor(() =>
    evaluate("!document.querySelector('#M3 .approval button').disabled"),
  );
  await evaluate("document.querySelector('#M3 .approval button').click()");
  await waitFor(
    () => evaluate("Boolean(document.querySelector('#M7 video'))"),
    600000,
  );
  await waitFor(() =>
    evaluate(
      "Boolean(document.querySelector('#M5 .waveform') && document.querySelector('#M6 img'))",
    ),
  );
  assert.match(
    await evaluate("document.querySelector('#M7').innerText"),
    /PRIVATE REVIEW/,
  );
  assert.ok(
    await evaluate("document.querySelectorAll('.badge.done').length===8"),
  );
  await screenshot("M4");
  await screenshot("M5");
  await screenshot("M6");
  await waitFor(() =>
    evaluate("document.querySelector('#M7 video').readyState >= 1"),
  );
  await evaluate("document.querySelector('#M7 video').currentTime = 2");
  await waitFor(() =>
    evaluate(
      "!document.querySelector('#M7 video').seeking && document.querySelector('#M7 video').readyState >= 2",
    ),
  );
  await screenshot("M7");
  await new Promise(r=>setTimeout(r,2000));
  await stopRecording();
  // Responsive layout: narrow viewport still allows navigating the stage rail.
  await call("Emulation.setDeviceMetricsOverride", {
    width: 390,
    height: 844,
    deviceScaleFactor: 1,
    mobile: true,
  });
  assert.ok(
    await evaluate("document.documentElement.scrollWidth<=window.innerWidth+2"),
  );
  await evaluate("document.querySelectorAll('.rail-item')[6].click()");
  assert.ok(
    await evaluate(
      "document.querySelector('#M6 img').getAttribute('src').startsWith('/api/episodes/')",
    ),
  );
  console.log(
    "TAO BROWSER STUDIO VERIFIED",
    await evaluate("document.querySelector('#M7 video').getAttribute('src')"),
  );
} finally {
  if (recording) await stopRecording();
  ws?.close();
  chrome.kill();
  await new Promise((r) => setTimeout(r, 500));
  await rm(profile, { recursive: true, force: true, maxRetries: 3 });
}
