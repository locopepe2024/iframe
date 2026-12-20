// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import Companion from "../app/companion/page";
import { authenticatedFetch } from "@/lib/api";

vi.mock("@/lib/api", () => ({API_URL:"",getApiKeyIdentity:()=>"test",api:{getVoices:async()=>[]},authenticatedFetch:vi.fn(async(url:string,options?:RequestInit)=>({ok:true,json:async()=>url.endsWith('/instances')?(options?.method==='POST'?{id:'writer',name:'小星',enabled:true}:[]):url.endsWith('/recall')?['学校对面的面馆']:url.endsWith('/companion')?{revision:1}:({reply:'{"line":"今晚看星星吧。","emotion":"高兴"}'})}))}));

it("starts a private conversation without a game or story context", async()=>{
    localStorage.setItem("story.party.test",JSON.stringify({player:"归乡人",companion:"林雁秋"}));
    render(<Companion/>);
    fireEvent.change(await screen.findByLabelText("名字"),{target:{value:"小星"}});
    fireEvent.change(screen.getByLabelText("知识与经历"),{target:{value:"天文观测"}});
    fireEvent.click(screen.getByText("保存并对话"));
    fireEvent.change(await screen.findByLabelText("消息"),{target:{value:"晚上做什么？"}});
    fireEvent.click(screen.getByText("发送"));
    expect(await screen.findByText("今晚看星星吧。")).toBeTruthy();
    const calls=vi.mocked(authenticatedFetch).mock.calls;
    const chatCalls=calls.filter(([url])=>String(url).endsWith("/tavern/chat"));
    expect(chatCalls).toHaveLength(1);
    const body=String(chatCalls[0][1]?.body);
    expect(body).toContain("天文观测");
    expect(body).toContain("学校对面的面馆");
    expect(body).not.toMatch(/归乡人|林雁秋/);
});
