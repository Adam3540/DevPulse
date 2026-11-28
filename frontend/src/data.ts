export type Period = { start: string; end: string };
export type Coverage = Period & {
  repo: string;
  source: "fixture" | "github";
  synced_at: string;
};
export type Evidence = {
  id: string;
  unit: string;
  current: number | null;
  previous: number | null;
  current_n: number;
  previous_n: number;
  delta: number | null;
};
export type Snapshot = {
  snapshot_id: string;
  period: Period;
  previous: Period;
  coverage: Coverage;
  evidence: Evidence[];
};
export type Insight = {
  narrative: string;
  hypothesis: string | null;
  status: string;
  confidence: number;
  confidence_basis: string;
  evidence: Evidence[];
  limitation: string;
  investigation: string;
  model: string | null;
  snapshot_id: string;
};
export const names: Record<string, string> = {
  throughput: "Merged pull requests",
  cycle: "PR cycle time",
  wait: "First-review wait",
  tail: "Review to merge",
  concentration: "Top-two reviewer share",
  coverage: "Review coverage",
};
export function initialRange(info: Period): Period {
  const end = Date.parse(info.end);
  const days = Math.min(
    14,
    Math.floor((end - Date.parse(info.start)) / 86400000 / 2),
  );
  return {
    start: new Date(end - days * 86400000).toISOString().slice(0, 10),
    end: info.end,
  };
}
export const number = (n: number | null) =>
  n === null ? "—" : n.toLocaleString("en-US", { maximumFractionDigits: 1 });
export const shortUnit = (unit: string) =>
  unit === "hours" ? "h" : unit === "PRs" ? "" : unit;
export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  if (!r.ok) {
    const error = await r.json().catch(() => ({}));
    throw new Error(
      error.message ?? "Request failed. Check that the API is running.",
    );
  }
  return (await r.json()) as T;
}
