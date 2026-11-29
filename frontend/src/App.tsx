import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  api,
  initialRange,
  names,
  number,
  shortUnit,
  type Period,
  type Coverage,
  type Evidence,
  type Snapshot,
  type Insight,
} from "./data";
import "./style.css";

type Health = { coverage: Coverage; sync_repo: string; ai_configured: boolean };
const message = (e: unknown) =>
  e instanceof Error ? e.message : "Request failed.";
function PhaseChart({ evidence }: { evidence: Evidence[] }) {
  const rows = evidence.filter((e) => e.id === "wait" || e.id === "tail");
  const max = Math.max(
    1,
    ...rows.flatMap((e) => [e.current ?? 0, e.previous ?? 0]),
  );
  return (
    <section className="panel chart">
      <header>
        <h2>Time in review</h2>
        <small>Median hours</small>
      </header>
      <div className="legend">
        <span>Current period</span>
        <span>Previous period</span>
      </div>
      {rows.map((e) => (
        <div className="phase" key={e.id}>
          <h3>{names[e.id]}</h3>
          {(["current", "previous"] as const).map((k) => (
            <div className="barrow" key={k} aria-label={k}>
              <div className="track">
                <div
                  className={k}
                  style={{ width: ((e[k] ?? 0) / max) * 100 + "%" }}
                />
              </div>
              <b>{number(e[k])} h · {e[`${k}_n`]} reviewed</b>
            </div>
          ))}
        </div>
      ))}
      <p className="note">
        First-review wait starts at PR creation and includes draft time.
        Small samples can be dominated by individual PRs.
      </p>
    </section>
  );
}

function App() {
  const [health, setHealth] = useState<Health | null>(null),
    [snap, setSnap] = useState<Snapshot | null>(null);
  const [dates, setDates] = useState<Period>({ start: "", end: "" }),
    [ai, setAI] = useState<Insight | null>(null);
  const [busy, setBusy] = useState("Loading"),
    [error, setError] = useState(""),
    [aiError, setAIError] = useState("");
  async function load(p: Period) {
    const data = await api<Snapshot>("/api/metrics?" + new URLSearchParams(p));
    setSnap(data);
    setAI(null);
    setAIError("");
    setDates(p);
  }
  async function refresh() {
    const h = await api<Health>("/health");
    setHealth(h);
    await load(initialRange(h.coverage));
  }
  async function action(label: string, fn: () => Promise<void>) {
    setBusy(label);
    setError("");
    try {
      await fn();
    } catch (e) {
      if (label === "Generating") setAIError(message(e));
      else setError(message(e));
    } finally {
      setBusy("");
    }
  }
  useEffect(() => {
    void action("Loading", refresh);
  }, []);
  const info = snap?.coverage ?? health?.coverage;
  const locked = !!busy;
  async function generate() {
    if (!snap) return;
    setAIError("");
    const r = await api<Insight>("/api/insights", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...snap.period, snapshot_id: snap.snapshot_id }),
    });
    if (r.snapshot_id === snap.snapshot_id) setAI(r);
  }
  return (
    <>
      <nav>
        <div className="wrap navinner">
          <strong>
            <i aria-hidden="true">∿</i> DevPulse
          </strong>
          <span>Repository analytics</span>
        </div>
      </nav>
      <main className="wrap">
        <div className="intro">
          <div>
            <small>{info?.repo ?? "Repository"}</small>
            <h1>Review flow</h1>
          </div>
          <button
            disabled={locked}
            title={"Fetch " + (health?.sync_repo ?? "configured repository")}
            onClick={() =>
              action("Syncing", async () => {
                await api("/api/sync", { method: "POST" });
                await refresh();
              })
            }
          >
            {busy === "Syncing" ? "Syncing…" : "↻  Sync GitHub"}
          </button>
        </div>
        <div className="filters">
          <div>
            <b className="source">
              {info?.source === "fixture"
                ? "Demo fixture"
                : info
                  ? "GitHub data"
                  : "Connecting"}
            </b>
            <span>
              {info ? "Snapshot · " + info.synced_at.slice(0, 10) + " UTC" : ""}
            </span>
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void action("Loading", () => load(dates));
            }}
          >
            {(["start", "end"] as const).map((k) => (
              <label key={k}>
                {k === "start" ? "Start" : "End (exclusive)"}
                <input
                  required
                  type="date"
                  disabled={locked}
                  value={dates[k]}
                  onChange={(e) => setDates({ ...dates, [k]: e.target.value })}
                />
              </label>
            ))}
            <button disabled={locked}>Apply</button>
          </form>
        </div>
        {error && (
          <p role="alert">
            {error}{" "}
            <button
              disabled={locked}
              onClick={() => action("Loading", refresh)}
            >
              Reload
            </button>
          </p>
        )}
        {busy && <p role="status">{busy}…</p>}
        {snap && (
          <>
            <header className="section">
              <h2>Delivery metrics</h2>
              <small>
                {snap.period.start} – {snap.period.end} · UTC, end exclusive
              </small>
            </header>
            {snap.evidence[0].current === 0 && (
              <p>No merged pull requests in this period.</p>
            )}
            <div className="cards">
              {snap.evidence.map((e) => (
                <article key={e.id}>
                  <h3>{names[e.id]}</h3>
                  <div className="value">
                    {number(e.current)}
                    <em>{shortUnit(e.unit)}</em>
                  </div>
                  <p>
                    <b>
                      {e.delta === null
                        ? "—"
                        : (e.delta > 0 ? "+" : "") +
                          number(e.delta) +
                          (e.unit === "%" ? " pp" : shortUnit(e.unit))}
                    </b>{" "}
                    vs previous
                  </p>
                  {(e.id === "wait" || e.id === "tail") && (
                    <p>{e.current_n} reviewed PRs now · {e.previous_n} previously</p>
                  )}
                </article>
              ))}
            </div>
            <p className="context">
              Compared with {snap.previous.start} – {snap.previous.end} ·{" "}
              {number(snap.evidence[0].previous)} merged PRs
            </p>
            <div className="analysis">
              <PhaseChart evidence={snap.evidence} />
              <section className="panel insight">
                <header>
                  <h2>PR insights</h2>
                  <small>{ai?.model === "codex" ? "Codex" : ai && !ai.model ? "Local assessment" : "OpenAI"}</small>
                </header>
                {ai ? (
                  <>
                    <p>{ai.narrative}</p>
                    <h3>{ai.hypothesis ?? "Insufficient evidence"}</h3>
                    <p>
                      Evidence strength · {ai.confidence} (heuristic)<br />
                      {ai.confidence_basis}
                    </p>
                    <p>{ai.limitation}</p>
                    <p>
                      <b>Investigate</b> · {ai.investigation}
                    </p>
                    <details>
                      <summary>Evidence chain</summary>
                      {ai.evidence.map((e) => (
                        <p key={e.id}>
                          {names[e.id]} · {number(e.previous)} →{" "}
                          {number(e.current)} {e.unit} (samples {e.previous_n} →{" "}
                          {e.current_n})
                        </p>
                      ))}
                    </details>
                  </>
                ) : (
                  <>
                    <p>
                      Explore changes in PR activity across both periods. When
                      reviews are sparse, the analysis uses merge counts and PR cycle time.
                    </p>
                    <button
                      disabled={locked}
                      onClick={() => action("Generating", generate)}
                    >
                      {busy === "Generating" ? "Assessing…" : "Generate insight ↗"}
                    </button>
                    {!health?.ai_configured && (
                      <p className="hint">
                        AI hypotheses require a configured backend provider. The local
                        assessment is available for periods with too few reviews.
                      </p>
                    )}
                    {info?.source === "fixture" && snap.period.start === initialRange(info).start && snap.period.end === info.end && (
                      <details>
                        <summary>Illustrative hypothesis · non-live</summary>
                        <p>
                          In the full demo comparison, more review activity
                          falls to the top two reviewers while the first review takes
                          longer. Routing may be delaying feedback. Inspect
                          review requests and draft time before drawing
                          conclusions.
                        </p>
                      </details>
                    )}
                  </>
                )}
                {aiError && <p role="alert">{aiError}</p>}
              </section>
            </div>
            <details className="limits">
              <summary>Coverage and metric definitions</summary>
              <p>
                Synchronized {info?.start} – {info?.end} UTC (exclusive). Merged
                PRs only. Wait starts at creation, which includes draft time.
                Self-reviews, bots, missing identities, dismissed reviews and
                post-merge reviews are excluded. Top-two share counts events.
                Missing observations display as a dash.
              </p>
            </details>
          </>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
