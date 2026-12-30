import type { SourceHealth } from "@/lib/types";
import RelativeTime from "./RelativeTime";

const DOT: Record<string, string> = { healthy: "bg-success", degraded: "bg-warning", awaiting_publication: "bg-text-secondary/50", stale: "bg-warning", failing: "bg-danger", fixture_only: "bg-text-secondary/50" };
const LABEL: Record<string, string> = { healthy: "Healthy", degraded: "Partial data", awaiting_publication: "Awaiting publication", stale: "Stale", failing: "Failing", fixture_only: "Fixture only" };

export default function FreshnessList({ sources }: { sources: SourceHealth[] }) {
  return (
    <ul className="divide-y divide-border/70">
      {sources.map((s) => (
        <li key={s.source_id} className="flex flex-col gap-1 py-4 sm:flex-row sm:items-baseline sm:justify-between">
          <div className="flex items-start gap-3">
            <span className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${DOT[s.status]}`} aria-hidden />
            <div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <span className="font-medium">{s.source_name}</span>
                <span className="text-sm text-text-secondary">{LABEL[s.status] ?? s.status}</span>
              </div>
              {s.entries && (
                <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-text-secondary">
                  <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${DOT[s.entries.status]}`} aria-hidden />
                  <span>Entry lists: {LABEL[s.entries.status] ?? s.entries.status}</span>
                  {s.entries.last_successful_sync && (
                    <span>· verified <RelativeTime iso={s.entries.last_successful_sync} fallback="" /></span>
                  )}
                  {s.entries.last_error && <span className="text-danger">· {s.entries.last_error}</span>}
                </p>
              )}
            </div>
          </div>
          <div className="pl-5 text-sm text-text-secondary sm:pl-0 sm:text-right">
            {s.last_successful_sync
              ? <>{s.live ? "verified " : "fixture loaded "}<RelativeTime iso={s.last_successful_sync} fallback="" /></>
              : "never verified"}
            {s.last_error && <p className="text-danger">{s.last_error}</p>}
          </div>
        </li>
      ))}
    </ul>
  );
}
