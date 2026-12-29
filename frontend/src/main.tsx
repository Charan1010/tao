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
    name: "Question",
    verb: "Begin",
    description: "One question becomes an episode with its own identity.",
    input: "Question and creative settings",
    output: "Reserved episode",
  },
  {
    id: "M1",
    name: "Planner",
    verb: "Plan",
    description:
      "Break the question into a focused sequence of research objectives.",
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
  const beats = arr(d.story_beats);
  const preview = beats.find((b) => b.quote_reveal) ?? beats[0];
  const renderBeat = (beat: Doc, i: number) => (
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
  );
  return (
    <div className="script">
      <h3>{pretty(d.title)}</h3>
      <p className="through">{pretty(d.through_line)}</p>
      {!episode.approved ? (
        beats.map(renderBeat)
      ) : (
        <>
          {preview && renderBeat(preview, 0)}
          <details className="artifacts">
            <summary>Read the complete script · {beats.length} beats</summary>
            {beats.map(renderBeat)}
          </details>
        </>
      )}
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
  question,
}: {
  stage: Stage;
  questions: ResearchQuestion[];
  question: string;
}) {
  const catalog = useArtifact(getArt(stage, "catalog"));
  const corpora = arr(obj(obj(catalog.doc).overview).corpora);
  return (
    <div className="plan">
      <div className="planner-context">
        <span className="eyebrow">PLANNER CONTEXT</span>
        <p>{question}</p>
        {corpora.length > 0 && (
          <>
            <small>Available sources via Viśvarūpa</small>
            <div className="source-pills">
              {corpora.map((source, i) => (
                <span key={i}>{pretty(source.title)}</span>
              ))}
            </div>
          </>
        )}
      </div>
      {questions.length ? (
        <>
          <div className="eyebrow">
            RESEARCH PLAN · {questions.length} QUESTIONS
          </div>
          {questions.map((q, i) => (
            <article key={q.id} className="question-card">
              <span className="question-number">
                {String(i + 1).padStart(2, "0")}
              </span>
              <p>{q.objective}</p>
            </article>
          ))}
        </>
      ) : (
        <Empty stage={stage} />
      )}
    </div>
  );
}
function Research({
  stage,
  events,
  questions,
}: {
  stage: Stage;
  events: Event[];
  questions: ResearchQuestion[];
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
  const [replayCount, setReplayCount] = useState<number | null>(null);
  useEffect(() => setReplayCount(null), [selected]);
  useEffect(() => {
    if (replayCount === null || replayCount >= results.length) return;
    const timer = setTimeout(
      () => setReplayCount((n) => (n === null ? null : n + 1)),
      480,
    );
    return () => clearTimeout(timer);
  }, [replayCount, results.length]);
  const visibleResults =
    replayCount === null ? results : results.slice(0, replayCount);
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
      (report?.status != null
        ? pretty(report.status)
        : starts.some((e) => e.payload.question_id === q.id)
          ? "researching"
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
                <span>Q{String(i + 1).padStart(2, "0")}</span>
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
            {current.id.toUpperCase()} ·{" "}
            {statusFor(current).replaceAll("_", " ")}
          </div>
          <h3>{current.objective}</h3>
        </div>
      )}
      {!hasScope && unscoped.length > 0 && (
        <p className="fine">
          Combined graph from this earlier episode; its receipts were not
          assigned to individual questions.
        </p>
      )}
      {results.length > 1 && (
        <div className="replay-receipts">
          <button
            onClick={() => setReplayCount(replayCount === null ? 1 : null)}
          >
            {replayCount === null
              ? "Replay recorded discoveries"
              : "Show all discoveries"}
          </button>
          {replayCount !== null && (
            <small>
              {Math.min(replayCount, results.length)}/{results.length} recorded
              source events
            </small>
          )}
        </div>
      )}
      <div className="research-grid">
        <Graph key={selected ?? "all"} events={visibleResults} />
        <div className="research-index">
          <div className="eyebrow">SOURCE DISCOVERIES</div>
          <h3>Discovered verse loci</h3>
          {verses.length ? (
            <ul>
              {verses.map((v) => {
                const preview = visibleResults
                  .filter(
                    (e) => e.payload.locus === v.id && e.payload.verse_preview,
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
          <h3>
            Research index <small>{entities.length}</small>
          </h3>
          {entities.length ? (
            <ul>
              {entities.map((entity) => (
                <li key={entity.id}>
                  <strong>{entity.label}</strong>
                  <small>{entity.kind}</small>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">Entities appear as the graph expands.</p>
          )}
        </div>
      </div>
      {Boolean(doc) && (
        <div className="evidence-summary">
          <div className="eyebrow">EVIDENCE HANDOFF</div>
          <h3>
            {evidence.length} verified quotation
            {evidence.length !== 1 ? "s" : ""}
          </h3>
          {d.sufficient === false && (
            <p className="muted">
              Research returned partial evidence. Some objectives could not be
              fully supported.
            </p>
          )}
          <details className="artifacts">
            <summary>Review verified evidence and findings</summary>
            {reports.map((r, i) => (
              <article className="beat" key={i}>
                <strong>{pretty(r.objective)}</strong>
                {Array.isArray(r.findings) &&
                  r.findings.map((f, j) => <p key={j}>{pretty(f)}</p>)}
              </article>
            ))}
            {evidence.map((e, i) => (
              <VerifiedVerse key={i} quote={e} />
            ))}
            <details>
              <summary>Technical evidence handoff</summary>
              <JsonValue value={handoff} />
            </details>
          </details>
        </div>
      )}
    </div>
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
        const shot = (
          <article className="shot">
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
        return i === 0 ? (
          <div key={i}>{shot}</div>
        ) : (
          <details className="additional-shot" key={i}>
            <summary>
              Shot {i + 1} · {pretty(s.visual_role ?? s.media_type ?? "scene")}
            </summary>
            {shot}
          </details>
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
function Images({
  stage,
  events,
  episode,
}: {
  stage: Stage;
  events: Event[];
  episode: Episode;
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
  const sequence: { shot: Doc; asset: Artifact | undefined }[] = shots.length
    ? shots.map((s) => ({
        shot: s,
        asset: assets.find((a) => a.role === "asset_" + s.asset_id),
      }))
    : assets.map((asset) => ({ shot: { shot_id: asset.role }, asset }));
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
        {sequence.map(({ shot, asset }, i) => {
          const overlay = obj(shot.verse_overlay);
          const quote = obj(overlay.source);
          const verse =
            shot.visual_role === "verse_card" ||
            shot.media_kind === "programmatic_card";
          const hasCandidate = events.some(
            (e) =>
              e.kind === "image_candidate" &&
              e.payload.asset_id === shot.asset_id,
          );
          return (
            <article
              key={pretty(shot.shot_id) || i}
              className={verse ? "verse-shot" : ""}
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
              ) : asset ? (
                <img
                  src={asset.url}
                  alt={pretty(shot.shot_id ?? asset.role)}
                  loading="lazy"
                />
              ) : (
                <div className="shot-pending">
                  <Glyph id="M6" />
                  <strong>
                    {hasCandidate
                      ? "Candidate returned"
                      : shot.asset_status
                        ? pretty(shot.asset_status).replaceAll("_", " ")
                        : "Awaiting image"}
                  </strong>
                  <small>
                    {hasCandidate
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
function Final({ stage, episode }: { stage: Stage; episode: Episode }) {
  const video = getArt(stage, "video");
  const { doc } = useArtifact(getArt(stage, "render_report"));
  const report = obj(doc);
  return video ? (
    <div className="final">
      <div className="reel-screen">
        <video controls playsInline preload="metadata" src={video.url} />
      </div>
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
          {episode.mode === "demo"
            ? stage.warnings.some((w) => w.includes("Original recorded review"))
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
function ModelActivity({ stage, events }: { stage: StageId; events: Event[] }) {
  const calls = new Map<string, Event>();
  for (const e of events) {
    if (e.kind !== "model_activity" || !e.payload.call_id) continue;
    const planner = e.payload.role === "planner";
    if (stage === "M1" ? !planner : e.stage !== stage || planner) continue;
    calls.set(e.payload.call_id, e);
  }
  const recent = [...calls.values()].slice(-4);
  if (!recent.length) return null;
  return (
    <div className="model-activity" aria-label="Recorded model activity">
      <div className="eyebrow">MODEL & TOOL ACTIVITY</div>
      {recent.map((e) => (
        <div className="model-row" key={e.payload.call_id}>
          <div>
            <strong>{pretty(e.payload.role).replaceAll("_", " ")}</strong>
            <small>
              {[e.payload.provider, e.payload.model]
                .filter(Boolean)
                .join(" · ")}
              {e.payload.asset_id && " · " + e.payload.asset_id}
            </small>
          </div>
          <span className={"activity-phase " + e.payload.phase}>
            {e.payload.phase === "started" ? "In progress" : e.payload.phase}
          </span>
        </div>
      ))}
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
}: {
  stage: Stage;
  questions: ResearchQuestion[];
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
      {Number(stage.id.slice(1)) >= 5 && (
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
      )}
      <div className="stage-content">
        {stage.id !== "M0" && (
          <div className="stage-tools">
            <span>
              {episode.mode === "demo"
                ? "Recorded / replay path"
                : "Pipeline design"}
            </span>
            <p>
              {
                {
                  M1: "Question → GPT-4.1 Mini Planner → research questions",
                  M2: "Researcher LLM ↔ Viśvarūpa MCP → cited evidence",
                  M3: "Evidence → Scriptwriter LLM → human review",
                  M4: "Approved script → storyboarding LLM → shot directions",
                  M5: "Storyboard → Azure Speech → measured audio",
                  M6: "GPT-4.1 Mini (visual direction) → FLUX (image candidate) → GPT-4.1 Mini (review / repair if needed)",
                  M7: "Selected media + measured timings → Remotion → reel",
                }[stage.id]
              }
            </p>
          </div>
        )}
        <ModelActivity stage={stage.id} events={events} />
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
          <Planner
            stage={stage}
            questions={questions}
            question={episode.question}
          />
        ) : stage.id === "M2" ? (
          <Research stage={stage} events={local} questions={questions} />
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
          <Images stage={stage} events={local} episode={episode} />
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
    [paid, setPaid] = useState(false),
    [mode, setMode] = useState<"demo" | "live">("demo");
  const cursor = useRef(0),
    createKey = useRef<string | null>(null),
    requestFingerprint = useRef(""),
    scroll = useRef<HTMLDivElement>(null),
    lastStage = useRef<StageId | null>(null),
    newEpisode = useRef<string | null>(null),
    plannerShown = useRef(false);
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
    lastStage.current = null;
    plannerShown.current = false;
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
        : episode.next_stage === "M2" && !hasPlan
          ? "M1"
          : (episode.next_stage ?? "M7");
    if (
      hasPlan &&
      !plannerShown.current &&
      newEpisode.current === episode.episode_id
    ) {
      lastStage.current = "M1";
      goto("M1");
      const timer = setTimeout(() => {
        plannerShown.current = true;
        lastStage.current = target;
        goto(target);
      }, 5000);
      return () => clearTimeout(timer);
    }
    if (lastStage.current !== target) {
      lastStage.current = target;
      goto(target);
    }
  }, [episode?.next_stage, episode?.status, follow, hasPlan]);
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
  const completed = displayedStages.filter(
    (s) => s.status === "complete",
  ).length;
  return (
    <main className="studio">
      <header>
        <div className="wordmark">
          <span className="logo" aria-hidden="true">
            T
          </span>
          <div>
            <strong>TAO</strong>
            <small>QUESTION TO REEL</small>
          </div>
        </div>
        <div className="header-right">
          <span className="mode">
            {config
              ? mode === "live"
                ? "PRIVATE LIVE STUDIO"
                : "RECORDED DEMO · NO PAID CALLS"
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
              From question
              <br />
              to reel.
            </h1>
            <p>
              Create a source-grounded philosophy video, one stage at a time.
            </p>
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
            <label htmlFor="question">One question</label>
            {mode === "demo" && config ? (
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
            {mode === "demo" && config?.recorded_samples?.[question] ? (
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
              {busy ? "Working…" : "Start draft →"}
            </button>
          </form>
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
              displayedStages.map((s) => (
                <StagePanel
                  key={episode.episode_id + s.id}
                  stage={s}
                  questions={questions}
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
                  Your question.
                  <br />
                  Your next reel.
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
