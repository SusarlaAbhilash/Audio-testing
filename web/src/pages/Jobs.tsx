import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, JobSummary } from "../api";
import { Bar, Card, Notice, PageHeader } from "../components/ui";

export const STATUS: Record<string, { label: string; cls: string }> = {
  queued: { label: "Queued", cls: "text-soft" },
  running: { label: "Running", cls: "text-accent border-accent-deep" },
  done: { label: "Done", cls: "text-accent border-accent-deep" },
  failed: { label: "Failed", cls: "text-danger border-[#5B2A2A]" },
  cancelled: { label: "Cancelled", cls: "text-muted" },
  interrupted: { label: "Interrupted", cls: "text-amber border-amber-deep" },
  review: { label: "Waiting for your review", cls: "text-amber border-amber-deep" },
};

const KIND: Record<string, string> = { fusion: "Fusion", extract: "Extract", mux: "Combine", dub: "Telugu dub" };

export default function Jobs() {
  const [jobs, setJobs] = useState<JobSummary[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const load = () => api.jobs().then(setJobs).catch((e) => setErr(e.message));
    load();
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, []);
  return (
    <div className="mx-auto flex max-w-[1100px] flex-col gap-6">
      <PageHeader title="Jobs and queue" subtitle="One job runs at a time; the rest wait their turn." />
      {err && <Notice tone="error">{err}</Notice>}
      <Card>
        {jobs?.length === 0 && <Notice>No jobs yet. Start one from New fusion job or Media tools.</Notice>}
        <ul className="flex flex-col">
          {jobs?.map((j) => (
            <li key={j.id} className="border-b border-line last:border-0">
              <Link to={`/jobs/${j.id}`} className="flex min-h-[56px] flex-wrap items-center gap-4 px-1 py-3 hover:bg-hover">
                <span className="chip">{KIND[j.kind] ?? j.kind}</span>
                <span className="min-w-[160px] flex-1 truncate font-semibold">{j.title || j.id}</span>
                <span className="w-40"><Bar value={j.progress ?? 0} /></span>
                <span className={`chip ${STATUS[j.status]?.cls ?? ""}`}>{STATUS[j.status]?.label ?? j.status}</span>
                <span className="text-xs text-muted">{j.created ? new Date(j.created * 1000).toLocaleString() : ""}</span>
              </Link>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
