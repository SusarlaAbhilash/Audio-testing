// Typed client for the AUDIO FUSION API (/api/v1). Same API locally and on a server.

export type TrackInfo = {
  id: number; stream_index: number; type: string; codec: string; codec_id?: string | null;
  language?: string | null; name?: string | null; channels?: number | null; channel_layout?: string | null;
  sample_rate?: number | null; bitrate_kbps?: number | null; width?: number | null; height?: number | null;
  fps?: string | null; default: boolean; forced: boolean; delay_ms: number; atmos: boolean;
};
export type MediaInfo = { file: string; container: string; duration_s: number | null; tracks: TrackInfo[] };
export type FsEntry = { name: string; path: string; dir: boolean; size?: number };
export type StageState = { label: string; status: string; progress: number; message: string };
export type Output = { kind: string; file: string };
export type JobError = { code: string; message: string; stderr?: string } | null;
export type JobState = {
  status: string; progress: number; stages?: Record<string, StageState>; outputs: Output[];
  error: JobError; warnings?: string[]; data?: Record<string, unknown>; message?: string;
};
export type JobSummary = { id: string; kind: string; title: string; status: string; progress: number; created: number };

export type JobSpec = {
  inputs: { file: string; track: number; role: "dialogue" | "donor" | "auto"; language?: string | null }[];
  target_language?: string | null;
  output: {
    layout: "2.0" | "5.1" | "7.1" | "7.1.4";
    codec: "flac" | "pcm" | "eac3" | "ac3" | "stems_714";
    bitrate_kbps?: number | null; mux_into?: string | null; output_dir?: string | null; keep_stems?: boolean;
  };
  upmix: { mode: "reference_guided" | "generic" };
  dialogue_restoration: {
    enabled: boolean; model: "dsp" | "audiosr-speech" | "resemble-enhance"; strength: number;
    above_cutoff_only: boolean; preview_seconds?: number | null; preview_start?: number;
  };
  quality_preset: "fast" | "balanced" | "best";
  execution: { where: "local" | "server" | "hybrid"; profile: "auto" };
};

export type MuxTrack = {
  file: string; id: number; language?: string | null; name?: string | null; delay_ms: number;
  stretch?: number | null; default?: boolean | null; forced?: boolean | null;
};

function token(): string | null {
  try { return localStorage.getItem("fusion_token"); } catch { return null; }
}

export class ApiError extends Error {
  code: string;
  detail?: string;
  constructor(code: string, message: string, detail?: string) { super(message); this.code = code; this.detail = detail; }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  const t = token();
  if (t) headers["Authorization"] = `Bearer ${t}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(`/api/v1${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const err = data?.error ?? data?.detail ?? {};
    const msg = typeof err === "string" ? err : err.message ?? (Array.isArray(data?.detail) ? data.detail.map((d: { msg: string }) => d.msg).join("; ") : res.statusText);
    throw new ApiError(err.code ?? String(res.status), msg, err.detail);
  }
  return data as T;
}

export const api = {
  system: () => call<Record<string, any>>("GET", "/system"),
  list: (path?: string) => call<{ path: string | null; parent: string | null; entries: FsEntry[] }>("GET", `/fs/list${path ? `?path=${encodeURIComponent(path)}` : ""}`),
  inspect: (path: string) => call<MediaInfo>("POST", "/media/inspect", { path }),
  extract: (path: string, track_ids: number[], out_dir?: string) => call<{ job_id: string }>("POST", "/media/extract", { path, track_ids, out_dir }),
  mux: (spec: { output: string; tracks: MuxTrack[]; title?: string | null }) => call<{ job_id: string }>("POST", "/media/mux", spec),
  drift: (t1_s: number, offset1_ms: number, t2_s: number, offset2_ms: number) => call<{ delay_ms: number; stretch: number }>("POST", "/media/drift", { t1_s, offset1_ms, t2_s, offset2_ms }),
  createJob: (spec: JobSpec) => call<{ job_id: string }>("POST", "/jobs", spec),
  jobs: () => call<JobSummary[]>("GET", "/jobs"),
  job: (id: string) => call<{ id: string; kind: string; payload: any; state: JobState }>("GET", `/jobs/${id}`),
  cancel: (id: string) => call("POST", `/jobs/${id}/cancel`),
  resume: (id: string) => call("POST", `/jobs/${id}/resume`),
  remove: (id: string) => call("DELETE", `/jobs/${id}`),
  report: (id: string) => call<Record<string, any>>("GET", `/jobs/${id}/report`),
};

export function withToken(url: string): string {
  const t = token();
  return t ? `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(t)}` : url;
}

export function clipUrl(jobId: string, source: string, start: number, duration = 10): string {
  return withToken(`/api/v1/jobs/${jobId}/clip?source=${encodeURIComponent(source)}&start=${start}&duration=${duration}`);
}

export function eventsUrl(jobId: string): string {
  return withToken(`/api/v1/jobs/${jobId}/events`);
}

export function fileName(p: string): string {
  return p.split(/[\\/]/).pop() ?? p;
}

export function formatTime(s: number): string {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = Math.floor(s % 60);
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
}
