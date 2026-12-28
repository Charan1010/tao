import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import "./studio.css";

type StageId = "M0" | "M1" | "M2" | "M3" | "M4" | "M5" | "M6" | "M7";
type Artifact = {
  role: string;
  sha256: string;
  size_bytes: number;
  content_type: string;
  url: string;
};
type Stage = {
  id: StageId;
  status: string;
  warnings: string[];
  artifacts: Artifact[];
};
type EpisodeSummary = {
  episode_id: string;
  revision: number;
  question: string;
  mode: string;
  status: string;
  next_stage: StageId | null;
  active_run_id: string;
  updated_at: string;
};
type Episode = EpisodeSummary & {
  stages: Stage[];
  input: {
    target_seconds: number;
    visual_style: number;
    preview_scale: number;
  };
  run: { mode: string; phase: string; run_id: string };
  approval: { revision: number; script_sha256: string } | null;
  approved: boolean;
  safe_error: string | null;
  publication: string;
};
type GraphNode = { id: string; label: string; kind: string };
type Edge = {
  source: string;
  target: string;
  predicate: string;
  locus: string | null;
  directed: boolean;
};
type Event = {
  sequence: number;
  stage: StageId;
  kind: string;
  recorded_at: string;
  run_id: string;
  payload: {
    nodes?: GraphNode[];
    edges?: Edge[];
    receipt_id?: string;
    tool?: string;
    error?: boolean;
    locus?: string;
    voice?: string;
    asset_id?: string;
    synthetic?: boolean;
  };
};
type Config = {
  mode: "demo" | "live";
  demo_questions: string[];
  max_duration_seconds: number;
  private_review_only: boolean;
};
type Doc = Record<string, unknown>;

const STAGES: {
  id: StageId;
  name: string;
  verb: string;
  description: string;
  input: string;
  output: string;
}[] = [
  {
    id: "M0",
    name: "Intention",
    verb: "Begin",
    description: "One question becomes an episode with its own identity.",
    input: "Question and creative settings",
    output: "Reserved episode",
  },
  {
    id: "M1",
    name: "Source atlas",
    verb: "Discover",
    description: "Load the available source catalog and tool capabilities.",
    input: "Episode question",
    output: "Source catalog",
  },
  {
    id: "M2",
    name: "Research",
    verb: "Connect",
    description: "Follow actual graph connections and retrieve cited verses.",
    input: "Catalog and question",
    output: "Verified evidence",
  },
  {
    id: "M3",
    name: "Script",
    verb: "Interpret",
    description: "Build a grounded narrative. Your approval is required.",
    input: "Research evidence",
    output: "Reviewable script",
  },
  {
    id: "M4",
    name: "Storyboard",
    verb: "Compose",
    description: "Translate the approved script into planned visual shots.",
    input: "Approved script",
    output: "Shot plan",
  },
  {
    id: "M5",
    name: "Narration",
    verb: "Voice",
    description: "Speak the narration and measure its real timing.",
    input: "Script and storyboard",
    output: "Measured audio",
  },
  {
    id: "M6",
    name: "Imagery",
    verb: "Imagine",
    description: "Generate and select imagery for each measured scene.",
    input: "Storyboard and measured timings",
    output: "Selected images",
  },
  {
    id: "M7",
    name: "Final reel",
    verb: "Render",
    description: "Combine the actual images, timing, text and speech.",
    input: "Audio and selected images",
    output: "Private review film",
  },
];
const pretty = (s: unknown) => (typeof s === "string" ? s : String(s ?? ""));
const arr = (v: unknown): Doc[] =>
  Array.isArray(v) ? v.filter((x) => typeof x === "object" && x !== null) : [];
const obj = (v: unknown): Doc =>
  v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Doc) : {};
const num = (v: unknown) => (typeof v === "number" ? v : 0);
const secs = (n: unknown) => (typeof n === "number" ? n.toFixed(1) + "s" : "—");
const formatTime = (s: string) =>
  new Date(s).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
const statusClass = (s: string) =>
  s === "complete"
    ? "done"
    : ["starting", "running", "awaiting_approval"].includes(s)
      ? "active"
      : s === "failed" || s === "needs_review"
        ? "problem"
        : "pending";
function getArt(s: Stage, role: string) {
  return s.artifacts.find((a) => a.role === role);
}
async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    ...init,
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(
      typeof error.detail === "string"
        ? error.detail
        : `Request failed (${response.status})`,
    );
  }
  return response.json() as Promise<T>;
}
function useArtifact(artifact: Artifact | undefined) {
  const [state, set] = useState<{ hash: string; doc: unknown; error?: string }>(
    { hash: "", doc: null },
  );
  useEffect(() => {
    if (!artifact) return;
    const controller = new AbortController();
    const url = artifact.url;
    const hash = artifact.sha256;
    fetch(url, { credentials: "same-origin", signal: controller.signal })
      .then((r) => {
        if (!r.ok) throw Error("Artifact is unavailable");
        return artifact.content_type === "application/json"
          ? r.json()
          : r.text();
      })
      .then((doc) => set({ hash, doc }))
      .catch((e) => {
        if (!controller.signal.aborted)
          set({ hash, doc: null, error: e.message });
      });
    return () => controller.abort();
  }, [artifact?.url, artifact?.sha256]);
  return artifact && state.hash === artifact.sha256
    ? state
    : { doc: null, hash: "", error: undefined };
}
function Glyph({ id }: { id: StageId }) {
  return (
    <svg viewBox="0 0 32 32" fill="none" aria-hidden="true">
      <circle cx="16" cy="16" r="13" stroke="currentColor" opacity=".35" />
      {id === "M2" ? (
        <>
          <path d="M8 12L16 7 24 14 18 25 8 12" stroke="currentColor" />
          {[
            [8, 12],
            [16, 7],
            [24, 14],
            [18, 25],
          ].map(([x, y], i) => (
            <circle key={i} cx={x} cy={y} r="2.5" fill="currentColor" />
          ))}
        </>
      ) : id === "M5" ? (
        <path
          d="M5 16h3l2-7 4 16 4-18 4 13 2-4h3"
          stroke="currentColor"
          strokeWidth="1.6"
        />
      ) : id === "M7" ? (
        <path d="M12 9l12 7-12 7z" fill="currentColor" />
      ) : (
        <>
          <path
            d="M9 12h14M9 16h10M9 20h14"
            stroke="currentColor"
            strokeLinecap="round"
          />
          <circle cx="9" cy="8" r="1" fill="currentColor" />
        </>
      )}
    </svg>
  );
}
function Badge({ status }: { status: string }) {
  return (
    <span className={"badge " + statusClass(status)}>
      <i />
      {status.replaceAll("_", " ")}
    </span>
  );
}
function Empty({ stage }: { stage: Stage }) {
  return (
    <div className="empty">
      <Glyph id={stage.id} />
      <h3>
        {stage.status === "pending"
          ? "Waiting for upstream stage"
          : stage.status === "failed"
            ? "Stage stopped"
            : stage.status === "needs_review"
              ? "Needs your review"
              : "Working on this stage"}
      </h3>
      <p>
        {stage.status === "pending"
          ? "Its actual result will appear here once available."
          : "The status and activity below reflect the persisted pipeline state."}
      </p>
    </div>
  );
}
function RawArtifacts({ stage }: { stage: Stage }) {
  return stage.artifacts.length > 0 ? (
    <details className="artifacts">
      <summary>
        Inspect committed artifacts <span>{stage.artifacts.length}</span>
      </summary>
      {stage.artifacts.map((a) => (
        <a key={a.role} href={a.url} target="_blank" rel="noreferrer">
          <span>{pretty(a.role)}</span>
          <small>{(a.size_bytes / 1024).toFixed(1)} KB ↗</small>
        </a>
      ))}
    </details>
  ) : null;
}
function Graph({ events }: { events: Event[] }) {
  const { nodes, edges } = useMemo(() => {
    const n = new Map<string, GraphNode>();
    const e = new Map<string, Edge>();
    events.forEach((ev) => {
      ev.payload.nodes?.forEach((x) => n.set(x.id, x));
      ev.payload.edges?.forEach((x) => e.set(JSON.stringify(x), x));
    });
    return { nodes: [...n.values()], edges: [...e.values()] };
  }, [events]);
  const [selected, setSelected] = useState<string | null>(null);
  const last = events.filter((e) => e.kind === "source_receipt").at(-1);
  const chosen = nodes.find((n) => n.id === selected);
  const visible = chosen
      ? [chosen, ...nodes.filter((n) => n.id !== chosen.id).slice(-13)]
      : nodes.slice(-14),
    center = visible[0];
  const rest = visible.filter((n) => n.id !== center?.id);
  const layout = new Map<string, [number, number]>();
  if (center) layout.set(center.id, [210, 150]);
  rest.forEach((n, i) => {
    const a = (2 * Math.PI * i) / Math.max(rest.length, 1) - Math.PI / 2;
    layout.set(n.id, [210 + 152 * Math.cos(a), 150 + 102 * Math.sin(a)]);
  });
  const detailed = edges.filter(
    (e) => e.source === selected || e.target === selected,
  );
  return (
    <div className="graph-box">
      <div className="eyebrow">VIŚVARŪPA · RETURNED GRAPH DATA</div>
      {nodes.length ? (
        <>
          <svg
            className="graph"
            viewBox="0 0 420 300"
            role="img"
            aria-label="Graph of nodes returned by source tools"
          >
            <defs>
              <marker
                id="arrow"
                markerWidth="6"
                markerHeight="6"
                refX="4"
                refY="3"
                orient="auto"
              >
                <path d="M0 0L6 3 0 6" fill="#c6a976" />
              </marker>
            </defs>
            {edges.map((e, i) => {
              const a = layout.get(e.source),
                b = layout.get(e.target);
              if (!a || !b || e.source === e.target) return null;
              const dx = b[0] - a[0],
                dy = b[1] - a[1],
                dist = Math.hypot(dx, dy) || 1;
              return (
                <line
                  key={i}
                  x1={a[0] + (dx / dist) * 11}
                  y1={a[1] + (dy / dist) * 11}
                  x2={b[0] - (dx / dist) * 13}
                  y2={b[1] - (dy / dist) * 13}
                  markerEnd={e.directed ? "url(#arrow)" : undefined}
                  className="graph-edge"
                />
              );
            })}
            {visible.map((n) => {
              const p = layout.get(n.id)!;
              return (
                <g
                  key={n.id}
                  role="button"
                  tabIndex={0}
                  aria-label={n.label}
                  onClick={() => setSelected(n.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") setSelected(n.id);
                  }}
                >
                  <circle
                    cx={p[0]}
                    cy={p[1]}
                    r={n.id === center?.id ? 14 : 7}
                    className={n.kind === "verse" ? "verse-node" : "graph-node"}
                  />
                  <text x={p[0]} y={p[1] + 25} textAnchor="middle">
                    {n.label.slice(0, 18)}
                  </text>
                </g>
              );
            })}
          </svg>
          <div className="graph-count">
            <span>{nodes.length} returned nodes</span>
            <span>{edges.length} returned links</span>
          </div>
          {nodes.length > 14 && (
            <small>
              Showing a window of 14 nodes. Select a returned node below.
            </small>
          )}
          <div className="node-list">
            {nodes.map((n) => (
              <button
                className={selected === n.id ? "selected" : ""}
                onClick={() => setSelected(n.id)}
                key={n.id}
              >
                {n.label}
              </button>
            ))}
          </div>
          {selected && (
            <div className="edges">
              {detailed.map((e, i) => (
                <p key={i}>
                  {nodes.find((n) => n.id === e.source)?.label}{" "}
                  <b>{pretty(e.predicate)}</b>{" "}
                  {nodes.find((n) => n.id === e.target)?.label}{" "}
                  <small>{e.locus}</small>
                </p>
              ))}
            </div>
          )}
        </>
      ) : (
        <p className="muted">
          Returned nodes and links appear here as source receipts are saved. No
          fabricated graph activity.
        </p>
      )}
      {last && (
        <p className="fine">
          Latest receipt: {last.payload.receipt_id} ·{" "}
          {pretty(last.payload.tool)} ·{" "}
          {last.payload.error ? "tool error" : "retrieved"} ·{" "}
          {formatTime(last.recorded_at)}
        </p>
      )}
      <p className="fine">
        Returned graph links are distinct from verified quotations. Source:
        Viśvarūpa, graph data CC BY 4.0.
      </p>
    </div>
  );
}
function VerifiedVerse({ quote }: { quote: Doc }) {
  return (
    <div className="verse-text">
      {quote.locus != null && (
        <div className="eyebrow">{pretty(quote.locus)}</div>
      )}
      {typeof quote.original_text === "string" && (
        <p lang="sa" className="sanskrit">
          {quote.original_text}
        </p>
      )}
      {typeof quote.original_text_iast === "string" && (
        <p className="transliteration">{quote.original_text_iast}</p>
      )}
      {typeof (quote.english_excerpt ?? quote.english_translation) ===
        "string" && (
        <p className="translation">
          {pretty(quote.english_excerpt ?? quote.english_translation)}
        </p>
      )}
      <details>
        <summary>Source and verified quotation metadata</summary>
        <JsonValue value={quote} />
      </details>
    </div>
  );
}
function Script({
  stage,
  episode,
  onApprove,
  busy,
}: {
  stage: Stage;
  episode: Episode;
  onApprove: () => void;
  busy: boolean;
}) {
  const a = getArt(stage, "script");
  const { doc, error } = useArtifact(a);
  const d = obj(doc);
  const [ack, setAck] = useState(false);
  useEffect(() => setAck(false), [a?.sha256]);
  if (error) return <p role="alert">{error}</p>;
  if (!doc)
    return a ? (
      <p className="muted">Loading exact script…</p>
    ) : (
      <Empty stage={stage} />
    );
  return (
    <div className="script">
      <h3>{pretty(d.title)}</h3>
      <p className="through">{pretty(d.through_line)}</p>
      {arr(d.story_beats).map((beat, i) => (
        <article className="beat" key={i}>
          <div className="eyebrow">
            {pretty(beat.beat_id)} · {pretty(beat.function)} · estimated{" "}
            {secs(beat.estimated_seconds)}
          </div>
          <p>{pretty(beat.narration)}</p>
          {Boolean(beat.quote_reveal) && (
            <div className="quote">
              <span>VERIFIED VERSE REVEAL</span>
              <VerifiedVerse
                quote={obj(beat.hydrated_quote ?? beat.quote_reveal)}
              />
            </div>
          )}
        </article>
      ))}
      {episode.approval && a?.sha256 === episode.approval.script_sha256 ? (
        <div className="approval">
          <div className="eyebrow">HUMAN APPROVAL GATE</div>
          <p>
            Approve this exact script revision to start the second job (M4–M7).{" "}
            {episode.mode === "live"
              ? "This authorizes paid generation."
              : "This is a free recorded replay."}
          </p>
          <label>
            <input
              type="checkbox"
              checked={ack}
              onChange={(e) => setAck(e.target.checked)}
            />{" "}
            I reviewed this script
            {episode.mode === "live" ? " and authorize paid production" : ""}.
          </label>
          <button
            className="primary"
            disabled={!ack || busy}
            onClick={onApprove}
          >
            {busy ? "Starting…" : "Approve & produce →"}
          </button>
        </div>
      ) : episode.approved ? (
        <p className="approved">
          ✓ Exact script approved. Production handoff recorded.
        </p>
      ) : null}
    </div>
  );
}
function JsonValue({ value }: { value: unknown }) {
  if (value === null || value === undefined) return null;
  if (typeof value === "object")
    return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
  return <p>{String(value)}</p>;
}
function Catalog({ stage }: { stage: Stage }) {
  const { doc, error } = useArtifact(getArt(stage, "catalog"));
  const d = obj(doc);
  return error ? (
    <p role="alert">{error}</p>
  ) : doc ? (
    <div className="panel-detail">
      <h3>Connected source catalog</h3>
      <JsonValue value={d.overview ?? d} />
    </div>
  ) : (
    <Empty stage={stage} />
  );
}
function Research({ stage, events }: { stage: Stage; events: Event[] }) {
  const { doc } = useArtifact(getArt(stage, "evidence"));
  const d = obj(doc);
  return (
    <>
      <Graph events={events} />
      {doc && (
        <details className="artifacts">
          <summary>Verified evidence handoff</summary>
          <JsonValue value={d.scriptwriter_handoff ?? d} />
        </details>
      )}
    </>
  );
}
function Storyboard({ stage }: { stage: Stage }) {
  const { doc, error } = useArtifact(getArt(stage, "storyboard"));
  const d = obj(doc);
  if (error) return <p role="alert">{error}</p>;
  return doc ? (
    <div className="storyboard">
      {arr(d.shots).map((s, i) => {
        const timing = obj(s.timing_estimate);
        return (
          <article className="shot" key={i}>
            <span className="index">{String(i + 1).padStart(2, "0")}</span>
            <div>
              <div className="eyebrow">
                {pretty(s.shot_id)} ·{" "}
                {pretty(s.visual_role ?? s.media_type ?? "scene")}
              </div>
              <h3>{pretty(s.framing ?? s.purpose ?? s.shot_id)}</h3>
              <p>{pretty(s.narration_text_exact ?? s.narration ?? "")}</p>
              <small>
                Planned {secs(timing.relative_start_seconds)} –{" "}
                {secs(timing.relative_end_seconds)} ·{" "}
                {pretty(s.motion).replaceAll("_", " ")} →{" "}
                {pretty(s.transition).replaceAll("_", " ")}
              </small>
              <details>
                <summary>Shot directions</summary>
                <JsonValue value={s} />
              </details>
            </div>
          </article>
        );
      })}
    </div>
  ) : (
    <Empty stage={stage} />
  );
}
function AudioStage({ stage, events }: { stage: Stage; events: Event[] }) {
  const media = getArt(stage, "narration_master");
  const { doc } = useArtifact(getArt(stage, "waveform"));
  const { doc: timeline } = useArtifact(getArt(stage, "measured_timeline"));
  const w = obj(doc),
    t = obj(timeline),
    audio = obj(t.audio),
    peaks = Array.isArray(w.peaks) ? (w.peaks as number[]) : [];
  const [position, setPosition] = useState(0);
  const duration = num(w.duration_seconds ?? audio.duration_seconds);
  return media ? (
    <div className="audio-panel">
      <div className="eyebrow">MEASURED NARRATION · {secs(duration)}</div>
      {peaks.length > 0 && (
        <svg
          viewBox="0 0 540 100"
          className="waveform"
          role="img"
          aria-label="Waveform of actual audio"
        >
          {peaks.map((p, i) => (
            <line
              key={i}
              x1={(i * 540) / peaks.length}
              x2={(i * 540) / peaks.length}
              y1={50 - Math.max(1, p * 48)}
              y2={50 + Math.max(1, p * 48)}
              className={
                i / peaks.length < position / Math.max(duration, 1)
                  ? "played"
                  : "unplayed"
              }
            />
          ))}
        </svg>
      )}
      <audio
        controls
        src={media.url}
        onTimeUpdate={(e) => setPosition(e.currentTarget.currentTime)}
        preload="metadata"
      />
      {t.synthetic === true && (
        <p className="fine">
          Recorded demo: synthetic silent narration, not live speech.
        </p>
      )}
      <div className="timing-list">
        {arr(t.shots).map((shot, i) => (
          <div key={i}>
            <span>{pretty(shot.shot_id)}</span>
            <small>
              {secs(
                typeof shot.start_sample === "number" &&
                  num(audio.sample_rate_hz) > 0
                  ? shot.start_sample / num(audio.sample_rate_hz)
                  : shot.start_seconds,
              )}{" "}
              –{" "}
              {secs(
                typeof shot.end_sample === "number" &&
                  num(audio.sample_rate_hz) > 0
                  ? shot.end_sample / num(audio.sample_rate_hz)
                  : shot.end_seconds,
              )}
            </small>
          </div>
        ))}
      </div>
    </div>
  ) : (
    <>
      <Empty stage={stage} />
      {events
        .filter((e) => e.kind === "speech_generated")
        .map((e) => (
          <p className="event" key={e.sequence}>
            Synthesis returned · {e.payload.voice}
          </p>
        ))}
    </>
  );
}
function Images({ stage, events }: { stage: Stage; events: Event[] }) {
  const { doc } = useArtifact(getArt(stage, "shot_manifest"));
  const d = obj(doc);
  const shots = arr(d.shots);
  const assets = stage.artifacts.filter(
    (a) => a.content_type.startsWith("image/") && a.role.startsWith("asset_"),
  );
  const sequence: { shot: Doc; asset: Artifact | undefined }[] = shots.length
    ? shots.map((s) => ({
        shot: s,
        asset: assets.find((a) => a.role === "asset_" + s.asset_id),
      }))
    : assets.map((asset) => ({ shot: { shot_id: asset.role }, asset }));
  return assets.length || shots.length ? (
    <div className="image-sequence">
      {sequence.map(({ shot, asset }, i) => (
        <article key={i}>
          {asset ? (
            <img
              src={asset.url}
              alt={pretty(shot.shot_id ?? asset.role)}
              loading="lazy"
            />
          ) : (
            <div className="verse-card">
              Verse card
              <br />
              <span>Rendered at M7</span>
            </div>
          )}
          <div>
            <div className="eyebrow">
              SHOT {String(i + 1).padStart(2, "0")} · {pretty(shot.shot_id)}
            </div>
            <p>
              {pretty(
                shot.framing ??
                  shot.purpose ??
                  shot.asset_id ??
                  "Programmatic verse card",
              )}
            </p>
            <small>
              {pretty(shot.camera_motion ?? shot.motion ?? "").replaceAll(
                "_",
                " ",
              )}{" "}
              · {pretty(shot.transition ?? "").replaceAll("_", " ")}
            </small>
            <details>
              <summary>Scene metadata</summary>
              <JsonValue value={shot} />
            </details>
          </div>
        </article>
      ))}
    </div>
  ) : (
    <>
      <Empty stage={stage} />
      {events
        .filter((e) => e.kind === "image_candidate")
        .map((e) => (
          <p className="event" key={e.sequence}>
            Candidate returned · {e.payload.asset_id} (selection pending)
          </p>
        ))}
    </>
  );
}
function Final({ stage, episode }: { stage: Stage; episode: Episode }) {
  const video = getArt(stage, "video");
  const { doc } = useArtifact(getArt(stage, "render_report"));
  const report = obj(doc);
  return video ? (
    <div className="final">
      <video controls playsInline preload="metadata" src={video.url} />
      <div className="final-meta">
        <span className="eyebrow">
          PRIVATE REVIEW ·{" "}
          {episode.mode === "demo" ? "RECORDED DEMO" : "LIVE GENERATION"}
        </span>
        <h3>From question to film.</h3>
        <p>
          {secs(report.duration_seconds)} · {pretty(report.frames)} rendered
          frames
        </p>
        <a className="secondary" href={video.url} download>
          Download reel ↓
        </a>
        <p className="fine">
          Publication blocked until review.{" "}
          {episode.mode === "demo" ? "Demo film contains synthetic media." : ""}
        </p>
      </div>
    </div>
  ) : (
    <Empty stage={stage} />
  );
}
function StagePanel({
  stage,
  episode,
  events,
  approve,
  busy,
}: {
  stage: Stage;
  episode: Episode;
  events: Event[];
  approve: () => void;
  busy: boolean;
}) {
  const meta = STAGES.find((s) => s.id === stage.id)!;
  const local = events.filter((e) => e.stage === stage.id);
  return (
    <section className="stage-panel" id={stage.id} data-stage={stage.id}>
      <div className="stage-head">
        <div className="stage-mark">
          <Glyph id={stage.id} />
          <span>{stage.id} / 07</span>
        </div>
        <Badge status={stage.status} />
      </div>
      <div className="eyebrow">{meta.verb.toUpperCase()}</div>
      <h2>{meta.name}</h2>
      <p className="stage-description">{meta.description}</p>
      <div className="handoff">
        <div>
          <small>INPUT</small>
          {meta.input}
        </div>
        <b>→</b>
        <div>
          <small>OUTPUT</small>
          {meta.output}
        </div>
      </div>
      <div className="stage-content">
        {stage.id === "M0" ? (
          <div className="intention">
            <div className="eyebrow">YOUR QUESTION</div>
            <h3>{episode.question}</h3>
            <p>
              Target {episode.input.target_seconds}s · Visual style{" "}
              {episode.input.visual_style} · Revision {episode.revision}
            </p>
          </div>
        ) : stage.id === "M1" ? (
          <Catalog stage={stage} />
        ) : stage.id === "M2" ? (
          <Research stage={stage} events={local} />
        ) : stage.id === "M3" ? (
          <Script
            stage={stage}
            episode={episode}
            onApprove={approve}
            busy={busy}
          />
        ) : stage.id === "M4" ? (
          <Storyboard stage={stage} />
        ) : stage.id === "M5" ? (
          <AudioStage stage={stage} events={local} />
        ) : stage.id === "M6" ? (
          <Images stage={stage} events={local} />
        ) : (
          <Final stage={stage} episode={episode} />
        )}
        {stage.warnings.length > 0 && (
          <details className="warnings">
            <summary>{stage.warnings.length} review warning(s)</summary>
            <ul>
              {stage.warnings.map((s, i) => (
                <li key={i}>{pretty(s)}</li>
              ))}
            </ul>
          </details>
        )}
        <RawArtifacts stage={stage} />
      </div>
      <div className="stage-foot">
        {local.length > 0 ? (
          <span>
            {local.length} recorded events ·{" "}
            {formatTime(local.at(-1)!.recorded_at)}
          </span>
        ) : (
          <span>No stage events recorded yet</span>
        )}
        <span>
          {stage.id === "M7" ? "END OF REEL" : "SCROLL FOR NEXT STAGE ↓"}
        </span>
      </div>
    </section>
  );
}
function App() {
  const [config, setConfig] = useState<Config | null>(null),
    [list, setList] = useState<EpisodeSummary[]>([]),
    [id, setId] = useState<string | null>(null),
    [episode, setEpisode] = useState<Episode | null>(null),
    [events, setEvents] = useState<Event[]>([]),
    [active, setActive] = useState<StageId>("M0"),
    [follow, setFollow] = useState(true),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [question, setQuestion] = useState(""),
    [duration, setDuration] = useState(90),
    [style, setStyle] = useState(2),
    [scale, setScale] = useState(0.5),
    [paid, setPaid] = useState(false);
  const cursor = useRef(0),
    createKey = useRef<string | null>(null),
    requestFingerprint = useRef(""),
    scroll = useRef<HTMLDivElement>(null),
    lastStage = useRef<StageId | null>(null);
  useEffect(() => {
    let alive = true;
    Promise.all([
      api<Config>("/api/config"),
      api<EpisodeSummary[]>("/api/episodes"),
    ])
      .then(([c, rows]) => {
        if (!alive) return;
        setConfig(c);
        setList(rows);
        if (c.mode === "demo") {
          setQuestion(c.demo_questions[0] ?? "");
          setDuration(15);
          setScale(0.25);
        }
        if (rows[0]) setId(rows[0].episode_id);
      })
      .catch((e) => setError(e.message));
    return () => {
      alive = false;
    };
  }, []);
  useEffect(() => {
    if (!id) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    cursor.current = 0;
    setEvents([]);
    setEpisode(null);
    lastStage.current = null;
    const poll = async () => {
      try {
        const [data, stream] = await Promise.all([
          api<Episode>(`/api/episodes/${id}`, { signal: controller.signal }),
          api<{ events: Event[]; cursor: number }>(
            `/api/episodes/${id}/events?after=${cursor.current}`,
            { signal: controller.signal },
          ),
        ]);
        if (!alive) return;
        setEpisode(data);
        setList((old) => [data, ...old.filter((x) => x.episode_id !== id)]);
        cursor.current = stream.cursor;
        setEvents((old) => [...old, ...stream.events]);
        setError("");
        timer = setTimeout(poll, stream.events.length === 100 ? 50 : 2000);
      } catch (e) {
        if (alive) {
          setError((e as Error).message);
          timer = setTimeout(poll, 4000);
        }
      }
    };
    poll();
    return () => {
      alive = false;
      controller.abort();
      clearTimeout(timer);
    };
  }, [id]);
  const goto = (stage: StageId) => {
    setActive(stage);
    document
      .getElementById(stage)
      ?.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  useEffect(() => {
    if (!episode || !follow) return;
    const target =
      episode.status === "awaiting_approval"
        ? "M3"
        : (episode.next_stage ?? "M7");
    if (lastStage.current !== target) {
      lastStage.current = target;
      goto(target);
    }
  }, [episode?.next_stage, episode?.status, follow]);
  useEffect(() => {
    if (!episode || !scroll.current) return;
    const observer = new IntersectionObserver(
      (entries) => {
        const seen = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
        if (seen[0])
          setActive((seen[0].target as HTMLElement).dataset.stage as StageId);
      },
      { root: scroll.current, threshold: [0.2, 0.5, 0.8] },
    );
    scroll.current
      .querySelectorAll(".stage-panel")
      .forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, [episode?.episode_id]);
  async function create(e: React.FormEvent) {
    e.preventDefault();
    if (!config || busy) return;
    setBusy(true);
    setError("");
    const body = {
      question,
      target_seconds: duration,
      visual_style: style,
      preview_scale: scale,
      mode: config.mode,
      draft_paid_authorized: config.mode === "live" && paid,
    };
    const fingerprint = JSON.stringify(body);
    if (fingerprint !== requestFingerprint.current) {
      createKey.current = crypto.randomUUID();
      requestFingerprint.current = fingerprint;
    }
    try {
      const s = await api<EpisodeSummary>("/api/episodes", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": createKey.current!,
        },
        body: fingerprint,
      });
      setList((old) => [
        s,
        ...old.filter((x) => x.episode_id !== s.episode_id),
      ]);
      setId(s.episode_id);
      setFollow(true);
      createKey.current = null;
      requestFingerprint.current = "";
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function approve() {
    if (!episode?.approval || busy) return;
    setBusy(true);
    try {
      await api(`/api/episodes/${episode.episode_id}/approve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...episode.approval,
          authorize_paid_calls: episode.mode === "live",
        }),
      });
      setFollow(true);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const completed =
    episode?.stages.filter((s) => s.status === "complete").length ?? 0;
  return (
    <main className="studio">
      <header>
        <div className="wordmark">
          <span className="logo" aria-hidden="true">
            T
          </span>
          <div>
            <strong>TAO</strong>
            <small>PHILOSOPHY STUDIO</small>
          </div>
        </div>
        <div className="header-right">
          <span className="mode">
            {config?.mode === "live"
              ? "PRIVATE LIVE STUDIO"
              : config?.mode === "demo"
                ? "RECORDED DEMO · NO PAID CALLS"
                : "CONNECTING"}
          </span>
          <span className="connection">
            <i /> {config ? "Connected" : "Connecting"}
          </span>
        </div>
      </header>
      {error && (
        <div className="alert" role="alert">
          {error}
          <button onClick={() => setError("")}>Dismiss</button>
        </div>
      )}
      <div className="workspace">
        <aside>
          <div className="sidebar-title">
            <div className="eyebrow">EPISODE STUDIO</div>
            <h1>
              From inquiry
              <br />
              to insight.
            </h1>
            <p>A source-grounded journey, one stage at a time.</p>
          </div>
          <form onSubmit={create} className="new-episode">
            <label htmlFor="question">One question</label>
            {config?.mode === "demo" ? (
              <select
                id="question"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
              >
                {config.demo_questions.map((q) => (
                  <option key={q}>{q}</option>
                ))}
              </select>
            ) : (
              <textarea
                id="question"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="What does it mean to live wisely?"
                minLength={3}
                maxLength={300}
                required
              />
            )}
            <div className="settings">
              <label>
                Duration
                <select
                  value={duration}
                  onChange={(e) => setDuration(+e.target.value)}
                >
                  {[15, 30, 60, 90, 120, 180]
                    .filter((n) => n <= (config?.max_duration_seconds ?? 180))
                    .map((n) => (
                      <option key={n} value={n}>
                        {n}s
                      </option>
                    ))}
                </select>
              </label>
              <label>
                Art direction
                <select
                  value={style}
                  onChange={(e) => setStyle(+e.target.value)}
                >
                  <option value={2}>Atmospheric</option>
                  <option value={1}>Golden</option>
                  <option value={0}>Realism</option>
                  <option value={3}>Soft animation</option>
                </select>
              </label>
            </div>
            {config?.mode === "live" && (
              <>
                <label>
                  Render scale
                  <select
                    value={scale}
                    onChange={(e) => setScale(+e.target.value)}
                  >
                    <option value={0.5}>Preview</option>
                    <option value={1}>Full</option>
                  </select>
                </label>
                <label className="consent">
                  <input
                    type="checkbox"
                    checked={paid}
                    onChange={(e) => setPaid(e.target.checked)}
                  />{" "}
                  Authorize paid draft calls
                </label>
              </>
            )}
            <button
              className="primary"
              disabled={
                !config ||
                busy ||
                question.trim().length < 3 ||
                (config.mode === "live" && !paid)
              }
            >
              {busy ? "Working…" : "Start draft →"}
            </button>
          </form>
          <div className="rail-title">
            <div className="eyebrow">PIPELINE</div>
            <span>{completed}/8</span>
          </div>
          <nav aria-label="Pipeline stages">
            {STAGES.map((meta) => {
              const state = episode?.stages.find((s) => s.id === meta.id);
              return (
                <button
                  key={meta.id}
                  disabled={!episode}
                  onClick={() => {
                    setFollow(false);
                    goto(meta.id);
                  }}
                  className={
                    "rail-item " +
                    (active === meta.id ? "current " : "") +
                    statusClass(state?.status ?? "pending")
                  }
                >
                  <span className="rail-glyph">
                    <Glyph id={meta.id} />
                  </span>
                  <span>
                    <small>{meta.id}</small>
                    <strong>{meta.name}</strong>
                  </span>
                  <i />
                </button>
              );
            })}
          </nav>
          <div className="history">
            <div className="eyebrow">RECENT EPISODES</div>
            {list.slice(0, 10).map((s) => (
              <button
                className={s.episode_id === id ? "selected" : ""}
                key={s.episode_id}
                onClick={() => {
                  setId(s.episode_id);
                  setFollow(true);
                }}
              >
                <span>{s.question}</span>
                <small>{pretty(s.status)}</small>
              </button>
            ))}
          </div>
        </aside>
        <div className="main-column">
          <div className="top-bar">
            <div>
              <span className="eyebrow">INSPECT THE PROCESS</span>
              <strong>{episode?.question ?? "Your next inquiry"}</strong>
            </div>
            <label>
              <input
                type="checkbox"
                checked={follow}
                onChange={(e) => {
                  lastStage.current = null;
                  setFollow(e.target.checked);
                }}
              />{" "}
              Follow progress
            </label>
          </div>
          {episode?.safe_error && (
            <div className="alert">
              Pipeline stopped: {pretty(episode.safe_error)}. Earlier committed
              outputs remain available.
            </div>
          )}
          <div className="reels" ref={scroll}>
            {episode ? (
              episode.stages.map((s) => (
                <StagePanel
                  key={episode.episode_id + s.id}
                  stage={s}
                  episode={episode}
                  events={events}
                  approve={approve}
                  busy={busy}
                />
              ))
            ) : (
              <div className="welcome">
                <div className="orbit">
                  <span aria-hidden="true">T</span>
                </div>
                <div className="eyebrow">THE STUDIO IS READY</div>
                <h2>
                  Every question
                  <br />
                  has a journey.
                </h2>
                <p>
                  Start a draft to see the actual inputs, source graph, script,
                  storyboard, speech, images and final reel.
                </p>
                <div className="fine">
                  Two independent jobs. One approval gate. One episode identity.
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
