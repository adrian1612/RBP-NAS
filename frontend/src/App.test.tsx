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
 it("shows discovered drive details",async()=>{mockLoad();render(<App/>);expect(await screen.findByText("Test USB")).toBeInTheDocument();expect(screen.getByText("ntfs")).toBeInTheDocument();});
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
});
