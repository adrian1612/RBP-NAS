import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, fireEvent } from "@testing-library/react";
import App from "./App";

afterEach(()=>{cleanup();vi.unstubAllGlobals();});
const usb={name:"sdb1",path:"/dev/sdb1",size_bytes:1000000000,filesystem:"ntfs",label:"Test USB",uuid:"uuid-1",mountpoints:[],transport:"usb",removable:true,read_only:false,model:"Ultra",serial:"abc",status:"unmounted"};
const authenticatedSession={ok:true,json:async()=>({authenticated:true,csrfToken:"csrf-token"})};
function mockLoad(drives=[usb],registrations=[]){
 vi.stubGlobal("fetch",vi.fn()
  .mockResolvedValueOnce({ok:true,json:async()=>({authenticated:true,csrfToken:"csrf-token"})})
  .mockResolvedValueOnce({ok:true,json:async()=>({drives})})
  .mockResolvedValueOnce({ok:true,json:async()=>({registrations})}));
}
describe("NAS dashboard",()=>{
 it("shows a password prompt when signed out",async()=>{
  vi.stubGlobal("fetch",vi.fn().mockResolvedValueOnce({ok:true,json:async()=>({authenticated:false,csrfToken:"csrf-token"})}));
  render(<App/>);expect(await screen.findByRole("heading",{name:"Sign in"})).toBeInTheDocument();
  expect(screen.getByLabelText("Password")).toBeInTheDocument();
 });
 it("shows discovered drive details with the correct capacity unit",async()=>{mockLoad();render(<App/>);expect(await screen.findByText("Test USB")).toBeInTheDocument();expect(screen.getByText("ntfs")).toBeInTheDocument();expect(screen.getByText("953.7 MB")).toBeInTheDocument();});
 it("protects the existing data volume",async()=>{mockLoad([{...usb,label:"SG Jaspio Family",status:"protected"}]);render(<App/>);expect(await screen.findByText("SG Jaspio Family")).toBeInTheDocument();expect(screen.getByText("Protected volume")).toBeInTheDocument();expect(screen.queryByRole("button",{name:/register drive/i})).not.toBeInTheDocument();});
 it("shows empty state",async()=>{mockLoad([]);render(<App/>);expect(await screen.findByText("No partitions found")).toBeInTheDocument();});
 it("shows API error",async()=>{
  vi.stubGlobal("fetch",vi.fn().mockResolvedValueOnce({ok:true,json:async()=>({authenticated:true,csrfToken:"csrf-token"})}).mockRejectedValueOnce(new Error("offline")));
  render(<App/>);expect(await screen.findByRole("alert")).toHaveTextContent("Can't load NAS storage information");
 });
 it("registers a USB partition by UUID and sends the CSRF token",async()=>{
  const f=vi.fn()
   .mockResolvedValueOnce(authenticatedSession)
   .mockResolvedValueOnce({ok:true,json:async()=>({drives:[usb]})})
   .mockResolvedValueOnce({ok:true,json:async()=>({registrations:[]})})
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
   .mockResolvedValueOnce({ok:false,status:503});
  vi.stubGlobal("fetch",f);
  render(<App/>);
  fireEvent.click(await screen.findByRole("button",{name:/sign out/i}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Unable to sign out");
  expect(screen.getByRole("button",{name:/sign out/i})).toBeInTheDocument();
 });
});
