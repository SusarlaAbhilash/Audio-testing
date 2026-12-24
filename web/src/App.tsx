import { useEffect, useState } from "react";
import { NavLink, Route, Routes } from "react-router-dom";
import { api } from "./api";
import { Icon } from "./components/ui";
import NewJob from "./pages/NewJob";
import Jobs from "./pages/Jobs";
import JobDetail from "./pages/JobDetail";
import MediaTools from "./pages/MediaTools";
import Dub from "./pages/Dub";
import System from "./pages/System";

const NAV = [
  { to: "/", label: "New fusion job", icon: "plus" },
  { to: "/jobs", label: "Jobs and queue", icon: "list" },
  { to: "/dub", label: "AI dubbing (Telugu)", icon: "mic" },
  { to: "/media", label: "Media tools", icon: "film" },
  { to: "/system", label: "System", icon: "cpu" },
] as const;

export default function App() {
  const [sys, setSys] = useState<Record<string, any> | null>(null);
  useEffect(() => { api.system().then(setSys).catch(() => setSys(null)); }, []);
  const hwInfo = sys?.hardware;
  return (
    <div className="flex min-h-screen flex-wrap">
      <nav aria-label="Main" className="flex w-full flex-col gap-7 border-b border-[#18212D] px-4 py-6 sm:w-auto sm:max-w-[248px] sm:flex-[1_1_220px] sm:border-b-0 sm:border-r">
        <div className="flex items-center gap-2.5 px-2">
          <svg width="30" height="30" viewBox="0 0 30 30" aria-hidden="true"><rect x="1" y="1" width="28" height="28" rx="8" fill="#34D3BE" fillOpacity="0.14" stroke="#34D3BE" /><path d="M8 18v-6M12 21V9M16 17v-4M20 22V8M24 18v-6" stroke="#34D3BE" strokeWidth="2" strokeLinecap="round" /></svg>
          <span className="font-display text-[17px] font-bold tracking-wider">AUDIO FUSION</span>
        </div>
        <div className="flex flex-col gap-0.5">
          {NAV.map((n) => (
            <NavLink key={n.to} to={n.to} end={n.to === "/"}
              className={({ isActive }) => `flex min-h-[44px] items-center gap-3 rounded-lg px-3 text-sm ${isActive ? "bg-hover text-ink" : "text-soft hover:bg-hover hover:text-ink"}`}>
              <Icon name={n.icon} />{n.label}
            </NavLink>
          ))}
        </div>
        <div className="mt-auto flex flex-col gap-2 rounded-xl border border-line bg-panel p-3.5">
          <div className="text-xs text-muted">Running on</div>
          <div className="text-sm font-semibold">{sys ? (sys.server ? "Server" : "This computer") : "Connecting…"}{sys ? ` · ${profileName(sys.profile?.name)}` : ""}</div>
          {hwInfo && <div className="text-xs text-muted">{hwInfo.physical_cores} cores · {hwInfo.ram_gb} GB RAM · {hwInfo.gpu_kind ? "GPU in use" : hwInfo.gpu ? "GPU found, not usable yet" : "no GPU"}</div>}
        </div>
      </nav>
      <main className="min-w-0 flex-[999_1_560px] px-5 py-7 sm:px-10">
        <Routes>
          <Route path="/" element={<NewJob system={sys} />} />
          <Route path="/jobs" element={<Jobs />} />
          <Route path="/jobs/:id" element={<JobDetail />} />
          <Route path="/media" element={<MediaTools system={sys} />} />
          <Route path="/dub" element={<Dub system={sys} />} />
          <Route path="/system" element={<System />} />
        </Routes>
      </main>
    </div>
  );
}

export function profileName(p?: string): string {
  return ({ laptop_cpu: "CPU profile", local_gpu: "GPU profile", server: "Server profile" } as Record<string, string>)[p ?? ""] ?? "";
}
