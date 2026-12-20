// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
    expect(body).not.toMatch(/归乡人|林雁秋|开放问题/);
});

it("keeps interview guidance with the writer preset after renaming", async()=>{
    vi.clearAllMocks();
    render(<Companion/>);
    fireEvent.click(await screen.findByText("使用作家预设 · 林笺"));
    fireEvent.change(screen.getByLabelText("名字"),{target:{value:"小笺"}});
    fireEvent.click(screen.getByText("保存并对话"));
    fireEvent.change(await screen.findByLabelText("消息"),{target:{value:"你怎么看？"}});
    fireEvent.click(screen.getByText("发送"));
    await screen.findByText("今晚看星星吧。");
    const call=vi.mocked(authenticatedFetch).mock.calls.find(([url])=>String(url).endsWith("/tavern/chat"));
    const {messages}=JSON.parse(String(call?.[1]?.body));
    expect(messages[0].content).toContain("明确拒绝就立刻停问");
    expect(messages[0].content).toContain("小笺");
    expect(messages.at(-1)).toEqual({role:"user",content:"你怎么看？"});
});

it('stores an apology during silence and replays it once before the next plan', async()=>{
    const fetch = vi.mocked(authenticatedFetch);
    render(<Companion/>);
    fireEvent.click(await screen.findByText('使用作家预设 · 林笺'));
    fireEvent.click(screen.getByText('保存并对话'));
    const input = await screen.findByLabelText('消息');
    fetch.mockClear();
    const kinds = ['pressure','apology','respect'];
    for (let index = 0; index < kinds.length; index++) {
        const kind = kinds[index];
        const reason = ['你不准拒绝','对不起','我尊重你的决定'][index];
        fetch.mockResolvedValueOnce(Response.json({participation:'silent',relationship:{kind,reason}}));
        fireEvent.change(input,{target:{value:reason}});
        fireEvent.click(screen.getByText('发送'));
        await waitFor(()=>expect(fetch.mock.calls).toHaveLength((index+1)*2));
        await waitFor(()=>expect(screen.queryByRole('status')).toBeNull());
    }
    const payloads = fetch.mock.calls.map(call=>JSON.parse(String(call[1]?.body)));
    expect(payloads[4].character.anger).toBeLessThan(payloads[2].character.anger);
    expect(payloads[5].turns.map((turn: {relationship:{kind:string}})=>turn.relationship.kind)).toEqual(['pressure','apology','respect']);
    expect(payloads[5].turns[1].reply).toBe('');
});

it('saves only the combined story when an older plan arrives late', async()=>{
    vi.clearAllMocks();
    render(<Companion/>);
    fireEvent.click(await screen.findByText('使用作家预设 · 林笺'));
    fireEvent.click(screen.getByText('保存并对话'));
    const input = await screen.findByLabelText('消息');
    const fetch = vi.mocked(authenticatedFetch);
    fetch.mockClear();
    let finish!: (response:Response)=>void;
    fetch.mockImplementationOnce(()=>new Promise<Response>(resolve=>{finish=resolve;}))
        .mockResolvedValueOnce(Response.json({participation:'wait'}));
    for (const value of ['那年我七岁','结果脚下一滑……']) {
        fireEvent.change(input,{target:{value}});
        fireEvent.click(screen.getByText('发送'));
    }
    await waitFor(()=>expect(fetch.mock.calls).toHaveLength(3));
    await act(async()=>finish(Response.json({participation:'reply'})));
    expect(fetch.mock.calls).toHaveLength(3);
    expect(JSON.parse(String(fetch.mock.calls[2][1]?.body)).turns).toEqual([
        expect.objectContaining({question:'那年我七岁\n结果脚下一滑……',reply:''})]);
    expect(screen.queryByText(/林笺 ·/)).toBeNull();
});
