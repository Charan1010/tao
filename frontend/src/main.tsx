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
    questions?: { id: string; objective: string }[];
    question_id?: string;
    objective?: string;
    status?: string;
    support_count?: number;
    cached?: boolean;
    role?: string;
    model?: string;
    provider?: string;
    phase?: "started" | "completed" | "failed";
    attempt?: number;
    sha256?: string;
    size_bytes?: number;
    content_type?: string;
    issue_count?: number;
    local?: boolean;
    call_id?: string;
    schema?: string;
    verse_preview?: {
      text: string;
      language: string;
      attribution?: string;
      licence?: string;
    };
  };
};
type Config = {
  mode: "demo" | "live";
  supported_modes?: ("demo" | "live")[];
  demo_questions: string[];
  recorded_samples?: Record<string, number>;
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
    name: "Seed",
    verb: "Plant",
    description: "Give a philosophical idea its first form as a reel.",
    input: "Question and creative settings",
    output: "Reserved episode",
  },
  {
    id: "M1",
    name: "Planner",
    verb: "Plan",
    description:
      "Break the seed into a focused sequence of research objectives.",
    input: "Episode question",
    output: "Research questions",
  },
  {
    id: "M2",
    name: "Researcher",
    verb: "Connect",
    description: "Follow actual graph connections and retrieve cited verses.",
    input: "Research questions",
    output: "Verified evidence",
  },
  {
    id: "M3",
    name: "Scriptwriter",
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
    name: "Audio",
    verb: "Voice",
    description: "Speak the narration and measure its real timing.",
    input: "Script and storyboard",
    output: "Measured audio",
  },
  {
    id: "M6",
    name: "Image generation",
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
const statusClass = (s: string) =>
  s === "complete"
    ? "done"
    : [
          "starting",
          "running",
          "awaiting_approval",
          "presenting_results",
        ].includes(s)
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
      {status === "presenting_results"
        ? "Presenting results"
        : status.replaceAll("_", " ")}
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
        Technical details · committed artifacts{" "}
        <span>{stage.artifacts.length}</span>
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
function graphData(events: Event[]) {
  const n = new Map<string, GraphNode>();
  const e = new Map<string, Edge>();
  events.forEach((ev) => {
    ev.payload.nodes?.forEach((x) => n.set(x.id, x));
    ev.payload.edges?.forEach((x) => e.set(JSON.stringify(x), x));
  });
  return { nodes: [...n.values()], edges: [...e.values()] };
}
function Graph({ events }: { events: Event[] }) {
  const { nodes, edges } = useMemo(() => graphData(events), [events]);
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
      <div className="eyebrow">VIŚVARŪPA · KNOWLEDGE GRAPH</div>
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
                <path d="M0 0L6 3 0 6" fill="#b6adcc" />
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
          <details className="node-details">
            <summary>Explore all returned nodes</summary>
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
          </details>
        </>
      ) : (
        <p className="muted">
          The graph grows here as source tools return entities and links.
        </p>
      )}
      {last && (
        <div className="fine">
          Latest source activity:{" "}
          {pretty(last.payload.tool).replaceAll("_", " ")}{" "}
          {last.payload.error
            ? "· tool error"
            : last.payload.cached
              ? "· reused"
              : "· retrieved"}
        </div>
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
// Presentation advances independently of job execution. Each committed item
// gets its own readable interval; pause and stage navigation reset safely.
function useSequence(
  active: boolean,
  paused: boolean,
  count: number,
  key: string,
  interval: number,
) {
  const [step, setStep] = useState(0);
  useEffect(() => setStep(0), [active, key]);
  useEffect(() => {
    if (!active || paused || step >= count) return;
    const timer = setTimeout(() => setStep((n) => n + 1), interval);
    return () => clearTimeout(timer);
  }, [active, paused, count, step, interval, key]);
  return { step, setStep, done: count > 0 && step >= count };
}
function ProgressTitle({ text, label }: { text: string; label?: string }) {
  return (
    <div className="cinema-credit" role="status">
      {label && <span className="eyebrow">{label}</span>}
      <p key={text}>{text}</p>
    </div>
  );
}
function SceneTrack({
  count,
  selected,
  label,
  onSelect,
}: {
  count: number;
  selected: number;
  label: string;
  onSelect?: (i: number) => void;
}) {
  return (
    <div
      className="storyboard-strip scene-track"
      aria-label={label + " sequence"}
    >
      {Array.from({ length: count }, (_, i) => (
        <button
          key={i}
          type="button"
          aria-pressed={i === selected}
          disabled={!onSelect}
          onClick={() => onSelect?.(i)}
          className={
            i === selected ? "current-shot" : i < selected ? "visited-shot" : ""
          }
        >
          {label} {i + 1}
        </button>
      ))}
    </div>
  );
}
function Script({
  stage,
  episode,
  onApprove,
  busy,
  active,
  paused,
  onDone,
  savedReplay,
}: {
  stage: Stage;
  episode: Episode;
  savedReplay: boolean;
  onApprove: () => void;
  busy: boolean;
  active: boolean;
  paused: boolean;
  onDone: () => void;
}) {
  const a = getArt(stage, "script");
  const { doc, error } = useArtifact(a);
  const d = obj(doc);
  const [ack, setAck] = useState(false);
  useEffect(() => setAck(false), [a?.sha256]);
  const beats = arr(d.story_beats);
  const sequence = useSequence(
    active,
    paused,
    beats.length,
    a?.sha256 ?? "",
    4200,
  );
  useEffect(() => {
    if (active && sequence.done) onDone();
  }, [active, sequence.done, onDone]);
  if (error) return <p role="alert">{error}</p>;
  if (!doc)
    return a ? (
      <p className="muted">Loading exact script…</p>
    ) : (
      <Empty stage={stage} />
    );
  const selected = Math.min(sequence.step, Math.max(0, beats.length - 1));
  const preview = beats[selected];
  const scenePurpose = (beat: Doc) =>
    ({
      hook: "Opening hook",
      verse_reveal: "Scripture reveal",
      interpretation: "Interpreting the teaching",
      nuance: "Exploring the nuance",
      example: "Everyday example",
      takeaway: "Practical takeaway",
      closing: "Closing reflection",
    })[pretty(beat.function)] ??
    (pretty(beat.function).replaceAll("_", " ") || "Narrative scene");
  const renderBeat = (beat: Doc, i: number) => (
    <article className="beat screenplay-card" key={i}>
      <div className="screenplay-heading">
        <div>
          <span className="eyebrow">Scene {i + 1} · Narrative role</span>
          <h3>{scenePurpose(beat)}</h3>
        </div>
        <span className="scene-duration">
          Estimated {secs(beat.estimated_seconds)}
        </span>
      </div>
      {typeof beat.purpose === "string" && (
        <p className="screenplay-purpose">
          <strong>Scene purpose:</strong> {beat.purpose}
        </p>
      )}
      <div className="spoken-script">
        <span className="eyebrow">Spoken narration</span>
        <p>{pretty(beat.narration)}</p>
      </div>
      {Boolean(beat.quote_reveal) && (
        <div className="quote">
          <span className="eyebrow">
            Verified scripture · verse shown and recited
          </span>
          <VerifiedVerse
            quote={obj(beat.hydrated_quote ?? beat.quote_reveal)}
          />
        </div>
      )}
    </article>
  );
  return (
    <div className="script">
      <div className="screenplay-title">
        <span className="eyebrow">REEL SCRIPT</span>
        <h3>{pretty(d.title)}</h3>
      </div>
      <SceneTrack
        count={beats.length}
        selected={selected}
        label="Scene"
        onSelect={sequence.setStep}
      />
      <ProgressTitle
        label="Scriptwriter agent"
        text={
          sequence.done
            ? "Script scenes prepared · ready for review"
            : `Composing scene ${selected + 1} of ${beats.length} · ${preview ? scenePurpose(preview) : "Narrative scene"}`
        }
      />
      {preview && (
        <div className="scene-focus" key={selected}>
          {renderBeat(preview, selected)}
        </div>
      )}
      <details className="script-review">
        <summary>Read complete script · {beats.length} scenes</summary>
        {beats.map(renderBeat)}
      </details>
      {savedReplay ? (
        <p className="approved">
          ✓ Original script approved · saved Replay only, no paid production.
        </p>
      ) : episode.approval && a?.sha256 === episode.approval.script_sha256 ? (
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
type ResearchQuestion = { id: string; objective: string };
function useResearchPlan(episode: Episode | null, events: Event[]) {
  const research = episode?.stages.find((s) => s.id === "M2");
  const plan = useArtifact(research && getArt(research, "plan"));
  const ready = events.filter((e) => e.kind === "planner_ready").at(-1);
  const recorded =
    ready?.payload.questions ?? arr(obj(plan.doc).research_questions);
  const questions: ResearchQuestion[] = recorded
    .map((q) => ({
      id: pretty(q.id),
      objective: pretty(q.objective),
    }))
    .filter((q) => q.id && q.objective);
  return { questions, hasPlan: Boolean(questions.length) };
}
function Planner({
  stage,
  questions,
  active,
  paused,
  onDone,
}: {
  stage: Stage;
  questions: ResearchQuestion[];
  active: boolean;
  paused: boolean;
  onDone: () => void;
}) {
  const catalog = useArtifact(getArt(stage, "catalog"));
  const corpora = arr(obj(obj(catalog.doc).overview).corpora);
  const count = questions.length;
  const sequence = useSequence(
    active,
    paused,
    count ? count * 2 + 3 : 2,
    questions.map((q) => q.id).join(","),
    2000,
  );
  const shown = active
    ? Math.min(count, Math.max(0, Math.floor((sequence.step - 1) / 2)))
    : count;
  const message =
    sequence.step === 0
      ? "Creating the research plan"
      : sequence.step === 1 || !count
        ? "Establishing research objectives"
        : sequence.step >= count * 2 + 2
          ? "Handing research objectives to the Researcher"
          : sequence.step % 2 === 0
            ? `Creating Research Objective ${shown + 1}`
            : `Research Objective ${shown} established`;
  useEffect(() => {
    if (active && count > 0 && sequence.done) onDone();
  }, [active, count, sequence.done, onDone]);
  return (
    <div className="plan cinematic-plan">
      <div className="planner-opening">
        <ProgressTitle label="Planner agent" text={message} />
        <svg
          className="planner-branches"
          viewBox="0 0 160 84"
          aria-label="Creative seed branching into research objectives"
          role="img"
        >
          <circle cx="24" cy="42" r="8" className="plan-seed" />
          {Array.from({ length: count || 3 }, (_, i) => {
            const y = 10 + ((i + 0.5) * 64) / (count || 3);
            return (
              <g
                key={i}
                className={i < shown ? "branch-ready" : "branch-waiting"}
              >
                <path d={`M32 42 Q80 42 125 ${y}`} />
                <circle cx="133" cy={y} r="5" />
              </g>
            );
          })}
        </svg>
      </div>
      <div className="planner-context">
        <span className="eyebrow">SOURCE CONTEXT</span>
        <h3>Viśvarūpa · verified scriptures</h3>
        <div className="source-pills">
          {corpora.slice(0, 8).map((source, i) => (
            <span key={i}>{pretty(source.title)}</span>
          ))}
        </div>
      </div>
      <h3 className="objective-title">Research objectives</h3>
      <div className="objective-row" aria-label="Research objectives">
        {questions.length ? (
          questions.map((q, i) => (
            <article
              key={q.id}
              className={
                "question-card " + (i < shown ? "revealed" : "not-revealed")
              }
            >
              <span className="question-number">
                Research Objective {i + 1}
              </span>
              <p>{i < shown ? q.objective : "Preparing objective…"}</p>
              {i < shown && <small className="objective-check">✓ Ready</small>}
            </article>
          ))
        ) : (
          <Empty stage={stage} />
        )}
      </div>
      {questions.length > 0 && shown >= questions.length && (
        <div className="plan-ready">
          ✓ {questions.length} research objectives ready for the Researcher
        </div>
      )}
    </div>
  );
}
function Research({
  stage,
  events,
  questions,
  recorded,
}: {
  stage: Stage;
  events: Event[];
  questions: ResearchQuestion[];
  recorded: boolean;
}) {
  const { doc } = useArtifact(getArt(stage, "evidence"));
  const d = obj(doc);
  const handoff = obj(d.scriptwriter_handoff);
  const reports = arr(handoff.questions);
  const scoped = events.filter(
    (e) => e.kind === "source_receipt" && e.payload.question_id,
  );
  const unscoped = events.filter(
    (e) => e.kind === "source_receipt" && !e.payload.question_id,
  );
  const starts = events.filter((e) => e.kind === "research_question_started");
  const completions = events.filter(
    (e) => e.kind === "research_question_completed",
  );
  const activeQuestion =
    starts.at(-1)?.payload.question_id ?? scoped.at(-1)?.payload.question_id;
  const [chosen, setChosen] = useState<string | null>(null);
  const hasScope = starts.length > 0 || scoped.length > 0;
  const selected =
    chosen ?? (hasScope ? (activeQuestion ?? questions[0]?.id) : "all");
  const current = questions.find((q) => q.id === selected);
  const results =
    selected === "all"
      ? unscoped
      : scoped.filter((e) => e.payload.question_id === selected);
  const visibleResults = results;
  const { nodes } = graphData(visibleResults);
  const verses = nodes.filter((n) => n.kind === "verse");
  const entities = nodes.filter((n) => n.kind !== "verse");
  const evidence = arr(d.evidence).filter(
    (e) => e.verification_status === "verified_quote",
  );
  const statusFor = (q: ResearchQuestion) => {
    const complete = completions
      .filter((e) => e.payload.question_id === q.id)
      .at(-1);
    const report = reports.find((r) => r.question_id === q.id);
    return (
      complete?.payload.status ??
      (starts.some((e) => e.payload.question_id === q.id)
        ? "researching"
        : !hasScope && report?.status != null
          ? pretty(report.status)
          : "waiting")
    );
  };
  return (
    <div className="research-view">
      {questions.length > 0 && (
        <div className="research-track">
          {questions.map((q, i) => {
            const status = statusFor(q);
            const completed = completions
              .filter((e) => e.payload.question_id === q.id)
              .at(-1);
            return (
              <button
                key={q.id}
                className={
                  "research-tab " +
                  (selected === q.id ? "selected " : "") +
                  (status === "researching" ? "working" : "")
                }
                aria-pressed={selected === q.id}
                disabled={!hasScope}
                onClick={() => setChosen(q.id)}
              >
                <span>Research Objective {i + 1}</span>
                <small>
                  {status === "waiting" && !hasScope
                    ? "Recorded plan"
                    : status.replaceAll("_", " ")}
                  {completed?.payload.support_count !== undefined && (
                    <> · {completed.payload.support_count} support</>
                  )}
                </small>
              </button>
            );
          })}
          {hasScope && unscoped.length > 0 && (
            <button
              className={
                "research-tab " + (selected === "all" ? "selected" : "")
              }
              aria-pressed={selected === "all"}
              onClick={() => setChosen("all")}
            >
              Earlier receipts
            </button>
          )}
          {chosen && (
            <button className="research-follow" onClick={() => setChosen(null)}>
              Follow latest
            </button>
          )}
        </div>
      )}
      {current && (
        <div className="active-question">
          <div className="eyebrow">
            Research Objective {questions.indexOf(current) + 1} ·{" "}
            {statusFor(current).replaceAll("_", " ")}
          </div>
          <h3>{current.objective}</h3>
        </div>
      )}
      <ActivityScene
        stage="M2"
        events={
          selected === "all"
            ? events
            : events.filter(
                (e) =>
                  e.payload.question_id === selected ||
                  (!e.payload.question_id && selected === activeQuestion),
              )
        }
        recorded={recorded}
        outputReady={false}
        objectiveNumber={current ? questions.indexOf(current) + 1 : undefined}
      />
      {!hasScope && unscoped.length > 0 && (
        <p className="fine">
          Combined graph from this earlier episode; its receipts were not
          assigned to individual questions.
        </p>
      )}
      <div className="research-grid">
        <Graph key={selected ?? "all"} events={visibleResults} />
        <div className="research-index">
          <section
            className="research-section verse-discoveries"
            aria-label="Verified verses"
          >
            <div className="eyebrow">SOURCE DISCOVERIES</div>
            <h3>
              Verified verses <small>{verses.length}</small>
            </h3>
            {verses.length ? (
              <ul>
                {[...verses].reverse().map((v) => {
                  const preview = visibleResults
                    .filter(
                      (e) =>
                        e.payload.locus === v.id && e.payload.verse_preview,
                    )
                    .at(-1)?.payload.verse_preview;
                  return (
                    <li key={v.id}>
                      <strong>{v.label}</strong>
                      {v.label !== v.id && <small>{v.id}</small>}
                      {preview && (
                        <>
                          <p
                            className={
                              preview.language === "sa"
                                ? "retrieved-sanskrit"
                                : ""
                            }
                          >
                            {preview.text}
                          </p>
                          {preview.attribution && (
                            <small>
                              {preview.attribution}
                              {preview.licence && " · " + preview.licence}
                            </small>
                          )}
                        </>
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="muted">No verses returned yet.</p>
            )}
          </section>
          <section
            className="research-section entity-discoveries"
            aria-label="Research index"
          >
            <div className="eyebrow">DISCOVERED ENTITIES</div>
            <h3>
              Research index <small>{entities.length}</small>
            </h3>
            {entities.length ? (
              <ul>
                {[...entities].reverse().map((entity) => (
                  <li key={entity.id}>
                    <strong>{entity.label}</strong>
                    <small>{entity.kind}</small>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted">Entities appear as the graph expands.</p>
            )}
          </section>
        </div>
      </div>
      {Boolean(doc) && completions.length >= questions.length && (
        <div className="evidence-summary compact-evidence">
          <strong>✓ Evidence collected</strong> · {evidence.length} verified
          quotations{d.sufficient === false ? " · partial coverage" : ""}
        </div>
      )}
    </div>
  );
}
function Storyboard({
  stage,
  active,
  paused,
  onDone,
}: {
  stage: Stage;
  active: boolean;
  paused: boolean;
  onDone: () => void;
}) {
  const artifact = getArt(stage, "storyboard");
  const { doc, error } = useArtifact(artifact);
  const board = obj(doc);
  const shots = arr(board.shots);
  const sequence = useSequence(
    active,
    paused,
    shots.length,
    artifact?.sha256 ?? "",
    5200,
  );
  useEffect(() => {
    if (active && sequence.done) onDone();
  }, [active, sequence.done, onDone]);
  if (error) return <p role="alert">{error}</p>;
  const selected = Math.min(sequence.step, Math.max(0, shots.length - 1));
  const shot = shots[selected];
  if (!shot) return <Empty stage={stage} />;
  const timing = obj(shot.timing_estimate);
  const audio = obj(shot.audio_intent);
  const asset = arr(board.assets).find((a) => a.asset_id === shot.asset_id);
  const treatment = obj(board.treatment);
  const explain = (
    value: unknown,
    kind: "framing" | "motion" | "transition",
  ) => {
    if (typeof value !== "string" || !value) return value;
    const text = value.replaceAll("_", " ");
    const key = text.trim().toLowerCase().replaceAll("-", " ");
    const descriptions: Record<string, Record<string, string>> = {
      framing: {
        "medium close":
          "Subject framed from the chest upward, emphasizing expression.",
        "medium close up":
          "Subject framed from the chest upward, emphasizing expression.",
        "close up":
          "Camera close to the subject so a face or detail fills the frame.",
        "medium shot": "Subject framed roughly from the waist upward.",
        "wide shot": "A wide view of the subject and surrounding environment.",
      },
      motion: {
        "slow pan left": "The camera slowly turns left across the scene.",
        "slow pan right": "The camera slowly turns right across the scene.",
        "slow zoom in": "The subject appears gradually closer.",
        "slow zoom out": "Reveal more of the surroundings gradually.",
        static: "The camera stays still.",
      },
      transition: {
        "fade in": "The shot gradually appears.",
        "fade out": "The shot gradually disappears.",
        crossfade: "The previous shot gradually blends into this one.",
        cut: "Switch immediately between shots.",
      },
    };
    const explanation = descriptions[kind][key];
    return explanation ? `${text} — ${explanation}` : text;
  };
  const fields: [string, unknown][] = [
    [
      "What appears on screen",
      asset?.image_prompt ?? shot.background ?? shot.framing,
    ],
    ["Camera framing", explain(shot.framing, "framing")],
    ["Camera movement", explain(shot.motion ?? shot.camera_motion, "motion")],
    ["How the shot transitions", explain(shot.transition, "transition")],
    [
      "Lighting & palette",
      shot.lighting ?? treatment.lighting ?? treatment.palette,
    ],
    ["Voice delivery", audio.delivery],
    ["Ambience", audio.ambience],
    ["Music direction", audio.music],
  ];
  return (
    <div className="storyboard cinematic-storyboard">
      <SceneTrack
        count={shots.length}
        selected={selected}
        label="Shot"
        onSelect={sequence.setStep}
      />
      <ProgressTitle
        label="Storyboard agent"
        text={
          sequence.done
            ? "Storyboard prepared · handing off to Audio"
            : `Designing shot ${selected + 1} of ${shots.length} · ${pretty(shot.visual_role ?? shot.media_type ?? "scene").replaceAll("_", " ")}`
        }
      />
      <article className="shot storyboard-scene" key={selected}>
        <div className="eyebrow">
          SHOT {selected + 1} OF {shots.length} ·{" "}
          {pretty(shot.visual_role ?? shot.media_type ?? "scene").replaceAll(
            "_",
            " ",
          )}{" "}
          · Planned screen time {secs(timing.relative_start_seconds)} –{" "}
          {secs(timing.relative_end_seconds)}
        </div>
        <span className="eyebrow shot-narration-label">
          Narration for this shot
        </span>
        <h3>
          {pretty(shot.narration_text_exact ?? shot.narration ?? shot.framing)}
        </h3>
        <div className="shot-parameters">
          {fields
            .filter(([, value]) => typeof value === "string" && value)
            .map(([label, value]) => (
              <div key={label}>
                <span className="eyebrow">{label}</span>
                <p>{pretty(value).replaceAll("_", " ")}</p>
              </div>
            ))}
        </div>
      </article>
    </div>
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
      <div className="audio-transport">
        <span>
          {secs(position)} / {secs(duration)}
        </span>
        <audio
          controls
          src={media.url}
          onTimeUpdate={(e) => setPosition(e.currentTarget.currentTime)}
          preload="metadata"
        />
      </div>
      {t.synthetic === true && (
        <p className="fine">
          Recorded demo: synthetic silent narration, not live speech.
        </p>
      )}
      <details className="artifacts">
        <summary>Measured shot timings · {arr(t.shots).length} shots</summary>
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
      </details>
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
function candidateVerdict(event: Event | undefined) {
  if (event?.kind !== "visual_candidate_review") return null;
  const status = event.payload.status;
  if (status === "critic_reject") return "Image rejected";
  if (status === "critic_pass") return "Candidate passed review";
  if (status === "synthetic_fixture") return "Demo candidate ready";
  if (status === "critic_unavailable") return "Image validator unavailable";
  return null;
}

function Images({
  stage,
  events,
  episode,
  revealing = false,
}: {
  stage: Stage;
  events: Event[];
  episode: Episode;
  revealing?: boolean;
}) {
  const { doc } = useArtifact(getArt(stage, "shot_manifest"));
  const storyboard = episode.stages.find((s) => s.id === "M4");
  const { doc: storyboardDoc } = useArtifact(
    storyboard && getArt(storyboard, "storyboard"),
  );
  const d = obj(doc);
  const plannedShots = arr(obj(storyboardDoc).shots);
  const committedShots = arr(d.shots);
  const shots = committedShots.length ? committedShots : plannedShots;
  const assets = stage.artifacts.filter(
    (a) => a.content_type.startsWith("image/") && a.role.startsWith("asset_"),
  );
  // Reveal only selected entries as their persisted events become visible.
  // After the stage presentation is ready, the committed manifest wins.
  const imageUrl = (assetId: unknown) => {
    if (typeof assetId !== "string") return undefined;
    const asset = assets.find((a) => a.role === "asset_" + assetId);
    if (!revealing) return asset?.url;
    const related = events.filter((e) => e.payload.asset_id === assetId);
    const finalReview = related
      .filter((e) => e.kind === "visual_review")
      .at(-1);
    if (finalReview && asset) return asset.url;
    const selected = related
      .filter(
        (e) =>
          e.kind === "visual_asset_selected" && e.payload.status === "selected",
      )
      .at(-1);
    if (!selected) return undefined;
    return asset && asset.sha256 === selected.payload.sha256
      ? asset.url
      : "/api/episodes/" +
          episode.episode_id +
          "/revisions/" +
          episode.revision +
          "/visual-previews/" +
          selected.run_id +
          "/" +
          selected.sequence;
  };
  const sequence: { shot: Doc; url: string | undefined }[] = shots.length
    ? shots.map((shot) => ({ shot, url: imageUrl(shot.asset_id) }))
    : assets.map((asset) => ({
        shot: { shot_id: asset.role, asset_id: asset.role.slice(6) },
        url: imageUrl(asset.role.slice(6)),
      }));
  return sequence.length ? (
    <div className="filmstrip">
      <div className="strip-heading">
        <div>
          <div className="eyebrow">
            {shots.length ? "STORYBOARD ORDER" : "AVAILABLE IMAGES"}
          </div>
          <h3>
            {sequence.length} {shots.length ? "shots" : "images"}
          </h3>
        </div>
        <span>Scroll to explore →</span>
      </div>
      <div
        className="image-sequence"
        tabIndex={0}
        aria-label={
          shots.length
            ? "Chronological storyboard filmstrip"
            : "Available image artifacts"
        }
      >
        {sequence.map(({ shot, url }, i) => {
          const overlay = obj(shot.verse_overlay);
          const quote = obj(overlay.source);
          const verse =
            shot.visual_role === "verse_card" ||
            shot.media_kind === "programmatic_card";
          const relevant = events.filter(
            (e) => e.payload.asset_id === shot.asset_id,
          );
          const latest = relevant.at(-1);
          const candidateCount = relevant.filter(
            (e) =>
              e.kind === "model_activity" &&
              e.payload.role === "image_generator" &&
              e.payload.phase === "started",
          ).length;
          const hasCandidate = relevant.some(
            (e) => e.kind === "image_candidate",
          );
          const verdict = candidateVerdict(latest);
          const generating =
            latest?.kind === "model_activity" &&
            latest.payload.role === "image_generator" &&
            latest.payload.phase === "started";
          const rejected = verdict === "Image rejected";
          const pending = rejected
            ? "Image rejected"
            : generating
              ? candidateCount > 1
                ? "Generating replacement"
                : "Generating image"
              : (verdict ??
                (hasCandidate ? "Candidate returned" : "Awaiting image"));
          return (
            <article
              key={pretty(shot.shot_id) || i}
              className={
                (verse ? "verse-shot " : "") +
                (rejected
                  ? "candidate-rejected"
                  : generating
                    ? "candidate-generating"
                    : "")
              }
            >
              <div className="shot-label">
                <strong>{String(i + 1).padStart(2, "0")}</strong>
                <small>{pretty(shot.shot_id)}</small>
              </div>
              {verse ? (
                <div className="verse-card">
                  <span className="verse-caption">VERSE BLOCK</span>
                  {quote.locus != null && (
                    <strong>{pretty(quote.locus)}</strong>
                  )}
                  {quote.original_text != null && (
                    <p lang="sa" className="sanskrit">
                      {pretty(quote.original_text)}
                    </p>
                  )}
                  {quote.original_text == null &&
                    quote.english_translation != null && (
                      <p>{pretty(quote.english_translation)}</p>
                    )}
                  {quote.original_text == null &&
                    quote.english_translation == null &&
                    quote.english_excerpt != null && (
                      <p>{pretty(quote.english_excerpt)}</p>
                    )}
                  {Object.keys(quote).length === 0 && (
                    <p>Verified verse overlay</p>
                  )}
                  <small>Typeset during final assembly</small>
                </div>
              ) : url ? (
                <img
                  src={url}
                  alt={pretty(shot.shot_id ?? shot.asset_id)}
                  loading="lazy"
                />
              ) : (
                <div className="shot-pending">
                  <Glyph id="M6" />
                  <strong>{pending}</strong>
                  <small>
                    {rejected
                      ? "GPT image validator rejected this candidate"
                      : generating
                        ? "FLUX is creating this shot"
                        : hasCandidate
                          ? "Selection / commit pending"
                          : "Planned shot"}
                  </small>
                </div>
              )}
              <p>
                {pretty(
                  shot.framing ??
                    shot.purpose ??
                    shot.asset_id ??
                    (verse ? "Verse overlay" : "Image asset"),
                )}
              </p>
              <small>
                {pretty(shot.camera_motion ?? shot.motion ?? "").replaceAll(
                  "_",
                  " ",
                )}{" "}
                {shot.transition
                  ? " · " + pretty(shot.transition).replaceAll("_", " ")
                  : ""}
              </small>
              <details>
                <summary>Shot details</summary>
                <JsonValue value={shot} />
              </details>
            </article>
          );
        })}
      </div>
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
function Final({
  stage,
  episode,
  savedReplay,
  active,
}: {
  stage: Stage;
  episode: Episode;
  savedReplay: boolean;
  active: boolean;
}) {
  const mixed = getArt(stage, "music_video");
  const video = mixed ?? getArt(stage, "video");
  const player = useRef<HTMLVideoElement | null>(null);
  const bed = useRef<HTMLAudioElement | null>(null);
  const [musicOn, setMusicOn] = useState(true);
  const [musicBlocked, setMusicBlocked] = useState(false);
  const previewMusic = Boolean(video && !mixed);
  const syncBed = (seek = false) => {
    const v = player.current,
      a = bed.current;
    if (!a || !v) return;
    if (
      !previewMusic ||
      !active ||
      !musicOn ||
      v.paused ||
      v.ended ||
      v.muted
    ) {
      a.pause();
      return;
    }
    const d = v.duration;
    const fade = Number.isFinite(d) && d > 0 ? Math.min(1.5, d / 4) : 1.5;
    const fadeGain = Math.max(
      0,
      Math.min(
        1,
        v.currentTime / fade,
        Number.isFinite(d) ? (d - v.currentTime) / fade : 1,
      ),
    );
    a.volume = 0.17 * v.volume * fadeGain;
    a.playbackRate = v.playbackRate;
    if (Number.isFinite(a.duration) && a.duration > 0) {
      const pos = v.currentTime % a.duration;
      const difference = Math.abs(a.currentTime - pos);
      if (seek || Math.min(difference, Math.abs(a.duration - difference)) > 0.4)
        a.currentTime = pos;
    }
    if (a.paused && (!musicBlocked || seek)) {
      void a
        .play()
        .then(() => setMusicBlocked(false))
        .catch(() => setMusicBlocked(true));
    }
  };
  useEffect(() => {
    if (!active) {
      player.current?.pause();
      bed.current?.pause();
    }
  }, [active]);
  useEffect(() => {
    setMusicBlocked(false);
  }, [video?.sha256]);
  useEffect(() => {
    if (!musicOn) bed.current?.pause();
    else syncBed(true);
  }, [musicOn]);
  const { doc } = useArtifact(getArt(stage, "render_report"));
  const report = obj(doc);
  return video ? (
    <div className="final">
      <div className="reel-screen">
        <video
          ref={player}
          controls
          playsInline
          preload="metadata"
          src={video.url}
          onPlay={() => syncBed(true)}
          onPause={() => bed.current?.pause()}
          onEnded={() => bed.current?.pause()}
          onSeeking={() => syncBed(true)}
          onSeeked={() => syncBed(true)}
          onTimeUpdate={() => syncBed()}
          onVolumeChange={() => syncBed()}
          onRateChange={() => syncBed()}
        />
        {previewMusic && (
          <audio
            ref={bed}
            preload="auto"
            loop
            src="/studio-assets/still-water-loop.mp3"
            onLoadedMetadata={() => syncBed(true)}
          />
        )}
      </div>
      <div className="final-meta">
        <span className="eyebrow">
          PRIVATE REVIEW ·{" "}
          {savedReplay
            ? "SAVED REPLAY"
            : episode.mode === "demo"
              ? "RECORDED DEMO"
              : "LIVE GENERATION"}
        </span>
        <h3>From question to film.</h3>
        <p>
          {secs(report.duration_seconds)} · {pretty(report.frames)} rendered
          frames
        </p>
        {previewMusic && (
          <button
            type="button"
            className="secondary music-toggle"
            aria-pressed={musicOn}
            onClick={() => {
              if (musicBlocked) {
                setMusicBlocked(false);
                syncBed(true);
              } else setMusicOn((on) => !on);
            }}
          >
            {musicBlocked
              ? "Enable background music"
              : musicOn
                ? "Still Water · on"
                : "Still Water · off"}
          </button>
        )}
        <a className="secondary" href={video.url} download>
          {previewMusic
            ? "Download original reel ↓"
            : "Download reel with music ↓"}
        </a>
        {previewMusic && (
          <p className="fine">
            Saved reel preview includes the quiet music bed; the original
            download is unchanged.
          </p>
        )}
        {mixed && (
          <p className="fine">
            Still Water mixed under narration; original picture and
            narration-only reel preserved.
          </p>
        )}
        <p className="fine">
          Publication blocked until review.{" "}
          {savedReplay
            ? "Original completed reel · no new inference or rendering."
            : episode.mode === "demo"
              ? stage.warnings.some((w) =>
                  w.includes("Original recorded review"),
                )
                ? "Original recorded reel · no new inference or rendering."
                : "Demo film contains synthetic media."
              : ""}
        </p>
      </div>
    </div>
  ) : (
    <Empty stage={stage} />
  );
}
const stageActions: Record<StageId, [string, string]> = {
  M0: ["Planting your seed", "Preparing the creative brief"],
  M1: ["Planner agent", "Breaking your seed into focused research objectives"],
  M2: [
    "Researcher agent",
    "Exploring the knowledge graph and gathering verified evidence",
  ],
  M3: [
    "Scriptwriter agent",
    "Composing a grounded narrative from the evidence",
  ],
  M4: ["Storyboard agent", "Planning the cinematic shots and transitions"],
  M5: ["Voice director", "Planning narration, delivery and measured audio"],
  M6: [
    "Visual director",
    "Designing the look and continuity of the whole reel",
  ],
  M7: ["Final assembly", "Combining narration, images, verse cards and motion"],
};
const roleText: Record<string, string> = {
  planner: "Breaking the seed into research objectives",
  researcher: "Interpreting source results and deciding the next research step",
  scriptwriter: "Composing a source-grounded narrative",
  storyboard: "Translating the script into cinematic shots",
  voice_director: "Directing the narration and Sanskrit recitation",
  speech: "Synthesizing the narration",
  visual_director: "Designing cinematic continuity and image prompts",
  visual_reviewer: "Reviewing the candidate images for quality and continuity",
  image_generator: "Generating an image candidate",
  cinematographer: "Planning camera motion and scene transitions",
  render: "Rendering the final reel",
  remotion: "Rendering the final reel",
};
function eventsFor(stage: StageId, events: Event[]) {
  if (stage === "M1")
    return events.filter(
      (e) =>
        e.kind === "planner_ready" ||
        (e.kind === "model_activity" && e.payload.role === "planner") ||
        (e.stage === "M1" && e.kind === "stage_started"),
    );
  return events.filter(
    (e) =>
      e.stage === stage &&
      e.kind !== "planner_ready" &&
      e.payload.role !== "planner",
  );
}
function service(event?: Event): string | null {
  if (!event) return null;
  if (
    event.kind === "source_tool_activity" ||
    (event.kind === "source_receipt" && !event.payload.local)
  )
    return "Viśvarūpa MCP";
  if (event.kind === "planner_ready") return "GPT";
  if (event.kind === "speech_generated") return "Azure Speech";
  if (event.kind === "image_candidate") return "FLUX";
  if (
    event.kind === "visual_review" ||
    event.kind === "visual_candidate_review"
  )
    return "GPT";
  if (event.kind !== "model_activity") return null;
  const desc = [event.payload.role, event.payload.model, event.payload.provider]
    .join(" ")
    .toLowerCase();
  if (/remotion|renderer|render/.test(desc)) return "Remotion";
  if (/flux|image_generator/.test(desc)) return "FLUX";
  if (/speech|neural|synthes/.test(desc)) return "Azure Speech";
  return "GPT";
}
function ServiceRail({
  events,
  stage,
  recorded,
  replayService,
  recordedModel,
}: {
  events: Event[];
  stage: StageId;
  recorded: boolean;
  replayService: string | null;
  recordedModel?: string;
}) {
  const recent = eventsFor(stage, events);
  const latest = recent.at(-1);
  const e = recent.filter((e) => service(e)).at(-1);
  const current = recorded && replayService ? replayService : service(e);
  const active =
    (recorded && !!replayService) ||
    (!!e &&
      latest === e &&
      e.kind !== "planner_ready" &&
      (e.kind !== "model_activity" || e.payload.phase === "started"));
  const model =
    events
      .filter(
        (e) =>
          service(e) === "GPT" &&
          e.payload.model &&
          e.payload.model !== "scripted",
      )
      .at(-1)?.payload.model ?? (recorded ? recordedModel : undefined);
  return (
    <div className="service-rail" aria-label="Agent service activity">
      {["GPT", "Viśvarūpa MCP", "Azure Speech", "FLUX", "Remotion"].map(
        (name) => (
          <span
            key={name}
            data-service={name}
            className={
              "service-chip " +
              (active && current === name
                ? "illuminated"
                : current === name
                  ? "returned"
                  : "")
            }
            title={
              (name === "GPT" ? (model ?? name) : name) +
              (recorded ? " · Replay presentation, no new invocation" : "")
            }
          >
            <i />
            {name === "GPT" && model ? model : name}
          </span>
        ),
      )}
    </div>
  );
}
function Seed({
  episode,
  active,
  paused,
  onDone,
}: {
  episode: Episode;
  active: boolean;
  paused: boolean;
  onDone: () => void;
}) {
  const sequence = useSequence(active, paused, 4, episode.episode_id, 2100);
  const beat = sequence.step;
  useEffect(() => {
    if (active && sequence.done) onDone();
  }, [active, sequence.done, onDone]);
  const style =
    [
      "Cinematic realism",
      "Golden illustration",
      "Atmospheric silhouette",
      "Soft cinematic animation",
    ][episode.input.visual_style] ?? "Selected art direction";
  const messages = [
    "Planting the creative seed",
    `Target reel: ${episode.input.target_seconds} seconds`,
    `Visual direction: ${style}`,
    "Creative brief prepared · ready for Planner",
  ];
  return (
    <div className="seed-scene">
      <div className="seed-symbol" aria-hidden="true">
        <svg viewBox="0 0 220 180">
          <ellipse
            cx="110"
            cy="135"
            rx="85"
            ry="21"
            fill="currentColor"
            opacity=".09"
          />
          <path
            className="seed-root"
            d="M110 140Q90 153 82 160M110 140Q130 152 142 159"
          />
          <ellipse
            cx="110"
            cy="122"
            rx="12"
            ry="19"
            transform="rotate(24 110 122)"
            fill="currentColor"
          />
          <path className="seed-stem" d="M110 124Q96 85 115 47Q120 30 129 18" />
          <path
            className="seed-leaf"
            d="M114 63Q72 63 66 29Q97 23 114 63M118 47Q152 47 163 13Q127 20 118 47"
          />
        </svg>
      </div>
      <div className="seed-copy">
        <div className="eyebrow">YOUR CREATIVE SEED</div>
        <h3>{episode.question}</h3>
        <div className="seed-reveal">
          {beat < messages.length ? (
            <ProgressTitle text={messages[beat]} />
          ) : (
            <div className="seed-summary">
              {messages.slice(1).map((message) => (
                <p key={message}>{message}</p>
              ))}
            </div>
          )}
        </div>
        <div className="seed-progress">
          {messages.map((_, i) => (
            <i className={i <= beat ? "grown" : ""} key={i} />
          ))}
        </div>
      </div>
    </div>
  );
}
function ActivityScene({
  stage,
  events,
  recorded,
  outputReady,
  presentationStep,
  objectiveNumber,
  shotLabel,
}: {
  stage: StageId;
  events: Event[];
  recorded: boolean;
  outputReady: boolean;
  presentationStep?: number;
  objectiveNumber?: number;
  shotLabel?: string;
}) {
  const recent = eventsFor(stage, events);
  const last = recent.at(-1);
  const [title, action] = stageActions[stage];
  let detail = action;
  if (last?.kind === "model_activity") {
    detail = roleText[last.payload.role ?? ""] ?? action;
    if (
      last.payload.role === "image_generator" &&
      last.payload.phase === "started" &&
      recent.filter(
        (e) =>
          e.kind === "model_activity" &&
          e.payload.phase === "started" &&
          e.payload.role === "image_generator" &&
          e.payload.asset_id === last.payload.asset_id,
      ).length > 1
    )
      detail = `Generating another candidate for ${last.payload.asset_id ?? "this shot"}`;
    if (last.payload.phase === "failed") detail += " · failed";
  }
  if (last?.kind === "source_tool_activity")
    detail =
      last.payload.status === "refused"
        ? `${pretty(last.payload.tool)} · refused by research rules`
        : last.payload.phase === "started"
          ? `Calling ${pretty(last.payload.tool).replaceAll("_", " ")} through Viśvarūpa MCP`
          : `${pretty(last.payload.tool).replaceAll("_", " ")} · ${last.payload.phase === "failed" ? "failed" : "returned"}`;
  if (last?.kind === "validation_activity")
    detail = `Python script validation · attempt ${last.payload.attempt ?? 1} · ${last.payload.phase === "failed" ? (last.payload.status === "retry" ? "needs correction; retrying" : "requires review") : last.payload.phase === "completed" ? "passed" : "checking schema and verified quotes"}`;
  if (last?.kind === "visual_review")
    detail = `${shotLabel ?? last.payload.asset_id ?? "Image"} · ${last.payload.status === "needs_review" ? "Selected image flagged for review" : ["selected", "ready_for_review"].includes(last.payload.status ?? "") ? "Selected image ready for assembly" : "Image selection recorded"}`;
  if (last?.kind === "visual_candidate_review")
    detail = `${shotLabel ?? last.payload.asset_id ?? "Image"} · ${candidateVerdict(last) ?? "Image review returned"}`;
  if (last?.kind === "visual_asset_selected")
    detail = `${shotLabel ?? last.payload.asset_id ?? "Image"} · Selected image ready for assembly`;
  if (
    last?.kind === "model_activity" &&
    last.payload.role === "visual_reviewer"
  )
    detail = `GPT image validator reviewing ${shotLabel ?? "candidate"}`;
  if (last?.kind === "source_receipt") {
    const tool = pretty(last.payload.tool);
    const action =
      tool === "get_entity_network"
        ? "Expanding the entity knowledge graph"
        : tool === "get_verse"
          ? "Retrieving a verified verse"
          : tool === "search_canon"
            ? "Searching the scripture catalogue"
            : tool === "lookup_entities"
              ? "Discovering relevant entities"
              : `Retrieving ${tool.replaceAll("_", " ")} results`;
    detail = last.payload.error
      ? `${tool.replaceAll("_", " ")} · no result returned`
      : action;
  }
  if (last?.kind === "research_question_started")
    detail = objectiveNumber
      ? `Exploring Research Objective ${objectiveNumber}`
      : "Starting research on the active objective";
  if (last?.kind === "research_question_completed")
    detail = `Evidence assessment · ${pretty(last.payload.status).replaceAll("_", " ")}`;
  if (last?.kind === "planner_ready") detail = "Research objectives created";
  if (last?.kind === "image_candidate")
    detail = `${shotLabel ?? last.payload.asset_id ?? "Image"} · FLUX candidate returned for review`;
  if (
    last?.kind === "model_activity" &&
    last.payload.role === "image_generator" &&
    last.payload.phase === "started"
  ) {
    const attempt = recent.filter(
      (e) =>
        e.kind === "model_activity" &&
        e.payload.role === "image_generator" &&
        e.payload.phase === "started" &&
        e.payload.asset_id === last.payload.asset_id,
    ).length;
    detail =
      attempt > 1
        ? `FLUX generating replacement · ${shotLabel ?? last.payload.asset_id ?? "shot"}`
        : `FLUX generating ${shotLabel ?? last.payload.asset_id ?? "image"}`;
  }
  if (last?.kind === "speech_generated")
    detail = "Measured narration is available";
  if (last?.kind === "music_mix")
    detail =
      last.payload.phase === "started"
        ? "Mixing Still Water under the narration"
        : last.payload.phase === "failed"
          ? "Original reel ready; music playback available separately"
          : "Still Water mixed · original picture preserved";

  if (outputReady && stage !== "M2") {
    const ready: Partial<Record<StageId, string>> = {
      M3: "Script prepared · revealing its scenes",
      M4: "Storyboard prepared · revealing its shots",
      M5: "Azure Speech narration synthesized · waveform and timing measured",
      M6: "Selected images reviewed and ready for assembly",
      M7: "Remotion rendering completed · reel ready",
    };
    detail = ready[stage] ?? "Stage output is ready";
  }
  const flow =
    stage === "M5"
      ? [
          "Script + storyboard",
          "GPT voice director",
          "Azure Speech",
          "Measured audio",
        ]
      : stage === "M6"
        ? [
            "Storyboard + audio",
            "GPT visual director",
            "FLUX generation",
            "GPT review / repair",
          ]
        : stage === "M7"
          ? ["Audio + images", "Remotion", "Final reel"]
          : [];
  const currentService = service(last);
  const archiveTitles =
    stage === "M5"
      ? [
          "Approved script and storyboard enter the voice workflow",
          "GPT voice direction shapes narration and Sanskrit delivery",
          "Azure Speech synthesizes the directed narration",
          "Measured narration and waveform ready",
        ]
      : stage === "M7"
        ? [
            "Combining measured audio with the final image and verse sequence",
            "Remotion renders the assembled reel",
            "Final reel is ready to watch",
          ]
        : [];
  if (presentationStep !== undefined && archiveTitles.length)
    detail =
      archiveTitles[Math.min(presentationStep, archiveTitles.length - 1)];
  const node =
    presentationStep !== undefined && flow.length
      ? Math.min(presentationStep, flow.length - 1)
      : outputReady
        ? flow.length - 1
        : stage === "M5"
          ? currentService === "Azure Speech"
            ? 2
            : currentService === "GPT"
              ? 1
              : 0
          : stage === "M6"
            ? currentService === "FLUX"
              ? 2
              : last?.payload.role === "visual_reviewer" ||
                  last?.kind === "visual_review" ||
                  last?.kind === "visual_asset_selected" ||
                  last?.kind === "visual_candidate_review"
                ? 3
                : currentService === "GPT"
                  ? 1
                  : 0
            : stage === "M7"
              ? currentService === "Remotion"
                ? 1
                : -1
              : -1;
  return (
    <div
      className={
        "activity-scene" +
        (stage === "M2"
          ? " research-focus"
          : ["M5", "M6", "M7"].includes(stage)
            ? " production-focus"
            : "")
      }
      aria-live="polite"
    >
      <div
        className={"agent-orb " + (!outputReady ? "thinking" : "finished")}
        aria-hidden="true"
      >
        <i />
        <i />
        <i />
      </div>
      <div>
        <span className="eyebrow">
          {recorded ? "REPLAY · STAGE ACTIVITY" : "CURRENT ACTIVITY"}
        </span>
        <strong>
          {stage === "M2" && objectiveNumber
            ? `Researcher agent · Objective ${objectiveNumber}`
            : title}
        </strong>
        <div className="activity-credit">
          <ProgressTitle text={detail} />
        </div>
      </div>
      {flow.length > 0 && (
        <div className="component-flow">
          {flow.map((name, i) => (
            <React.Fragment key={name}>
              {i > 0 && <span className="flow-arrow">→</span>}
              <span className={"flow-node " + (node === i ? "active" : "")}>
                {name}
              </span>
            </React.Fragment>
          ))}
        </div>
      )}
    </div>
  );
}
function StagePanel({
  stage,
  questions,
  episode,
  events,
  approve,
  busy,
  active,
  outputReady,
  paused,
  onDone,
  onService,
  presentationComplete,
  displayStatus,
  savedReplay,
}: {
  stage: Stage;
  questions: ResearchQuestion[];
  episode: Episode;
  events: Event[];
  approve: () => void;
  busy: boolean;
  active: boolean;
  outputReady: boolean;
  paused: boolean;
  onDone: () => void;
  onService: (service: string | null) => void;
  presentationComplete: boolean;
  displayStatus: string;
  savedReplay: boolean;
}) {
  const meta = STAGES.find((s) => s.id === stage.id)!;
  const local = events.filter((e) => e.stage === stage.id);
  const recorded = episode.mode === "demo" || savedReplay;
  const archiveCount = stage.id === "M5" ? 4 : stage.id === "M7" ? 3 : 0;
  const archivePlayback = active && recorded && outputReady && archiveCount > 0;
  const archive = useSequence(
    archivePlayback,
    paused,
    archiveCount,
    episode.episode_id + stage.id,
    2600,
  );
  useEffect(() => {
    if (
      active &&
      (stage.id === "M5" || stage.id === "M7") &&
      outputReady &&
      (!recorded || archive.done)
    )
      onDone();
  }, [active, stage.id, outputReady, recorded, archive.done, onDone]);
  const stageEvents = eventsFor(stage.id, events);
  const last = stageEvents.at(-1);
  const boardStage = episode.stages.find((s) => s.id === "M4");
  const boardDoc = useArtifact(
    stage.id === "M6" && boardStage
      ? getArt(boardStage, "storyboard")
      : undefined,
  );
  const currentAsset = stageEvents.filter((e) => e.payload.asset_id).at(-1)
    ?.payload.asset_id;
  const matchingShots = arr(obj(boardDoc.doc).shots).flatMap((shot, i) =>
    shot.asset_id === currentAsset ? [i + 1] : [],
  );
  const shotLabel =
    currentAsset && matchingShots.length
      ? `${matchingShots.length === 1 ? "Shot" : "Shots"} ${matchingShots.join(", ")}`
      : currentAsset;
  let replayService: string | null = null;
  if (recorded && active) {
    if (["M1", "M3", "M4"].includes(stage.id) && !presentationComplete)
      replayService = "GPT";
    else if (stage.id === "M2") {
      replayService =
        last?.kind === "research_question_started" ||
        last?.kind === "research_question_completed"
          ? "GPT"
          : service(last);
    } else if (stage.id === "M5" && archivePlayback) {
      replayService =
        archive.step === 1 ? "GPT" : archive.step === 2 ? "Azure Speech" : null;
    } else if (stage.id === "M6" && !outputReady) {
      replayService =
        service(last) ?? (last?.kind === "stage_started" ? "GPT" : null);
    } else if (stage.id === "M7" && archivePlayback) {
      replayService = archive.step === 1 ? "Remotion" : null;
    } else replayService = service(last);
  }
  useEffect(() => {
    if (active) onService(replayService);
  }, [active, replayService, onService]);
  const defer =
    (active && !outputReady && ["M3", "M4", "M5", "M7"].includes(stage.id)) ||
    (archivePlayback && archive.step < archiveCount - 1);
  const shownStage = defer
    ? {
        ...stage,
        artifacts: [],
        status: stage.status === "complete" ? "running" : stage.status,
      }
    : stage;
  return (
    <section
      className={
        "stage-panel cinematic-stage " +
        (active ? "visible-stage" : "hidden-stage")
      }
      id={stage.id}
      data-stage={stage.id}
      data-episode-id={episode.episode_id}
      aria-hidden={!active}
    >
      <div className="stage-head">
        <div className="stage-mark">
          <Glyph id={stage.id} />
          <span>{stage.id} / 07</span>
        </div>
        <div className="stage-actions">
          <Badge status={displayStatus} />
        </div>
      </div>
      <h2>{meta.name}</h2>
      <p className="stage-description">{meta.description}</p>
      <div className="stage-content">
        {(!["M0", "M1", "M2", "M3", "M4"].includes(stage.id) ||
          (["M3", "M4"].includes(stage.id) && !outputReady)) && (
          <ActivityScene
            stage={stage.id}
            events={events}
            recorded={recorded}
            outputReady={
              outputReady &&
              (!archivePlayback || archive.step >= archiveCount - 1)
            }
            presentationStep={archivePlayback ? archive.step : undefined}
            shotLabel={shotLabel}
          />
        )}
        {stage.id === "M0" ? (
          <Seed
            episode={episode}
            active={active}
            paused={paused}
            onDone={onDone}
          />
        ) : stage.id === "M1" ? (
          <Planner
            stage={stage}
            questions={
              !active ||
              outputReady ||
              events.some((e) => e.kind === "planner_ready")
                ? questions
                : []
            }
            active={active}
            paused={paused}
            onDone={onDone}
          />
        ) : stage.id === "M2" ? (
          <Research
            stage={stage}
            events={local}
            questions={questions}
            recorded={recorded}
          />
        ) : stage.id === "M3" ? (
          <Script
            stage={shownStage}
            episode={episode}
            onApprove={approve}
            busy={busy}
            active={active}
            paused={paused}
            onDone={onDone}
            savedReplay={savedReplay}
          />
        ) : stage.id === "M4" ? (
          <Storyboard
            stage={shownStage}
            active={active}
            paused={paused}
            onDone={onDone}
          />
        ) : stage.id === "M5" ? (
          <AudioStage stage={shownStage} events={local} />
        ) : stage.id === "M6" ? (
          <Images
            stage={stage}
            events={local}
            episode={episode}
            revealing={active && !outputReady}
          />
        ) : (
          <Final
            stage={shownStage}
            episode={episode}
            savedReplay={savedReplay}
            active={active}
          />
        )}
      </div>
    </section>
  );
}
function Recorder({ onError }: { onError: (msg: string) => void }) {
  const recorder = useRef<MediaRecorder | null>(null);
  const [recording, setRecording] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const [includeMic, setIncludeMic] = useState(false);
  const [audioStatus, setAudioStatus] = useState("");
  async function start() {
    if (recording || preparing) return;
    if (
      !navigator.mediaDevices?.getDisplayMedia ||
      typeof MediaRecorder === "undefined"
    ) {
      onError(
        "Screen recording is unavailable in this browser. Use an external screen recorder.",
      );
      return;
    }
    setPreparing(true);
    setAudioStatus("");
    let display: MediaStream | null = null;
    let mic: MediaStream | null = null;
    let mixed: MediaStream | null = null;
    let context: AudioContext | null = null;
    const release = () => {
      display?.getTracks().forEach((t) => t.stop());
      mic?.getTracks().forEach((t) => t.stop());
      mixed?.getTracks().forEach((t) => t.stop());
      if (context && context.state !== "closed")
        void context.close().catch(() => {});
    };
    try {
      // Create/resume audio processing during the explicit Record Demo click.
      // Nothing is connected to local playback or uploaded.
      if (includeMic && typeof AudioContext !== "undefined") {
        context = new AudioContext();
        void context.resume().catch(() => {});
      }
      display = await navigator.mediaDevices.getDisplayMedia({
        video: true,
        audio: true,
      });
      if (includeMic) {
        try {
          mic = await navigator.mediaDevices.getUserMedia({
            audio: {
              echoCancellation: true,
              noiseSuppression: true,
              autoGainControl: true,
            },
          });
        } catch {
          setAudioStatus(
            "Microphone unavailable or denied. Recording shared tab audio only, if available.",
          );
        }
      }
      const tabTracks = display.getAudioTracks();
      const micTracks = mic?.getAudioTracks() ?? [];
      const audioTracks = [...tabTracks, ...micTracks];
      if (audioTracks.length > 1) {
        if (!context) throw new Error("Audio mixing unavailable");
        await context.resume();
        if (context.state !== "running")
          throw new Error("Audio mixing unavailable");
        const destination = context.createMediaStreamDestination();
        for (const track of audioTracks) {
          const input = context.createMediaStreamSource(
            new MediaStream([track]),
          );
          const gain = context.createGain();
          gain.gain.value = 0.75;
          input.connect(gain).connect(destination);
        }
        mixed = new MediaStream([
          ...display.getVideoTracks(),
          ...destination.stream.getAudioTracks(),
        ]);
      } else
        mixed = new MediaStream([...display.getVideoTracks(), ...audioTracks]);
      if (tabTracks.length && micTracks.length)
        setAudioStatus("Microphone + shared tab audio");
      else if (tabTracks.length)
        setAudioStatus(
          includeMic
            ? "Tab audio only · microphone unavailable"
            : "Shared tab audio",
        );
      else if (micTracks.length)
        setAudioStatus("Microphone only · tab audio was not shared");
      else
        setAudioStatus(
          "No audio captured · restart and select Share tab audio or microphone",
        );
      if (display.getVideoTracks().every((t) => t.readyState !== "live"))
        throw new Error("Screen sharing ended");
      const chunks: Blob[] = [];
      const mimeType = [
        "video/webm;codecs=vp9,opus",
        "video/webm;codecs=vp8,opus",
        "video/webm",
        "video/mp4",
      ].find((t) => MediaRecorder.isTypeSupported(t));
      const r = mimeType
        ? new MediaRecorder(mixed, { mimeType })
        : new MediaRecorder(mixed);
      recorder.current = r;
      r.ondataavailable = (e) => {
        if (e.data.size) chunks.push(e.data);
      };
      r.onstop = () => {
        release();
        setRecording(false);
        setAudioStatus("");
        recorder.current = null;
        if (!chunks.length) return;
        const type = r.mimeType || "video/webm";
        const url = URL.createObjectURL(new Blob(chunks, { type }));
        const a = document.createElement("a");
        a.href = url;
        a.download = `tao-demo.${type.includes("mp4") ? "mp4" : "webm"}`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      };
      r.onerror = () => {
        onError("Demo recording stopped unexpectedly.");
        if (r.state !== "inactive") r.stop();
      };
      display.getVideoTracks()[0]?.addEventListener("ended", () => {
        if (r.state !== "inactive") r.stop();
      });
      r.start(1000);
      setRecording(true);
    } catch {
      release();
      recorder.current = null;
      setAudioStatus("");
      onError(
        "Recording was not started. Choose the Tao browser tab, enable Share tab audio, and allow microphone access if selected.",
      );
    } finally {
      setPreparing(false);
    }
  }
  return (
    <div className="record-controls">
      {!recording && (
        <label
          className="record-mic"
          title="Add your spoken commentary to the downloaded demo."
        >
          <input
            type="checkbox"
            checked={includeMic}
            disabled={preparing}
            onChange={(e) => setIncludeMic(e.target.checked)}
          />{" "}
          Mic commentary
        </label>
      )}
      <button
        type="button"
        className={"record-demo " + (recording ? "recording" : "")}
        disabled={preparing}
        onClick={() => (recording ? recorder.current?.stop() : void start())}
      >
        <i />{" "}
        {recording
          ? "Stop & download demo"
          : preparing
            ? "Choose screen…"
            : "Record Demo"}
      </button>
      {audioStatus && (
        <span className="record-audio-status" role="status">
          {audioStatus}
        </span>
      )}
    </div>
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
    [paused, setPaused] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [question, setQuestion] = useState(""),
    [duration, setDuration] = useState(90),
    [style, setStyle] = useState(2),
    [scale, setScale] = useState(0.5),
    [paid, setPaid] = useState(false),
    [mode, setMode] = useState<"demo" | "live">("demo");
  const [savedReplayId, setSavedReplayId] = useState<string | null>(null);
  const [playbackVersion, setPlaybackVersion] = useState(0);
  const savedSources = list.filter(
    (row) => row.status === "complete" && row.next_stage === null,
  );
  const selectedSaved =
    mode === "demo"
      ? savedSources.find((row) => question === "saved:" + row.episode_id)
      : undefined;
  const replayingSaved =
    !!episode &&
    episode.status === "complete" &&
    savedReplayId === episode.episode_id;
  const cursor = useRef(0),
    createKey = useRef<string | null>(null),
    requestFingerprint = useRef(""),
    newEpisode = useRef<string | null>(null);
  const [shownEvents, setShownEvents] = useState(0);
  const [presented, setPresented] = useState<StageId | null>(null);
  const [headerService, setHeaderService] = useState<{
    stage: StageId;
    name: string | null;
  } | null>(null);
  const scriptStage = episode?.stages.find((s) => s.id === "M3");
  const scriptReview = useArtifact(
    scriptStage && getArt(scriptStage, "review"),
  );
  const archivedModel = obj(scriptReview.doc).model;
  const knownModel =
    typeof archivedModel === "string" && archivedModel !== "scripted"
      ? archivedModel
      : undefined;
  const { questions, hasPlan } = useResearchPlan(episode, events);
  const displayedStages = (episode?.stages ?? []).map((stage) => {
    if (stage.id === "M2" && !hasPlan && stage.status === "running")
      return { ...stage, status: "pending" };
    if (stage.id !== "M1") return stage;
    const research = episode?.stages.find((s) => s.id === "M2");
    const status = hasPlan
      ? "complete"
      : research?.status === "failed" || research?.status === "needs_review"
        ? research.status
        : stage.status === "failed"
          ? "failed"
          : stage.status !== "pending"
            ? "running"
            : "pending";
    return { ...stage, status };
  });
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
        const initialMode = c.supported_modes?.includes("demo")
          ? "demo"
          : c.mode;
        setMode(initialMode);
        if (initialMode === "demo") {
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
    setActive("M0");
    setShownEvents(0);
    setPresented(null);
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
    setPresented(null);
    setHeaderService(null);
    setShownEvents(0);
    setActive(stage);
  };
  const queuedEvents = eventsFor(active, events);
  const visibleEvents =
    follow && newEpisode.current === episode?.episode_id
      ? queuedEvents.slice(0, shownEvents)
      : queuedEvents;
  const activeStage = displayedStages.find((s) => s.id === active);
  // Preserve true backend state for dispatch and artifacts. These separate
  // presentation statuses describe what the viewer has actually seen.
  const walkthrough = follow && newEpisode.current === episode?.episode_id;
  const viewingIndex = STAGES.findIndex((s) => s.id === active);
  function presentationStatus(stage: Stage) {
    if (!walkthrough || ["failed", "needs_review"].includes(stage.status))
      return stage.status;
    const index = STAGES.findIndex((s) => s.id === stage.id);
    if (index > viewingIndex) return "pending";
    if (index < viewingIndex) return stage.status;
    if (stage.status !== "complete" && stage.status !== "awaiting_approval")
      return stage.status;
    if (stage.id === "M3" && presented === "M3" && !episode?.approved)
      return "awaiting_approval";
    if (stage.id === "M7" && presented === "M7" && outputReady)
      return stage.status;
    return "presenting_results";
  }
  const outputReady =
    (!follow ||
      newEpisode.current !== episode?.episode_id ||
      shownEvents >= queuedEvents.length) &&
    (activeStage?.status === "complete" ||
      activeStage?.status === "awaiting_approval" ||
      episode?.next_stage === null ||
      (active === "M3" && !!episode?.approval));
  useEffect(() => {
    // The last polled episode can briefly belong to the previous selection.
    // Never let its completed stage jump a newly accepted draft to the end.
    if (!episode || episode.episode_id !== id || !follow || paused) return;
    if (newEpisode.current !== episode.episode_id) {
      const target =
        episode.status === "awaiting_approval"
          ? "M3"
          : episode.next_stage === "M2" && !hasPlan
            ? "M1"
            : (episode.next_stage ?? "M7");
      if (active !== target) goto(target);
      return;
    }
    if (shownEvents < queuedEvents.length) {
      const next = queuedEvents[shownEvents];
      const previous = queuedEvents[shownEvents - 1];
      const delay =
        previous?.kind === "visual_candidate_review" &&
        previous.payload.status === "critic_reject"
          ? 3000
          : next.kind === "research_question_started"
            ? 1250
            : next.kind === "research_question_completed"
              ? 1800
              : next.kind === "source_receipt"
                ? 850
                : 1600;
      const timer = setTimeout(() => setShownEvents((n) => n + 1), delay);
      return () => clearTimeout(timer);
    }
    if (
      !outputReady ||
      active === "M7" ||
      (active === "M3" && !episode.approved) ||
      (["M0", "M1", "M3", "M4", "M5"].includes(active) && presented !== active)
    )
      return;
    if (episode.safe_error && active === episode.next_stage) return;
    const holds: Record<StageId, number> = {
      M0: 0,
      M1: 2500,
      M2: 4000,
      M3: 2600,
      M4: 3000,
      M5: 5500,
      M6: 10000,
      M7: 0,
    };
    const timer = setTimeout(
      () => goto(STAGES[STAGES.findIndex((x) => x.id === active) + 1].id),
      holds[active],
    );
    return () => clearTimeout(timer);
  }, [
    id,
    episode?.episode_id,
    episode?.next_stage,
    episode?.status,
    episode?.approved,
    episode?.safe_error,
    follow,
    paused,
    active,
    shownEvents,
    queuedEvents.length,
    outputReady,
    hasPlan,
    questions.length,
    presented,
  ]);
  function chooseMode(next: "demo" | "live") {
    if (!(config?.supported_modes ?? [config?.mode]).includes(next)) return;
    setMode(next);
    setPaid(false);
    setQuestion(next === "demo" ? (config?.demo_questions[0] ?? "") : "");
    setDuration(next === "demo" ? 15 : 90);
    setScale(next === "demo" ? 0.25 : 0.5);
  }
  async function create(e: React.FormEvent) {
    e.preventDefault();
    if (!config || busy) return;
    if (mode === "demo" && question.startsWith("saved:")) {
      if (!selectedSaved) {
        setError(
          "That saved episode is no longer complete or available. Choose another Replay.",
        );
        return;
      }
      setError("");
      newEpisode.current = selectedSaved.episode_id;
      setSavedReplayId(selectedSaved.episode_id);
      setPlaybackVersion((n) => n + 1);
      if (selectedSaved.episode_id !== id) {
        setEpisode(null);
        setEvents([]);
        setId(selectedSaved.episode_id);
      }
      goto("M0");
      setPaused(false);
      setFollow(true);
      return; // only GETs to the existing owner-owned episode; never launch or pay for a job
    }
    setSavedReplayId(null);
    setBusy(true);
    setError("");
    const body = {
      question,
      target_seconds: duration,
      visual_style: style,
      preview_scale: scale,
      mode,
      draft_paid_authorized: mode === "live" && paid,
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
      newEpisode.current = s.episode_id;
      setEpisode(null);
      setEvents([]);
      setId(s.episode_id);
      goto("M0");
      setPaused(false);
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
    if (!episode?.approval || busy || replayingSaved) return;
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
  const completed = displayedStages.filter(
    (s) => presentationStatus(s) === "complete",
  ).length;
  return (
    <main className="studio">
      <header>
        <div className="wordmark">
          <span className="logo" aria-hidden="true">
            T
          </span>
          <div>
            <strong>TAO · SŪTRADHĀRA</strong>
            <small>SEED TO REEL</small>
          </div>
        </div>
        <div className="header-right">
          <span className="mode">
            {config
              ? replayingSaved
                ? "SAVED REPLAY · NO PAID CALLS"
                : mode === "live"
                  ? "PRIVATE LIVE STUDIO"
                  : "RECORDED DEMO · NO PAID CALLS"
              : "CONNECTING"}
          </span>
          <Recorder onError={setError} />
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
              Plant a seed.
              <br />
              Create a reel.
            </h1>
            <p>A cinematic journey through philosophy.</p>
          </div>
          <div className="pipeline-nav">
            <div className="rail-title">
              <div className="eyebrow">PIPELINE</div>
              <span>{completed}/8</span>
            </div>
            <nav aria-label="Pipeline stages">
              {STAGES.map((meta) => {
                const state = displayedStages.find((s) => s.id === meta.id);
                return (
                  <React.Fragment key={meta.id}>
                    <button
                      disabled={!episode}
                      onClick={() => {
                        setFollow(false);
                        goto(meta.id);
                      }}
                      className={
                        "rail-item " +
                        (active === meta.id ? "current " : "") +
                        statusClass(
                          state ? presentationStatus(state) : "pending",
                        )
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
                    {meta.id === "M3" && (
                      <div
                        className={
                          "rail-approval " +
                          (episode?.approved
                            ? "granted"
                            : episode?.approval
                              ? "awaiting"
                              : "")
                        }
                      >
                        <span aria-hidden="true">
                          {episode?.approved ? "✓" : "◆"}
                        </span>
                        <span>
                          Human approval{" "}
                          <small>
                            {episode?.approved
                              ? "Approved"
                              : episode?.approval
                                ? "Review required"
                                : "Before production"}
                          </small>
                        </span>
                      </div>
                    )}
                  </React.Fragment>
                );
              })}
            </nav>
          </div>
          {(config?.supported_modes?.length ?? 0) > 1 && (
            <div className="mode-selector" aria-label="Generation mode">
              <button
                type="button"
                aria-pressed={mode === "demo"}
                onClick={() => chooseMode("demo")}
                disabled={busy}
              >
                Replay <small>No paid calls</small>
              </button>
              <button
                type="button"
                aria-pressed={mode === "live"}
                onClick={() => chooseMode("live")}
                disabled={busy}
              >
                Live <small>Uses AI services</small>
              </button>
            </div>
          )}
          <form onSubmit={create} className="new-episode">
            <label htmlFor="question">Your creative seed</label>
            {mode === "demo" && config ? (
              <select
                id="question"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
              >
                <optgroup label="Original recorded examples">
                  {config.demo_questions.map((q) => (
                    <option key={q}>{q}</option>
                  ))}
                </optgroup>
                {savedSources.length > 0 && (
                  <optgroup label="Your completed episodes">
                    {savedSources.map((row) => (
                      <option
                        key={row.episode_id}
                        value={"saved:" + row.episode_id}
                      >
                        {row.question} ·{" "}
                        {row.mode === "live"
                          ? "saved live run"
                          : "saved Replay"}
                      </option>
                    ))}
                  </optgroup>
                )}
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
            {selectedSaved ? (
              <p className="fine">
                Original completed episode · existing script, media and events ·
                no new jobs or paid calls.
              </p>
            ) : mode === "demo" && config?.recorded_samples?.[question] ? (
              <p className="fine">
                Original recorded review · {config.recorded_samples[question]}s
                · Atmospheric · no new model calls
              </p>
            ) : (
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
            )}
            {mode === "live" && (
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
                (mode === "live" && !paid)
              }
            >
              {busy
                ? "Working…"
                : selectedSaved
                  ? "Start saved Replay →"
                  : "Start draft →"}
            </button>
          </form>
          {activeStage && (
            <details className="sidebar-diagnostics">
              <summary>Diagnostics (optional)</summary>
              <RawArtifacts stage={activeStage} />
              {activeStage.warnings.map((w, i) => (
                <p className="fine" key={i}>
                  {w}
                </p>
              ))}
            </details>
          )}
          <div className="history">
            <div className="eyebrow">RECENT EPISODES</div>
            {list.slice(0, 10).map((s) => (
              <button
                className={s.episode_id === id ? "selected" : ""}
                key={s.episode_id}
                onClick={() => {
                  setSavedReplayId(null);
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
          <div className="walkthrough-bar">
            <button
              type="button"
              className="playback-control"
              onClick={() => {
                if (!follow) {
                  newEpisode.current = episode?.episode_id ?? null;
                  setFollow(true);
                  setPaused(false);
                } else setPaused((p) => !p);
              }}
              aria-label={
                follow && !paused ? "Pause walkthrough" : "Resume walkthrough"
              }
            >
              {follow && !paused ? "Ⅱ Pause" : "▶ Resume"}
            </button>
            {episode && (
              <button
                type="button"
                className="playback-control"
                onClick={() => {
                  newEpisode.current = episode.episode_id;
                  if (episode.status === "complete")
                    setSavedReplayId(episode.episode_id);
                  setPlaybackVersion((n) => n + 1);
                  goto("M0");
                  setFollow(true);
                  setPaused(false);
                }}
              >
                Restart walkthrough
              </button>
            )}
            {episode && (
              <ServiceRail
                events={visibleEvents}
                stage={active}
                recorded={episode.mode === "demo" || replayingSaved}
                replayService={
                  headerService?.stage === active ? headerService.name : null
                }
                recordedModel={knownModel}
              />
            )}
          </div>
          {episode?.safe_error && (
            <div className="alert">
              Pipeline stopped: {pretty(episode.safe_error)}. Earlier committed
              outputs remain available.
            </div>
          )}
          <div
            className={
              "reels cinematic-canvas " + (paused ? "presentation-paused" : "")
            }
          >
            {episode && episode.episode_id === id ? (
              displayedStages.map((s) => (
                <StagePanel
                  key={episode.episode_id + s.id + playbackVersion}
                  stage={s}
                  questions={questions}
                  episode={episode}
                  events={s.id === active ? visibleEvents : events}
                  approve={approve}
                  busy={busy}
                  active={s.id === active}
                  outputReady={s.id === active ? !!outputReady : true}
                  paused={paused}
                  onDone={() => setPresented(s.id)}
                  presentationComplete={presented === s.id}
                  displayStatus={presentationStatus(s)}
                  savedReplay={replayingSaved}
                  onService={(name) =>
                    setHeaderService((prev) =>
                      prev?.stage === s.id && prev.name === name
                        ? prev
                        : { stage: s.id, name },
                    )
                  }
                />
              ))
            ) : (
              <div className="welcome">
                <div className="orbit">
                  <span aria-hidden="true">T</span>
                </div>
                <div className="eyebrow">THE STUDIO IS READY</div>
                <h2>
                  Plant a seed.
                  <br />
                  Watch a reel grow.
                </h2>
                <p>
                  Start a draft to watch a philosophical idea become a
                  source-grounded reel.
                </p>
              </div>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
