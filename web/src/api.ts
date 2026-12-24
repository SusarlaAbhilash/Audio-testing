// Typed client for the AUDIO FUSION API (/api/v1). Same API locally and on a server.

export type TrackInfo = {
  id: number; stream_index: number; type: string; codec: string; codec_id?: string | null;
  language?: string | null; name?: string | null; channels?: number | null; channel_layout?: string | null;
  sample_rate?: number | null; bitrate_kbps?: number | null; width?: number | null; height?: number | null;
  fps?: string | null; default: boolean; forced: boolean; delay_ms: number; atmos: boolean;
  dts_x?: boolean; spatial?: string | null; profile?: string | null;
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

export type DubSpec = {
  input: { file: string; track: number };
  source_language: "auto" | "en" | "hi";
  mode: "auto" | "review";
  range?: { start_s: number; end_s: number | null } | null;
  models: { asr: "small" | "medium" | "large-v3-turbo" | "large-v3"; translation: "indictrans2-dist" | "indictrans2-1b"; tts: "indicf5"; separation: "mdx-voc-ft" | "bs-roformer" };
  fit: { max_speedup: number; max_slowdown: number; overflow_s: number };
  dialogue_channels: "all" | "centre" | "all_front" | "auto";
  output: { codec: "match" | "flac" | "pcm" | "truehd" | "eac3" | "ac3"; bitrate_kbps?: number | null; mux_into?: string | null; keep_original_audio: boolean; output_dir?: string | null; keep_stems: boolean };
  keep_working_files: boolean;
};
export type DubLine = {
  id: number; start: number; end: number; duration: number; source: string; speaker: string; telugu: string;
  candidates: string[]; edited: boolean; keep_original: boolean; status: string; fit: { target_s?: number; final_s?: number; speed?: number; note?: string };
  levels: number[]; error: string;
};
export type DubLines = { status: string; language: string | null; speakers: Record<string, { name: string; lines: number; seconds: number }>; lines: DubLine[]; layout: string | null; dialogue_channels: string[] };

export type JobSpec = {
  inputs: { file: string; track: number; role: "dialogue" | "donor" | "auto"; language?: string | null }[];
  target_language?: string | null;
  output: {
    layout: "2.0" | "5.1" | "7.1" | "7.1.4";
    codec: "match" | "flac" | "pcm" | "truehd" | "eac3" | "ac3" | "stems_714";
    bitrate_kbps?: number | null; mux_into?: string | null; keep_original_audio?: boolean; output_dir?: string | null; keep_stems?: boolean;
    follow_input?: number | null;
  };
  upmix: { mode: "reference_guided" | "generic" };
  dialogue_restoration: {
    enabled: boolean; model: "dsp" | "audiosr-speech" | "resemble-enhance"; strength: number;
    above_cutoff_only: boolean; preview_seconds?: number | null; preview_start?: number;
  };
  separation: { enabled: boolean; model: "mdx-voc-ft" | "bs-roformer" };
  quality_preset: "fast" | "balanced" | "best";
  me_source?: number | null;
  execution: { where: "local" | "server" | "hybrid"; profile: "auto"; keep_working_files?: boolean };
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
  autoSync: (reference: { file: string; id: number }, track: { file: string; id: number }) =>
    call<{ delay_ms: number; confidence: number; speed: string; speed_fix: string; segments: number; note: string | null }>("POST", "/media/autosync", { reference, track }),
  preview: async (body: { video: { file: string; id: number }; audio: { file: string; id: number }; start_s: number; duration_s: number; delay_ms: number }): Promise<string> => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    const t = token();
    if (t) headers["Authorization"] = `Bearer ${t}`;
    const res = await fetch("/api/v1/media/preview", { method: "POST", headers, body: JSON.stringify(body) });
    if (!res.ok) {
      const data = await res.json().catch(() => null);
      throw new ApiError(data?.error?.code ?? String(res.status), data?.error?.message ?? res.statusText, data?.error?.detail);
    }
    return URL.createObjectURL(await res.blob());
  },
  remoteSettings: () => call<{ configured: boolean; url: string | null }>("GET", "/settings/remote"),
  saveRemote: (url: string, token: string) => call<{ configured: boolean; url?: string; server_profile?: string; server_gpu?: string | null }>("PUT", "/settings/remote", { url, token }),
  dubCheck: () => call<{ missing: string[]; device: string; install: string }>("GET", "/dub/check"),
  createDub: (spec: DubSpec) => call<{ job_id: string }>("POST", "/dub", spec),
  dubLines: (id: string) => call<DubLines>("GET", `/jobs/${id}/lines`),
  editLine: (id: string, line: number, body: { telugu?: string; speaker?: string; start?: number; end?: number; keep_original?: boolean }) => call<DubLine>("PATCH", `/jobs/${id}/lines/${line}`, body),
  editSpeaker: (id: string, sid: string, name: string) => call<{ name: string }>("PATCH", `/jobs/${id}/speakers/${sid}`, { name }),
  applyDub: (id: string) => call<{ ok: boolean }>("POST", `/jobs/${id}/apply`),
  createJob: (spec: JobSpec) => call<{ job_id: string }>("POST", "/jobs", spec),
  jobs: () => call<JobSummary[]>("GET", "/jobs"),
  job: (id: string) => call<{ id: string; kind: string; payload: any; state: JobState }>("GET", `/jobs/${id}`),
  cancel: (id: string) => call("POST", `/jobs/${id}/cancel`),
  resume: (id: string) => call("POST", `/jobs/${id}/resume`),
  remove: (id: string) => call("DELETE", `/jobs/${id}`),
  cleanup: (id: string) => call<{ freed_bytes: number }>("POST", `/jobs/${id}/cleanup`),
  report: (id: string) => call<Record<string, any>>("GET", `/jobs/${id}/report`),
};

/** Upload a file to the server (server mode) with progress. Resolves to its path on the server. */
export function upload(file: File, onProgress: (pct: number) => void): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/v1/uploads");
    const t = token();
    if (t) xhr.setRequestHeader("Authorization", `Bearer ${t}`);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress((e.loaded / e.total) * 100); };
    xhr.onload = () => {
      let data: any = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data.path);
      else reject(new ApiError(data?.error?.code ?? String(xhr.status), data?.error?.message ?? data?.detail?.message ?? xhr.statusText));
    };
    xhr.onerror = () => reject(new ApiError("network", "Upload failed: the connection was interrupted"));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

export function downloadUrl(jobId: string, index: number): string {
  return withToken(`/api/v1/jobs/${jobId}/file?index=${index}`);
}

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

export function lineAudioUrl(jobId: string, line: number, which: "telugu" | "original", bust = ""): string {
  return withToken(`/api/v1/jobs/${jobId}/lines/${line}/audio?which=${which}${bust ? `&v=${encodeURIComponent(bust)}` : ""}`);
}

export function clock(s: number): string {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const ss = sec.toFixed(1).padStart(4, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

export function parseClock(v: string): number | null {
  const parts = v.trim().split(":").map(Number);
  if (!parts.length || parts.some((p) => Number.isNaN(p))) return null;
  return parts.reduce((a, p) => a * 60 + p, 0);
}

/** "Lossless" / "Lossy" for the codecs the app reads (DTS family included). */
export function codecClass(codec: string): "lossless" | "lossy" | "" {
  if (["TrueHD", "FLAC", "PCM", "DTS-HD MA", "ALAC", "MLP"].includes(codec)) return "lossless";
  if (["AC-3", "E-AC-3", "DTS", "DTS-ES", "DTS 96/24", "DTS-HD HRA", "DTS Express", "AAC", "Opus", "MP3"].includes(codec)) return "lossy";
  return "";
}

export const SPATIAL_NOTE =
  "Object/height data (Atmos, DTS:X) is not decoded without a licensed decoder: the app uses the track's channel bed (e.g. 7.1).";

export type Family = "dolby" | "dts" | "other";
const DOLBY = ["AC-3", "E-AC-3", "TrueHD"];
const DTS = ["DTS", "DTS-ES", "DTS 96/24", "DTS-HD HRA", "DTS-HD MA", "DTS Express"];
export function family(codec: string): Family {
  return DOLBY.includes(codec) ? "dolby" : DTS.includes(codec) ? "dts" : "other";
}
export const FAMILY_LABEL: Record<Family, string> = { dolby: "Dolby", dts: "DTS", other: "Other" };

/** Same rules as the engine (encode.match_format): the closest format free encoders can write. */
export function matchFormat(codec: string, kbps: number | null | undefined, channels: number): { codec: string; label: string; note: string } {
  const big = channels > 6;
  if (codec === "TrueHD") return big
    ? { codec: "flac", label: "Lossless FLAC", note: "The free TrueHD encoder stops at 5.1, so 7.1 is written as lossless FLAC." }
    : { codec: "truehd", label: "Dolby TrueHD (lossless)", note: "Same format as the main track." };
  if (codec === "E-AC-3" || codec === "AC-3") {
    if (big) return { codec: "flac", label: "Lossless FLAC", note: `The free ${codec} encoder stops at 5.1, so 7.1 is written as lossless FLAC.` };
    const steps = codec === "AC-3" ? [448, 640] : [448, 640, 768, 1024];
    const k = Math.max(640, steps.find((s) => s >= (kbps ?? 0)) ?? steps[steps.length - 1]);
    return { codec: codec === "AC-3" ? "ac3" : "eac3", label: `${codec} ${k} kbps`, note: "Same format as the main track." };
  }
  if (codec === "DTS-HD MA") return { codec: "flac", label: "Lossless FLAC", note: "Same quality as DTS-HD Master Audio. Writing DTS-HD MA itself needs a licensed DTS encoder." };
  if (DTS.includes(codec)) return { codec: "flac", label: "Lossless FLAC", note: "No free DTS encoder gives correct sound (FFmpeg's damages the LFE); FLAC keeps the full quality." };
  return { codec: "flac", label: "Lossless FLAC", note: "" };
}
