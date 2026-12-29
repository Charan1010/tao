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
  const postRequests = new Map();
  const extraHeaders = new Map();
  const headerReferer = (headers) => {
    for (const [key, value] of Object.entries(headers)) {
      if (key.toLowerCase() === "referer") return value;
    }
  };
  let seq = 0;
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (
      m.method === "Network.requestWillBeSent" &&
      m.params.request.method === "POST"
    ) {
      // Keep only test request metadata, never cookies or authorization.
      const { requestId, request } = m.params;
      postRequests.set(requestId, {
        path: new URL(request.url).pathname,
        referer: headerReferer(request.headers),
      });
    }
    if (m.method === "Network.requestWillBeSentExtraInfo") {
      const { requestId, headers } = m.params;
      const referer = headerReferer(headers);
      if (referer) extraHeaders.set(requestId, referer);
    }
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
    assert.equal(
      await evaluate("document.querySelector('.visible-stage').id"),
      stage,
      "Screenshot the active stage without interrupting Follow mode",
    );
    const screen = await call("Page.captureScreenshot", { format: "png" });
    await mkdir("runs/studio-screenshots", { recursive: true });
    await writeFile(
      `runs/studio-screenshots/${stage}.png`,
      Buffer.from(screen.data, "base64"),
    );
  };
  await call("Page.enable");
  await call("Network.enable");
  await call("Runtime.enable");
  await call("Emulation.setDeviceMetricsOverride", {
    width: 1440,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await call("Page.navigate", { url: base });
  await waitFor(() =>
    evaluate(
      "document.querySelector('select#question') && !document.querySelector('.new-episode button').disabled",
    ),
  );
  assert.match(await evaluate("document.body.innerText"), /RECORDED DEMO/);
  assert.match(await evaluate("document.title"), /Sūtradhāra/);
  assert.match(
    await evaluate("document.querySelector('.wordmark strong').textContent"),
    /SŪTRADHĀRA/,
  );

  assert.ok(await evaluate("Boolean(document.querySelector('.record-demo'))"));
  assert.ok(
    await evaluate(
      "Boolean(document.querySelector('.record-mic input[type=checkbox]'))",
    ),
  );
  assert.equal(
    await evaluate("document.querySelector('.record-mic input').checked"),
    false,
  );

  const verifyPostReferer = async (matchPath) => {
    const referer = await waitFor(() => {
      for (const [id, request] of postRequests) {
        if (matchPath(request.path)) {
          return extraHeaders.get(id) ?? request.referer;
        }
      }
    }, 10000);
    assert.equal(
      new URL(referer).origin,
      base,
      "Easy Auth requires same-origin Referer",
    );
  };
  await evaluate("document.querySelector('.new-episode button').click()");
  await verifyPostReferer((path) => path === "/api/episodes");
  await waitFor(() =>
    evaluate(
      "Boolean(document.querySelector('#M0.visible-stage .seed-reveal'))",
    ),
  );
  const plantedAt = Date.now();
  await waitFor(() =>
    evaluate(
      "document.querySelector('#M0.visible-stage .badge')?.textContent.includes('Presenting results')",
    ),
  );
  assert.equal(
    await evaluate("Boolean(document.querySelector('.next-stage-button'))"),
    false,
  );
  await waitFor(() =>
    evaluate("Boolean(document.querySelector('#M1.visible-stage'))"),
  );
  assert.ok(
    Date.now() - plantedAt >= 7000,
    "All four Seed credits remain visible before automatic Planner advance",
  );
  await waitFor(() =>
    evaluate("Boolean(document.querySelector('#M1 .planner-branches'))"),
  );
  await waitFor(() =>
    evaluate(
      "Boolean(document.querySelector('[data-service=GPT].illuminated'))",
    ),
  );
  assert.ok(await evaluate("!document.querySelector('.service-rail small')"));
  await waitFor(() =>
    evaluate(
      "Boolean(document.querySelector('#M1.visible-stage .plan-ready'))",
    ),
  );
  assert.match(
    await evaluate(
      "document.querySelector('#M1 .question-number').textContent",
    ),
    /Research Objective 1/,
  );
  await waitFor(() =>
    evaluate(
      "Boolean(document.querySelector('#M2.visible-stage .active-question'))",
    ),
  );
  assert.match(
    await evaluate(
      "document.querySelector('#M2 .research-tab span').textContent",
    ),
    /Research Objective 1/,
  );
  assert.ok(
    await evaluate(
      "Boolean(document.querySelector('#M2 .active-question + .activity-scene'))",
    ),
  );

  await waitFor(() =>
    evaluate(
      "document.querySelectorAll('#M2.visible-stage .graph-node').length>0",
    ),
  );
  assert.ok(
    await evaluate(`(() => {
    const a = document.querySelector('#M2 .verse-discoveries');
    const b = document.querySelector('#M2 .entity-discoveries');
    if (!a || !b) return false;
    return a.getBoundingClientRect().bottom <= b.getBoundingClientRect().top + 1;
  })()`),
    "Research evidence and entity cards do not overlap",
  );
  await screenshot("M2");
  assert.equal(
    await evaluate("document.querySelectorAll('.visible-stage').length"),
    1,
  );
  assert.equal(
    await evaluate("getComputedStyle(document.querySelector('#M0')).display"),
    "none",
  );
  await waitFor(() =>
    evaluate(
      "Boolean(document.querySelector('#M3.visible-stage .approval input'))",
    ),
  );
  assert.equal(
    await evaluate("document.querySelectorAll('.visible-stage').length"),
    1,
  );
  assert.match(
    await evaluate("document.querySelector('#M3').innerText"),
    /HUMAN APPROVAL GATE/,
  );
  assert.equal(
    await evaluate("document.querySelector('#M3 .approval button').disabled"),
    true,
  );
  assert.equal(
    await evaluate("Boolean(document.querySelector('#M3 .next-stage-button'))"),
    false,
    "No skip before script approval",
  );

  assert.match(
    await evaluate("document.querySelector('#M0 h2').textContent"),
    /Seed/,
  );
  assert.match(
    await evaluate("document.querySelector('#M1 h2').textContent"),
    /Planner/,
  );
  await waitFor(() =>
    evaluate("document.querySelectorAll('#M1 .question-card').length > 0"),
  );
  assert.equal(
    await evaluate("document.querySelector('#M1 .badge').textContent.trim()"),
    "complete",
  );
  assert.ok(
    await evaluate("document.querySelector('#M2 .research-index') !== null"),
  );
  assert.equal(
    await evaluate("document.querySelectorAll('#M1 pre.json').length"),
    0,
  );
  assert.ok(
    await evaluate("document.querySelectorAll('#M2 .graph-node').length>0"),
  );
  await waitFor(() =>
    evaluate(
      "Boolean(document.querySelector('#M3.visible-stage .scene-focus .sanskrit')) && [...document.fonts].some(f=>f.family.includes('Tao Devanagari') && f.status==='loaded')",
    ),
  );
  assert.ok(
    await evaluate(
      "document.querySelector('#M3 .sanskrit').textContent.length > 0",
    ),
  );
  await screenshot("M3");
  // The actual script scenes must be presented in order, not one static quote.
  await waitFor(() =>
    evaluate("document.querySelectorAll('#M3 .scene-track button').length > 1"),
  );
  await waitFor(() =>
    evaluate(
      "document.querySelector('#M3 .scene-track .current-shot')?.textContent !== 'Scene 1'",
    ),
  );
  await evaluate("document.querySelector('#M3 .approval input').click()");
  await waitFor(() =>
    evaluate("!document.querySelector('#M3 .approval button').disabled"),
  );
  await evaluate("document.querySelector('#M3 .approval button').click()");
  await verifyPostReferer((path) => path.endsWith("/approve"));
  await waitFor(
    () =>
      evaluate(
        "Boolean(document.querySelector('#M4.visible-stage .storyboard-scene'))",
      ),
    600000,
  );
  assert.equal(
    await evaluate("document.querySelectorAll('#M4 .shot-thumbnail').length"),
    0,
  );
  await waitFor(() =>
    evaluate(
      "document.querySelector('#M4 .scene-track .current-shot')?.textContent !== 'Shot 1'",
    ),
  );
  assert.ok(
    await evaluate(
      "document.querySelector('#M4 .shot-parameters').children.length > 1",
    ),
  );
  await waitFor(
    () =>
      evaluate(
        "Boolean(document.querySelector('#M5.visible-stage .waveform'))",
      ),
    600000,
  );
  await screenshot("M5");
  await waitFor(
    () => evaluate("Boolean(document.querySelector('#M6.visible-stage img'))"),
    600000,
  );
  // Moving activity titles must stay wholly inside the production backdrop.
  const titleInsideActivity = (stage) =>
    evaluate(`(() => {
    const panel = document.querySelector('#' + ${JSON.stringify(stage)} + ' .production-focus');
    const title = panel?.querySelector('.cinema-credit p');
    if (!panel || !title) return false;
    const outer = panel.getBoundingClientRect(), inner = title.getBoundingClientRect();
    return inner.top >= outer.top - 1 && inner.bottom <= outer.bottom + 1 &&
      inner.left >= outer.left - 1 && inner.right <= outer.right + 1;
  })()`);
  await waitFor(() => titleInsideActivity("M6"));
  await screenshot("M6");
  await waitFor(
    () =>
      evaluate("Boolean(document.querySelector('#M7.visible-stage video'))"),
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
  assert.equal(
    await evaluate(
      "getComputedStyle(document.querySelector('#M6 .image-sequence')).display",
    ),
    "flex",
    "Image generation uses a horizontal filmstrip",
  );
  assert.match(
    await evaluate("document.querySelector('.rail-approval').innerText"),
    /Approved/,
  );
  assert.ok(
    await evaluate("document.querySelector('#M7 .reel-screen video') !== null"),
  );
  assert.ok(
    await evaluate(
      "Boolean(document.querySelector('#M7 audio[src*=still-water-loop]'))",
    ),
  );
  assert.match(
    await evaluate("document.querySelector('#M7 .music-toggle').textContent"),
    /Still Water/,
  );

  await waitFor(() =>
    evaluate("document.querySelectorAll('.badge.done').length===8"),
  );
  await waitFor(() =>
    evaluate("document.querySelector('#M7 video').readyState >= 1"),
  );
  await evaluate("document.querySelector('#M7 video').currentTime = 2");
  await waitFor(() =>
    evaluate(
      "!document.querySelector('#M7 video').seeking && document.querySelector('#M7 video').readyState >= 2",
    ),
  );
  try {
    await waitFor(() => titleInsideActivity("M7"));
  } catch (error) {
    console.log(
      "M7 activity geometry",
      await evaluate(`JSON.stringify((() => {
      const panel = document.querySelector('#M7 .production-focus');
      const title = panel?.querySelector('.cinema-credit p');
      return { panel: panel?.getBoundingClientRect().toJSON(), title: title?.getBoundingClientRect().toJSON(), active: document.querySelector('.visible-stage')?.id };
    })())`),
    );
    throw error;
  }
  await screenshot("M7");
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
  // Starting a new draft while the previous completed episode is still displayed
  // must not navigate to that previous episode's M7.
  const oldId = await evaluate(
    "document.querySelector('#M7').dataset.episodeId",
  );
  // Start a saved completed episode from the Replay picker, reusing the exact original.
  const postCount = [...postRequests.values()].filter(
    (r) => r.path === "/api/episodes",
  ).length;
  await evaluate(`(() => {
    const picker = document.querySelector('#question');
    picker.value = 'saved:' + ${JSON.stringify(oldId)};
    picker.dispatchEvent(new Event('change', {bubbles:true}));
  })()`);
  await waitFor(() =>
    evaluate(
      "document.querySelector('.new-episode button').textContent.includes('Start saved Replay')",
    ),
  );
  await evaluate("document.querySelector('.new-episode button').click()");
  await waitFor(() =>
    evaluate(
      `document.querySelector('#M0.visible-stage')?.dataset.episodeId === ${JSON.stringify(oldId)}`,
    ),
  );
  assert.equal(
    [...postRequests.values()].filter((r) => r.path === "/api/episodes").length,
    postCount,
  );
  assert.match(
    await evaluate("document.querySelector('.header-right .mode').textContent"),
    /SAVED REPLAY/,
  );
  // A saved output still has an active presentation; it must not advance
  // or show Complete while paused. Resume then advances automatically.
  await waitFor(() =>
    evaluate(
      "document.querySelector('#M0.visible-stage .badge')?.textContent.includes('Presenting results')",
    ),
  );
  assert.equal(
    await evaluate("Boolean(document.querySelector('.next-stage-button'))"),
    false,
  );
  await evaluate(
    "document.querySelector('[aria-label=\"Pause walkthrough\"]').click()",
  );
  await new Promise((resolve) => setTimeout(resolve, 9000));
  assert.ok(
    await evaluate(
      "Boolean(document.querySelector('#M0.visible-stage .badge.active'))",
    ),
  );
  await evaluate(
    "document.querySelector('[aria-label=\"Resume walkthrough\"]').click()",
  );
  await waitFor(() =>
    evaluate("Boolean(document.querySelector('#M1.visible-stage'))"),
  );
  assert.equal(
    [...postRequests.values()].filter((r) => r.path === "/api/episodes").length,
    postCount,
  );

  // A new built-in draft still reserves a new episode, never stale completed progress.
  await evaluate(`(() => {
    const picker = document.querySelector('#question');
    picker.value = picker.querySelector('optgroup:first-child option').value;
    picker.dispatchEvent(new Event('change', {bubbles:true}));
  })()`);
  await waitFor(() =>
    evaluate(
      "document.querySelector('.new-episode button').textContent.includes('Start draft')",
    ),
  );

  await evaluate("document.querySelector('.new-episode button').click()");
  const newId = await waitFor(async () => {
    const id = await evaluate(
      "document.querySelector('#M0.visible-stage')?.dataset.episodeId || null",
    );
    return id && id !== oldId ? id : null;
  });
  assert.notEqual(newId, oldId);
  const stage = await evaluate("document.querySelector('.visible-stage').id");
  assert.equal(stage, "M0");
} finally {
  ws?.close();
  chrome.kill();
  await new Promise((r) => setTimeout(r, 500));
  await rm(profile, { recursive: true, force: true, maxRetries: 3 });
}
