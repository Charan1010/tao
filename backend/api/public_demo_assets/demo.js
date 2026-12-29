"use strict";
const $ = (id) => document.getElementById(id);
const names = ["Seed", "Planner", "Researcher", "Scriptwriter", "Storyboard", "Narration", "Images", "Finished reel"];
let selected = "", record = null, current = 0;
function element(tag, text) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  return node;
}
function media(role) {
  return "/public-demo/media?" + new URLSearchParams({sample: selected, role});
}
function list(container, rows) {
  const ul = element("ul");
  for (const row of rows) ul.append(element("li", row));
  container.append(ul);
}
function show(number) {
  current = number;
  const stage = $("stage"); stage.replaceChildren(element("h2", names[number]));
  const explain = [
    "The original question that began this recorded example.",
    "The planner created these research objectives.",
    "The original research found evidence at the following source locations. These are recorded references, not new lookups.",
    "An excerpt of the approved narrative scenes.",
    "The storyboard translated the script into planned shots.",
    "Listen to the original pre-generated narration.",
    "Selected images from the original visual stage.",
    "Watch the previously rendered result. No new render is performed."
  ];
  stage.append(element("p", explain[number]));
  if (number === 0) stage.append(element("h3", record.question));
  if (number === 1) list(stage, record.objectives);
  if (number === 2) list(stage, record.sources.map((row) => row.work + " · " + row.locus));
  if (number === 3) {
    for (const scene of record.scenes) {
      stage.append(element("h3", scene.purpose || "Scene"), element("p", scene.narration));
    }
  }
  if (number === 4) stage.append(element("h3", record.shot_count + " recorded shots"));
  if (number === 5 || number === 7) {
    const player = element(number === 5 ? "audio" : "video");
    player.controls = true; player.preload = "metadata";
    player.src = media(number === 5 ? "narration" : "reel"); stage.append(player);
  }
  if (number === 6) {
    const gallery = element("div"); gallery.className = "gallery";
    for (const role of record.images) {
      const img = element("img"); img.src = media(role); img.alt = "Recorded selected visual"; gallery.append(img);
    }
    stage.append(gallery);
  }
  $("stages").replaceChildren(...names.map((name, index) => {
    const button = element("button", name);
    button.setAttribute("aria-current", index === number ? "step" : "false");
    button.addEventListener("click", () => show(index)); return button;
  }));
  $("previous").disabled = number === 0;
  $("next").disabled = number === names.length - 1;
}
async function get(url) {
  const response = await fetch(url, {credentials:"omit", cache:"no-store"});
  if (!response.ok) throw new Error("Public demo unavailable");
  return response.json();
}
async function init() {
  const config = await get("/public-demo/config");
  if (config.mode !== "public-demo" || !config.read_only) throw new Error("Invalid demo configuration");
  for (const sample of config.samples) {
    const option = element("option", sample.question); option.value = sample.id; $("sample").append(option);
  }
  $("sample").disabled = false; $("start").disabled = false;
}
$("start").addEventListener("click", async () => {
  $("start").disabled = true; $("error").textContent = ""; $("walkthrough").hidden = true;
  try {
    selected = $("sample").value;
    record = await get("/public-demo/data?" + new URLSearchParams({sample: selected}));
    $("walkthrough").hidden = false; show(0);
  } catch { $("error").textContent = "Recorded example is unavailable."; }
  finally { $("start").disabled = false; }
});
$("previous").addEventListener("click", () => show(Math.max(0, current - 1)));
$("next").addEventListener("click", () => show(Math.min(names.length - 1, current + 1)));
init().catch(() => { $("error").textContent = "Recorded examples are unavailable."; });
