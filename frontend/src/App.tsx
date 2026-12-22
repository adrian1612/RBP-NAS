import { useCallback, useEffect, useRef, useState } from "react";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { faHardDrive, faRotate, faCircleCheck, faCircleExclamation, faPlus, faLock, faRightFromBracket } from "@fortawesome/free-solid-svg-icons";
import type { Drive, Registration, SystemMetrics } from "./types";

function formatBytes(bytes: number | null) {
  if (bytes === null || !Number.isFinite(bytes) || bytes < 0) return "Unknown size";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}
function statusLabel(status: Drive["status"]) {
  if (status === "mounted") return "Mounted";
  if (status === "protected") return "Protected volume";
  return "Not mounted";
}

type SessionResponse = { authenticated: boolean; setupRequired: boolean; csrfToken: string };
export default function App() {
  const [authenticated, setAuthenticated] = useState(false);
  const [sessionReady, setSessionReady] = useState(false);
  const [csrfToken, setCsrfToken] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [setupRequired, setSetupRequired] = useState(false);
  const [loginBusy, setLoginBusy] = useState(false);
  const [loginError, setLoginError] = useState("");
  const [drives, setDrives] = useState<Drive[]>([]);
  const [registrations, setRegistrations] = useState<Registration[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [formUuid, setFormUuid] = useState<string | null>(null);
  const [driveName, setDriveName] = useState("");
  const [saving, setSaving] = useState(false);
  const [storageBusy, setStorageBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [systemMetrics, setSystemMetrics] = useState<SystemMetrics | null>(null);
  const [systemError, setSystemError] = useState(false);
  const inventoryInFlight = useRef(false);

  const loadDrives = useCallback(async (showLoading = true) => {
    if (inventoryInFlight.current) return;
    inventoryInFlight.current = true;
    if (showLoading) { setLoading(true); setError(""); }
    try {
      const [dr, rr] = await Promise.all([fetch("/api/drives"), fetch("/api/registrations")]);
      if (dr.status === 401 || rr.status === 401) { setAuthenticated(false); return; }
      if (!dr.ok || !rr.ok) throw new Error("Inventory unavailable");
      const d = await dr.json() as {drives: Drive[]};
      const r = await rr.json() as {registrations: Registration[]};
      setDrives(d.drives); setRegistrations(r.registrations);
    } catch {
      setError("Can't load NAS storage information. Check that the backend is running.");
    } finally {
      if (showLoading) setLoading(false);
      inventoryInFlight.current = false;
    }
  }, []);

  useEffect(() => {
    if (!authenticated) {
      setSystemMetrics(null);
      setSystemError(false);
      return;
    }
    let active = true;
    const refreshSystem = async () => {
      try {
        const response = await fetch("/api/system");
        if (response.status === 401) {
          if (active) setAuthenticated(false);
          return;
        }
        if (!response.ok) throw new Error("System metrics unavailable");
        const data = await response.json() as SystemMetrics;
        if (active) { setSystemMetrics(data); setSystemError(false); }
      } catch {
        if (active) setSystemError(true);
      }
    };
    void refreshSystem();
    const timer = window.setInterval(() => void refreshSystem(), 10000);
    return () => { active = false; window.clearInterval(timer); };
  }, [authenticated]);

  useEffect(() => {
    if (!authenticated) return;
    const timer = window.setInterval(() => {
      if (!inventoryInFlight.current && storageBusy === null && !saving) void loadDrives(false);
    }, 10000);
    return () => window.clearInterval(timer);
  }, [authenticated, loadDrives, storageBusy, saving]);

  useEffect(() => {
    let active = true;
    fetch("/api/session").then(async response => {
      if (!response.ok) throw new Error("Session unavailable");
      return await response.json() as SessionResponse;
    }).then(data => {
      if (!active) return;
      setCsrfToken(data.csrfToken);
      setAuthenticated(data.authenticated);
      setSetupRequired(data.setupRequired);
      setSessionReady(true);
      if (data.authenticated) void loadDrives();
      else setLoading(false);
    }).catch(() => {
      if (active) { setLoginError("Can't connect to the NAS manager."); setSessionReady(true); setLoading(false); }
    });
    return () => { active = false; };
  }, [loadDrives]);

  async function submitLogin(event: React.FormEvent) {
    event.preventDefault(); setLoginBusy(true); setLoginError("");
    try {
      const response = await fetch("/api/login", {
        method: "POST", headers: {"Content-Type":"application/json", "X-CSRF-Token":csrfToken},
        body: JSON.stringify({password}),
      });
      const data = await response.json() as {error?:string; csrfToken?:string};
      if (!response.ok || !data.csrfToken) throw new Error(data.error || "Login failed.");
      setCsrfToken(data.csrfToken); setAuthenticated(true); setPassword("");
      await loadDrives();
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : "Login failed.");
    } finally { setLoginBusy(false); }
  }

  async function submitSetup(event: React.FormEvent) {
    event.preventDefault(); setLoginBusy(true); setLoginError("");
    try {
      const response = await fetch("/api/setup", {
        method: "POST", headers: {"Content-Type":"application/json", "X-CSRF-Token":csrfToken},
        body: JSON.stringify({password, confirmation:confirmPassword}),
      });
      const data = await response.json() as {error?:string; csrfToken?:string};
      if (!response.ok || !data.csrfToken) throw new Error(data.error || "Initial setup failed.");
      setCsrfToken(data.csrfToken); setAuthenticated(true); setSetupRequired(false);
      setPassword(""); setConfirmPassword("");
      await loadDrives();
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : "Initial setup failed.");
    } finally { setLoginBusy(false); }
  }

  async function logout() {
    setError("");
    try {
      const response = await fetch("/api/logout", {method:"POST", headers:{"X-CSRF-Token":csrfToken}});
      if (response.status === 401) {
        setAuthenticated(false); setDrives([]); setRegistrations([]); setNotice("");
        return;
      }
      if (!response.ok) throw new Error("Unable to sign out. Please try again.");
      setAuthenticated(false); setDrives([]); setRegistrations([]); setNotice("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to sign out. Please try again.");
    }
  }


  async function manageStorage(uuid: string, operation: "mount" | "unmount", name: string) {
    const verb = operation === "mount" ? "mount" : "unmount";
    const warning = operation === "mount"
      ? `Mount "${name}" now? This does not format or erase the drive.`
      : `Unmount "${name}" now? Files currently in use may prevent a normal unmount.`;
    if (!window.confirm(warning)) return;
    setStorageBusy(uuid); setError(""); setNotice("");
    try {
      const response = await fetch(`/api/storage/${operation}`, {
        method: "POST",
        headers: {"Content-Type":"application/json", "X-CSRF-Token":csrfToken},
        body: JSON.stringify({uuid}),
      });
      const data = await response.json() as {error?:string; message?:string};
      if (response.status === 401) { setAuthenticated(false); throw new Error("Your session expired. Please sign in again."); }
      if (!response.ok) throw new Error(data.error || `Unable to ${verb} drive.`);
      setNotice(data.message || `Drive ${verb} completed.`);
      await loadDrives();
    } catch (err) {
      setError(err instanceof Error ? err.message : `Unable to ${verb} drive.`);
    } finally { setStorageBusy(null); }
  }

  async function manageShare(uuid: string, operation: "enable" | "disable", name: string) {
    const enabling = operation === "enable";
    if (!window.confirm((enabling ? "Enable" : "Disable") + ' the network share for "' + name + '"?')) return;
    setStorageBusy(uuid); setError(""); setNotice("");
    try {
      const response = await fetch("/api/shares/" + operation, {
        method: "POST",
        headers: {"Content-Type":"application/json", "X-CSRF-Token":csrfToken},
        body: JSON.stringify({uuid}),
      });
      const data = await response.json() as {error?:string; message?:string};
      if (response.status === 401) { setAuthenticated(false); throw new Error("Your session expired. Please sign in again."); }
      if (!response.ok) throw new Error(data.error || "Unable to update network share.");
      setNotice(data.message || "Network share updated.");
      await loadDrives();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to update network share.");
    } finally { setStorageBusy(null); }
  }

  async function submitRegistration(uuid: string) {
    setSaving(true); setNotice(""); setError("");
    try {
      const response = await fetch("/api/registrations", {
        method:"POST", headers:{"Content-Type":"application/json", "X-CSRF-Token":csrfToken},
        body:JSON.stringify({uuid, name:driveName}),
      });
      const data = await response.json() as {error?:string};
      if (response.status === 401) { setAuthenticated(false); throw new Error("Your session expired. Please sign in again."); }
      if (!response.ok) throw new Error(data.error || "Registration failed.");
      setNotice("Drive registered. No changes were made to the drive.");
      setFormUuid(null); setDriveName("");
      await loadDrives();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Registration failed.");
    } finally { setSaving(false); }
  }

  if (!sessionReady) return <main className="grid min-h-screen place-items-center bg-slate-50"><p className="text-sm text-slate-500">Connecting to RBP-NAS…</p></main>;
  if (!authenticated) return <main className="grid min-h-screen place-items-center bg-slate-50 px-5">
    <form onSubmit={setupRequired ? submitSetup : submitLogin} className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-7 shadow-sm">
      <div className="mb-5 flex items-center gap-3"><div className="rounded-xl bg-slate-900 p-3 text-white"><FontAwesomeIcon icon={faHardDrive}/></div><div><h1 className="text-lg font-bold">RBP-NAS</h1><p className="text-xs text-slate-500">Storage manager</p></div></div>
      <h2 className="text-xl font-semibold text-slate-900">{setupRequired ? "Create administrator password" : "Sign in"}</h2>
      <p className="mt-1 text-sm text-slate-500">{setupRequired ? "This is the first-run setup. Choose a strong password to secure your NAS manager." : "Enter your NAS manager password to continue."}</p>
      {loginError && <p role="alert" className="mt-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{loginError}</p>}
      <label htmlFor="nas-password" className="mt-5 block text-sm font-medium text-slate-700">Password</label>
      <input id="nas-password" type="password" autoComplete={setupRequired ? "new-password" : "current-password"} minLength={setupRequired ? 12 : undefined} required value={password} onChange={event=>setPassword(event.target.value)} className="mt-2 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"/>
      {setupRequired && <>
        <label htmlFor="nas-confirm-password" className="mt-4 block text-sm font-medium text-slate-700">Confirm password</label>
        <input id="nas-confirm-password" type="password" autoComplete="new-password" minLength={12} required value={confirmPassword} onChange={event=>setConfirmPassword(event.target.value)} className="mt-2 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"/>
        <p className="mt-2 text-xs text-slate-500">Use at least 12 characters. This password is stored as a salted hash.</p>
      </>}
      <button type="submit" disabled={loginBusy||!password||(setupRequired&&(!confirmPassword||password!==confirmPassword))} className="mt-4 w-full rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50">{loginBusy?(setupRequired?"Saving…":"Signing in…"):(setupRequired?"Secure RBP-NAS":"Sign in")}</button>
    </form>
  </main>;

  const uptimeLabel = (seconds: number | null) => {
    if (seconds === null) return "Unavailable";
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    return days > 0 ? `${days}d ${hours}h` : hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m`;
  };
  const healthLabel = systemError ? "Unavailable" : systemMetrics?.status === "degraded" ? "Attention needed" : systemMetrics?.status === "healthy" ? "Healthy" : "Checking";
  const healthTone = systemError || systemMetrics?.status === "degraded" ? "bg-amber-50 text-amber-700" : systemMetrics?.status === "healthy" ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-600";

  return <main className="min-h-screen bg-slate-50">
    <header className="border-b border-slate-200 bg-white"><div className="mx-auto flex max-w-5xl items-center justify-between px-5 py-5">
      <div className="flex items-center gap-3"><div className="rounded-xl bg-slate-900 p-3 text-white"><FontAwesomeIcon icon={faHardDrive}/></div><div><h1 className="text-lg font-bold tracking-tight">RBP-NAS</h1><p className="text-xs text-slate-500">Storage manager</p></div></div>
      <div className="flex items-center gap-3"><span className="rounded-full bg-emerald-50 px-3 py-1 text-xs font-medium text-emerald-700">Signed in</span><button onClick={()=>void logout()} className="inline-flex items-center gap-2 rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700"><FontAwesomeIcon icon={faRightFromBracket}/> Sign out</button></div>
    </div></header>
    <section className="mx-auto max-w-5xl px-5 py-8">
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4"><div><p className="text-sm font-medium text-sky-700">OVERVIEW</p><h2 className="mt-1 text-2xl font-bold text-slate-900">Connected drives</h2><p className="mt-1 text-sm text-slate-500">View and register USB storage connected to your Raspberry Pi. Drive changes are checked automatically every 10 seconds; drives are never mounted or shared automatically.</p></div>
        <button onClick={()=>void loadDrives()} disabled={loading||saving} className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-semibold text-slate-700 shadow-sm disabled:opacity-50"><FontAwesomeIcon icon={faRotate} spin={loading}/> Refresh</button>
      </div>
      {error && <div role="alert" className="mb-4 flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800"><FontAwesomeIcon icon={faCircleExclamation}/>{error}</div>}
      {notice && <div role="status" className="mb-4 rounded-lg border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-800">{notice}</div>}
      <section aria-label="Server health" className="mb-6 rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div><h3 className="font-semibold text-slate-900">Server health</h3><p className="mt-1 text-xs text-slate-500">Live Raspberry Pi system metrics · refreshes every 10 seconds</p></div>
          <span role="status" className={`rounded-full px-3 py-1 text-xs font-semibold ${healthTone}`}>{healthLabel}</span>
        </div>
        <div className="mt-5 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-6">
          <div><p className="text-xs text-slate-500">CPU usage</p><p className="mt-1 text-lg font-semibold">{systemMetrics?.cpu_percent == null ? "Sampling…" : `${systemMetrics.cpu_percent}%`}</p></div>
          <div><p className="text-xs text-slate-500">CPU temperature</p><p className="mt-1 text-lg font-semibold">{systemMetrics?.temperature_c == null ? "Unavailable" : `${systemMetrics.temperature_c}°C`}</p></div>
          <div><p className="text-xs text-slate-500">Memory</p><p className="mt-1 text-lg font-semibold">{systemMetrics?.memory ? `${systemMetrics.memory.used_percent}%` : "Unavailable"}</p><p className="text-xs text-slate-500">{systemMetrics?.memory ? `${formatBytes(systemMetrics.memory.used_bytes)} / ${formatBytes(systemMetrics.memory.total_bytes)}` : " "}</p></div>
          <div><p className="text-xs text-slate-500">Root storage</p><p className="mt-1 text-lg font-semibold">{systemMetrics?.root_disk?.used_percent == null ? "Unavailable" : `${systemMetrics.root_disk.used_percent}%`}</p><p className="text-xs text-slate-500">{systemMetrics?.root_disk ? `${formatBytes(systemMetrics.root_disk.used_bytes)} / ${formatBytes(systemMetrics.root_disk.total_bytes)}` : " "}</p></div>
          <div><p className="text-xs text-slate-500">Uptime</p><p className="mt-1 text-lg font-semibold">{uptimeLabel(systemMetrics?.uptime_seconds ?? null)}</p></div>
          <div><p className="text-xs text-slate-500">Load average</p><p className="mt-1 text-lg font-semibold">{systemMetrics?.load_average ? systemMetrics.load_average[0].toFixed(2) : "Unavailable"}</p><p className="text-xs text-slate-500">1 minute</p></div>
        </div>
        {systemError && <p className="mt-3 text-xs text-amber-700">Unable to retrieve system metrics. The storage manager may still be available.</p>}
        <div className="mt-4 border-t border-slate-100 pt-3">
          <p className="text-xs font-medium text-slate-600">Power / voltage</p>
          {!systemMetrics?.power?.available ? <p className="mt-1 text-sm text-slate-500">Unavailable (vcgencmd not detected)</p> :
            <div className="mt-1 flex flex-wrap gap-x-5 gap-y-1 text-sm">
              <span>Undervoltage now: <strong>{systemMetrics.power.undervoltage_now ? "Yes" : "No"}</strong></span>
              <span>Undervoltage since boot: <strong>{systemMetrics.power.undervoltage_occurred ? "Yes" : "No"}</strong></span>
              <span>Throttling now: <strong>{systemMetrics.power.throttling_now || systemMetrics.power.frequency_capped_now || systemMetrics.power.soft_temp_limit_now ? "Yes" : "No"}</strong></span>
              <span>Throttling since boot: <strong>{systemMetrics.power.throttling_occurred || systemMetrics.power.frequency_capped_occurred || systemMetrics.power.soft_temp_limit_occurred ? "Yes" : "No"}</strong></span>
            </div>}
        </div>
        {!!systemMetrics?.warnings?.length && <ul className="mt-3 space-y-1 text-xs text-amber-700">{systemMetrics.warnings.map(warning=><li key={warning}>• {warning}</li>)}</ul>}
      </section>
      {loading ? <p role="status" className="rounded-xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500">Scanning connected drives…</p> :
       drives.length===0 ? <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center"><FontAwesomeIcon icon={faHardDrive} className="text-3xl text-slate-400"/><h3 className="mt-3 font-semibold text-slate-800">No partitions found</h3><p className="mt-1 text-sm text-slate-500">Connect a USB drive; this list checks automatically.</p></div> :
       <div className="grid gap-4 md:grid-cols-2">{drives.map((drive,index)=>{
         const registration=registrations.find(item=>item.uuid===drive.uuid);
         const canRegister=drive.status==="unmounted"&&drive.removable&&!drive.read_only&&["ntfs","exfat","vfat","ext4"].includes(drive.filesystem||"")&&Boolean(drive.uuid)&&!registration;
         return <article key={drive.uuid??drive.path??index} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
           <div className="flex items-start justify-between gap-3"><div className="flex items-center gap-3"><div className="rounded-lg bg-slate-100 p-3 text-slate-700"><FontAwesomeIcon icon={faHardDrive}/></div><div><h3 className="font-semibold text-slate-900">{registration?.name||drive.label||drive.model||drive.name||"Unnamed drive"}</h3><p className="text-xs text-slate-500">{drive.path||"Device path unavailable"}</p></div></div>
             <span className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium ${drive.status==="mounted"?"bg-emerald-50 text-emerald-700":drive.status==="protected"?"bg-amber-50 text-amber-700":"bg-slate-100 text-slate-600"}`}>{drive.status==="mounted"?<FontAwesomeIcon icon={faCircleCheck}/>:drive.status==="protected"?<FontAwesomeIcon icon={faLock}/>:null}{registration?"Registered":statusLabel(drive.status)}</span>
           </div>
           <dl className="mt-5 grid grid-cols-2 gap-4 border-t border-slate-100 pt-4 text-sm">
             <div><dt className="text-xs text-slate-500">Capacity</dt><dd className="mt-1 font-medium">{formatBytes(drive.size_bytes)}</dd></div>
             <div><dt className="text-xs text-slate-500">Filesystem</dt><dd className="mt-1 font-medium">{drive.filesystem||"Unknown"}</dd></div>
             <div><dt className="text-xs text-slate-500">Mount point</dt><dd className="mt-1 break-all font-medium">{drive.mountpoints.join(", ")||"—"}</dd></div>
             <div><dt className="text-xs text-slate-500">UUID</dt><dd className="mt-1 break-all font-mono text-xs">{drive.uuid||"Unavailable"}</dd></div>
           </dl>
           {canRegister&&<div className="mt-4 border-t border-slate-100 pt-4">{formUuid===drive.uuid?
             <form onSubmit={event=>{event.preventDefault();void submitRegistration(drive.uuid!);}} className="flex flex-wrap gap-2">
               <input autoFocus aria-label="Friendly drive name" maxLength={32} value={driveName} onChange={event=>setDriveName(event.target.value)} placeholder="e.g. Spare USB" className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"/>
               <button type="submit" disabled={saving||!driveName.trim()} className="rounded-lg bg-slate-900 px-3 py-2 text-sm font-semibold text-white disabled:opacity-50">{saving?"Saving…":"Save name"}</button>
               <button type="button" onClick={()=>{setFormUuid(null);setDriveName("");}} className="rounded-lg px-3 py-2 text-sm text-slate-600">Cancel</button>
             </form>:<button onClick={()=>{setFormUuid(drive.uuid);setDriveName(drive.label||drive.model||"");setError("");}} className="inline-flex items-center gap-2 rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold text-slate-700"><FontAwesomeIcon icon={faPlus}/> Register drive</button>}
           </div>}
           {registration&&<div className="mt-4 border-t border-slate-100 pt-4">
             <p className="text-xs text-slate-500">Registered by UUID. Storage actions require confirmation.</p>
             <div className="mt-3 flex flex-wrap gap-2">
               {drive.status==="unmounted"&&<button onClick={()=>void manageStorage(drive.uuid!,"mount",registration.name)} disabled={storageBusy!==null} className="rounded-lg bg-slate-900 px-3 py-2 text-sm font-semibold text-white disabled:opacity-50">{storageBusy===drive.uuid?"Working…":"Mount drive"}</button>}
               {drive.status==="mounted"&&<button onClick={()=>void manageStorage(drive.uuid!,"unmount",registration.name)} disabled={storageBusy!==null||registration.share_enabled} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold text-slate-700 disabled:opacity-50">{storageBusy===drive.uuid?"Working…":"Unmount drive"}</button>}
               {drive.status==="mounted"&&!registration.share_enabled&&<button onClick={()=>void manageShare(drive.uuid!,"enable",registration.name)} disabled={storageBusy!==null} className="rounded-lg bg-sky-700 px-3 py-2 text-sm font-semibold text-white disabled:opacity-50">{storageBusy===drive.uuid?"Working…":"Enable network share"}</button>}
               {registration.share_enabled&&<button onClick={()=>void manageShare(drive.uuid!,"disable",registration.name)} disabled={storageBusy!==null} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold text-slate-700 disabled:opacity-50">{storageBusy===drive.uuid?"Working…":"Disable network share"}</button>}
             </div>
             {registration.share_enabled&&<p className="mt-2 text-xs text-emerald-700">Share active: {registration.share_name}. Disable it before unmounting.</p>}
           </div>}
         </article>;
       })}</div>}
      <p className="mt-6 text-xs text-slate-400">Registration only saves a friendly name and drive metadata. It does not mount, format, partition or modify the drive.</p>
    </section>
  </main>;
}
