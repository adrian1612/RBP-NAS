import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, fireEvent } from "@testing-library/react";
import App from "./App";

afterEach(()=>{cleanup();vi.unstubAllGlobals();});
const usb={name:"sdb1",path:"/dev/sdb1",size_bytes:1000000000,filesystem:"ntfs",label:"Test USB",uuid:"uuid-1",mountpoints:[],transport:"usb",removable:true,read_only:false,model:"Ultra",serial:"abc",status:"unmounted"};
const authenticatedSession={ok:true,json:async()=>({authenticated:true,csrfToken:"csrf-token"})};
function mockLoad(drives=[usb],registrations=[]){
 vi.stubGlobal("fetch",vi.fn()
  .mockResolvedValueOnce({ok:true,json:async()=>({authenticated:true,csrfToken:"csrf-token"})})
  .mockResolvedValueOnce({ok:true,json:async()=>({drives})})
  .mockResolvedValueOnce({ok:true,json:async()=>({registrations})})
  .mockResolvedValueOnce({ok:true,json:async()=>({status:"healthy",cpu_percent:null,temperature_c:null,memory:null,root_disk:null,uptime_seconds:null,load_average:null,power:{available:false,raw:null,undervoltage_now:false,undervoltage_occurred:false,throttling_now:false,throttling_occurred:false,frequency_capped_now:false,frequency_capped_occurred:false,soft_temp_limit_now:false,soft_temp_limit_occurred:false},warnings:[]})}));
}
describe("NAS dashboard",()=>{
 it("shows a password prompt when signed out",async()=>{
  vi.stubGlobal("fetch",vi.fn().mockResolvedValueOnce({ok:true,json:async()=>({authenticated:false,csrfToken:"csrf-token"})}));
  render(<App/>);expect(await screen.findByRole("heading",{name:"Sign in"})).toBeInTheDocument();
  expect(screen.getByLabelText("Password")).toBeInTheDocument();
 });
 it("shows discovered drive details with the correct capacity unit",async()=>{mockLoad();render(<App/>);expect(await screen.findByText("Test USB")).toBeInTheDocument();expect(screen.getByText("ntfs")).toBeInTheDocument();expect(screen.getByText("953.7 MB")).toBeInTheDocument();});
 it("shows live server health and resource metrics",async()=>{
  const metrics={status:"degraded",cpu_percent:18.5,temperature_c:48.2,
   memory:{total_bytes:1000000000,used_bytes:500000000,used_percent:50},
   root_disk:{total_bytes:20000000000,used_bytes:10000000000,used_percent:50},
   uptime_seconds:90000,load_average:[0.25,0.2,0.1],power:{available:true,raw:"0x00010001",undervoltage_now:false,undervoltage_occurred:true,throttling_now:false,throttling_occurred:false,frequency_capped_now:false,frequency_capped_occurred:false,soft_temp_limit_now:false,soft_temp_limit_occurred:false},warnings:["Power supply undervoltage occurred since boot"]};
  const f=vi.fn()
   .mockResolvedValueOnce(authenticatedSession)
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[usb]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[]})})
   .mockResolvedValueOnce({ok:true,json:async()=>metrics});
  vi.stubGlobal("fetch",f);
  render(<App/>);
  expect(await screen.findByRole("region",{name:"Server health"})).toBeInTheDocument();
  expect(await screen.findByText("Attention needed")).toBeInTheDocument();
  expect(screen.getByText("18.5%")).toBeInTheDocument();
  expect(screen.getByText("48.2°C")).toBeInTheDocument();
  expect(screen.getByText("Undervoltage since boot:")).toBeInTheDocument();
  expect(screen.getByText(/Power supply undervoltage occurred since boot/)).toBeInTheDocument();
  expect(screen.getAllByText("50%").length).toBeGreaterThanOrEqual(2);
 });
 it("protects the existing data volume",async()=>{mockLoad([{...usb,label:"SG Jaspio Family",status:"protected"}]);render(<App/>);expect(await screen.findByText("SG Jaspio Family")).toBeInTheDocument();expect(screen.getByText("Protected volume")).toBeInTheDocument();expect(screen.queryByRole("button",{name:/register drive/i})).not.toBeInTheDocument();});
 it("shows empty state",async()=>{mockLoad([]);render(<App/>);expect(await screen.findByText("No partitions found")).toBeInTheDocument();});
 it("automatically refreshes drive inventory every 10 seconds", async () => {
  const callbacks: Array<() => void> = [];
  vi.spyOn(window, "setInterval").mockImplementation(((handler: TimerHandler, timeout?: number) => {
   if (timeout === 10000 && typeof handler === "function") callbacks.push(handler as () => void);
   return 1 as unknown as ReturnType<typeof window.setInterval>;
  }) as typeof window.setInterval);
  const f = vi.fn()
   .mockResolvedValueOnce(authenticatedSession)
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[usb]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({status:"healthy",cpu_percent:null,temperature_c:null,memory:null,root_disk:null,uptime_seconds:null,load_average:null,power:{available:false},warnings:[]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[]})});
  vi.stubGlobal("fetch", f);
  render(<App/>);
  expect(await screen.findByText("Test USB")).toBeInTheDocument();
  expect(screen.getByText(/Drive changes are checked automatically every 10 seconds/)).toBeInTheDocument();
  expect(callbacks).toHaveLength(2);
  await act(async () => {
   callbacks[1]();
   await Promise.resolve();
   await Promise.resolve();
  });
  expect(await screen.findByText("No partitions found")).toBeInTheDocument();
  expect(f.mock.calls.filter(([url]) => url === "/api/drives")).toHaveLength(2);
 });
 it("shows API error",async()=>{
  vi.stubGlobal("fetch",vi.fn().mockResolvedValueOnce({ok:true,json:async()=>({authenticated:true,csrfToken:"csrf-token"})}).mockRejectedValueOnce(new Error("offline")));
  render(<App/>);expect(await screen.findByRole("alert")).toHaveTextContent("Can't load NAS storage information");
 });
 it("registers a USB partition by UUID and sends the CSRF token",async()=>{
  const f=vi.fn()
   .mockResolvedValueOnce(authenticatedSession)
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[usb]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({status:"healthy",cpu_percent:null,temperature_c:null,memory:null,root_disk:null,uptime_seconds:null,load_average:null,power:{available:false,raw:null,undervoltage_now:false,undervoltage_occurred:false,throttling_now:false,throttling_occurred:false,frequency_capped_now:false,frequency_capped_occurred:false,soft_temp_limit_now:false,soft_temp_limit_occurred:false},warnings:[]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registration:{uuid:"uuid-1",name:"Spare USB"}})})
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[usb]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[{uuid:"uuid-1",name:"Spare USB"}]})});
  vi.stubGlobal("fetch",f);render(<App/>);fireEvent.click(await screen.findByRole("button",{name:/register drive/i}));fireEvent.change(screen.getByRole("textbox",{name:/friendly drive name/i}),{target:{value:"Spare USB"}});fireEvent.click(screen.getByRole("button",{name:/save name/i}));expect(await screen.findByText("Registered")).toBeInTheDocument();
  const post=f.mock.calls.find(([url,opts])=>url==="/api/registrations"&&opts?.method==="POST");
  expect(post?.[1]?.headers["X-CSRF-Token"]).toBe("csrf-token");
 });
 it("does not offer registration for a fixed disk",async()=>{mockLoad([{...usb,removable:false}]);render(<App/>);await screen.findByText("Test USB");expect(screen.queryByRole("button",{name:/register drive/i})).not.toBeInTheDocument();});
 it("does not offer registration for unsupported or read-only filesystems",async()=>{
  mockLoad([{...usb,filesystem:"btrfs"},{...usb,uuid:"uuid-2",label:"Read-only USB",read_only:true}]);
  render(<App/>);
  expect(await screen.findByText("Read-only USB")).toBeInTheDocument();
  expect(screen.queryByRole("button",{name:/register drive/i})).not.toBeInTheDocument();
 });
});
 it("mounts a registered drive only after confirmation and sends CSRF",async()=>{
  const mounted={...usb,mountpoints:["/mnt/rbp-nas/Spare USB"],status:"mounted"};
  const f=vi.fn()
   .mockResolvedValueOnce(authenticatedSession)
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[usb]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[{uuid:"uuid-1",name:"Spare USB"}]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({status:"healthy",cpu_percent:null,temperature_c:null,memory:null,root_disk:null,uptime_seconds:null,load_average:null,power:{available:false,raw:null,undervoltage_now:false,undervoltage_occurred:false,throttling_now:false,throttling_occurred:false,frequency_capped_now:false,frequency_capped_occurred:false,soft_temp_limit_now:false,soft_temp_limit_occurred:false},warnings:[]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({message:"Drive mounted."})})
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[mounted]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[{uuid:"uuid-1",name:"Spare USB"}]})});
  vi.stubGlobal("fetch",f);
  vi.stubGlobal("confirm",vi.fn(()=>true));
  render(<App/>);
  fireEvent.click(await screen.findByRole("button",{name:/mount drive/i}));
  expect(await screen.findByRole("button",{name:/unmount drive/i})).toBeInTheDocument();
  expect(await screen.findByText("Drive mounted.")).toBeInTheDocument();
  const post=f.mock.calls.find(([url,opts])=>url==="/api/storage/mount"&&opts?.method==="POST");
  expect(post?.[1]?.headers["X-CSRF-Token"]).toBe("csrf-token");
  expect(JSON.parse(post?.[1]?.body as string)).toEqual({uuid:"uuid-1"});
 });


it("enables a network share for a mounted registered drive", async () => {
  const mounted={...usb,mountpoints:["/mnt/rbp-nas/Spare USB"],status:"mounted"};
  const f=vi.fn()
    .mockResolvedValueOnce(authenticatedSession)
    .mockResolvedValueOnce({ok:true,json:async()=>({drives:[mounted]})})
    .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[{uuid:"uuid-1",name:"Spare USB",share_enabled:false,share_name:"RBP-NAS-ABC123"}]})})
    .mockResolvedValueOnce({ok:true,json:async()=>({status:"healthy",cpu_percent:null,temperature_c:null,memory:null,root_disk:null,uptime_seconds:null,load_average:null,power:{available:false,raw:null,undervoltage_now:false,undervoltage_occurred:false,throttling_now:false,throttling_occurred:false,frequency_capped_now:false,frequency_capped_occurred:false,soft_temp_limit_now:false,soft_temp_limit_occurred:false},warnings:[]})})
    .mockResolvedValueOnce({ok:true,json:async()=>({message:"Network share enabled."})})
    .mockResolvedValueOnce({ok:true,json:async()=>({drives:[mounted]})})
    .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[{uuid:"uuid-1",name:"Spare USB",share_enabled:true,share_name:"RBP-NAS-ABC123"}]})});
  vi.stubGlobal("fetch",f);
  vi.stubGlobal("confirm",vi.fn(()=>true));
  render(<App/>);
  fireEvent.click(await screen.findByRole("button",{name:/enable network share/i}));
  expect(await screen.findByRole("button",{name:/disable network share/i})).toBeInTheDocument();
  expect(await screen.findByText(/Share active: RBP-NAS-ABC123/)).toBeInTheDocument();
  const post=f.mock.calls.find(([url,opts])=>url==="/api/shares/enable"&&opts?.method==="POST");
  expect(post?.[1]?.headers["X-CSRF-Token"]).toBe("csrf-token");
  expect(JSON.parse(post?.[1]?.body as string)).toEqual({uuid:"uuid-1"});
});


describe("sign out",()=>{
 it("does not claim sign-out when the server rejects the request",async()=>{
  const f=vi.fn()
   .mockResolvedValueOnce(authenticatedSession)
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[usb]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({status:"healthy",cpu_percent:null,temperature_c:null,memory:null,root_disk:null,uptime_seconds:null,load_average:null,power:{available:false,raw:null,undervoltage_now:false,undervoltage_occurred:false,throttling_now:false,throttling_occurred:false,frequency_capped_now:false,frequency_capped_occurred:false,soft_temp_limit_now:false,soft_temp_limit_occurred:false},warnings:[]})})
   .mockResolvedValueOnce({ok:false,status:503});
  vi.stubGlobal("fetch",f);
  render(<App/>);
  fireEvent.click(await screen.findByRole("button",{name:/sign out/i}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Unable to sign out");
  expect(screen.getByRole("button",{name:/sign out/i})).toBeInTheDocument();
 });
});
