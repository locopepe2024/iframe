// @vitest-environment jsdom
import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import TavernPage from "../app/tavern/page";
import InteractiveStory from "../app/interactive-story/page";
import after from "../app/tavern/2-江灼·交手后.json";
import { destinations } from "../app/tavern/sceneRules";

const { send, preview } = vi.hoisted(() => ({ send: vi.fn(), preview: vi.fn() }));
beforeEach(()=>{
    preview.mockReset();
    vi.spyOn(HTMLMediaElement.prototype,"play").mockResolvedValue(undefined);
});
afterEach(()=>vi.restoreAllMocks());
it("logs blocked autoplay, manual playback and completion on the original turn", async()=>{
    window.history.replaceState(null,"","#after");
    vi.mocked(HTMLMediaElement.prototype.play).mockRejectedValueOnce(new DOMException("blocked","NotAllowedError"));
    preview.mockResolvedValueOnce({url:"/test.mp3"});
    render(<TavernPage/>);
    fireEvent.click(screen.getByLabelText("朗读江灼对白"));
    submit("你是谁");
    await screen.findByText("请点播放收听对白。");
    const audio=screen.getByLabelText("江灼对白");
    fireEvent.playing(audio);
    fireEvent.ended(audio);
    submit("观察四周");
    expect(records()[0].performance.events.map((event:{state:string})=>event.state)).toEqual(["synthesizing","ready","blocked","playing","completed"]);
});
function submit(text:string) {
    fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:text}});
    fireEvent.click(screen.getByRole("button",{name:"发送"}));
}
function records() {
    return Object.keys(localStorage).filter(key=>key.startsWith("tavern.playtest.")).sort().map(key=>JSON.parse(localStorage.getItem(key)!));
}
it("keeps text available after unstructured replies and failed synthesis", async()=>{
    window.history.replaceState(null,"","#after");
    send.mockResolvedValueOnce({ok:true,json:async()=>({reply:"且慢。"})});
    preview.mockRejectedValueOnce(new Error("unavailable"));
    render(<TavernPage/>);
    fireEvent.click(screen.getByLabelText("朗读江灼对白"));
    submit("等等");
    await screen.findByText("江灼：且慢。");
    submit("你是谁");
    await screen.findByText("对白朗读暂时不可用。");
    submit("观察四周");
    expect(records().map(row=>row.performance?.playback)).toEqual(["invalid_format","synthesis_failed",undefined]);
});
it("discards delayed synthesis after switching off", async()=>{
    window.history.replaceState(null,"","#after");
    let resolve!: (value:{url:string})=>void;
    const pending = new Promise<{url:string}>(done=>{resolve=done;});
    preview.mockReturnValueOnce(pending);
    render(<TavernPage/>);
    const toggle = screen.getByLabelText("朗读江灼对白");
    fireEvent.click(toggle);
    submit("你是谁");
    fireEvent.click(toggle);
    submit("观察四周");
    resolve({url:"/old.mp3"});
    await pending;
    expect(records()[0].performance.playback).toBe("interrupted");
    expect(screen.queryByLabelText("江灼对白")).toBeNull();
});
it("keeps one session across the duel, refusal, departure and next opening",async()=>{
    window.history.replaceState(null,"","#before");
    for (const line of ["我不走。","好，我这就走。"] ) send.mockResolvedValueOnce({ok:true,json:async()=>({reply:JSON.stringify({line,leave:true})})});
    render(<TavernPage/>);
    submit("见证交手");
    submit("你走吧");
    await screen.findByText("江灼：我不走。");
    expect(screen.queryByText("下一场 · 屋檐密谈")).toBeNull();
    submit("你走吧");
    fireEvent.click(await screen.findByText("下一场 · 屋檐密谈"));
    submit("观察四周");
    const rows=records();
    expect(new Set(rows.map(row=>row.session)).size).toBe(1);
    expect(rows.map(row=>row.turn)).toEqual([1,2,3,4]);
    expect(rows[2]).toMatchObject({dialogue:{speaker:"江灼"},action:{actor:"江灼"},narration:expect.stringContaining("离开"),state_delta:{exit:"江灼"},scene:{npcs:[{present_in_scene:false},{present_in_scene:true}]}});
});
vi.mock("@/lib/api", () => ({ API_URL: "", api:{previewVoice:preview, listSeries:async()=>[]}, authenticatedFetch: send, getApiKeyIdentity: () => "test" }));

it("defaults to the first meeting while allowing the post-duel opening", async()=>{
    window.history.replaceState(null,"","/interactive-story?book=wulin&chapter=street");
    render(<InteractiveStory/>);
    const first = await screen.findByRole("button",{name:"长街初遇"});
    expect(first).toHaveAttribute("aria-pressed","true");
    const afterDuel = screen.getByRole("button",{name:"长街收剑"});
    fireEvent.click(afterDuel);
    expect(afterDuel).toHaveAttribute("aria-pressed","true");
    expect(first).toHaveAttribute("aria-pressed","false");
});

it.each([
    [409,"UniArt API key is not configured for this user","当前工作区未配置"],
    [409,"other conflict","模型暂未返回回复"],
    [401,"expired","登录已失效"],
] as const)("keeps input available after %s %s",async(status, detail, expected)=>{
    window.history.replaceState(null,"","/tavern#before");
    send.mockResolvedValueOnce({ok:false,status,json:async()=>({detail})});
    render(<TavernPage/>);
    submit("你怎么看他？");
    expect(await screen.findByRole("alert")).toHaveTextContent(expected);
    expect(screen.getByLabelText("试玩提问")).toHaveValue("你怎么看他？");
    expect(screen.getByRole("button",{name:"发送"})).toBeEnabled();
    expect(records()[0].status).toBe("error");
    submit("观察四周");
    expect(screen.queryByRole("alert")).toBeNull();
});

it("reads the performed line with Jiang Zhuo's voice and skips scene observations", async () => {
    window.history.replaceState(null, "", "#after");
    send.mockResolvedValue({ok:true,json:async()=>({reply:JSON.stringify({line:"退开。",emotion:"愤怒"})})});
    preview.mockResolvedValue({url:"/studio/media/test.mp3"});
    render(<TavernPage />);
    fireEvent.click(screen.getByLabelText("朗读江灼对白"));
    for (const question of ["你怎么看？", "这是哪里"]) {
        fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:question}});
        fireEvent.click(screen.getByRole("button", {name:"发送"}));
        if (question === "你怎么看？") await screen.findByText("江灼：退开。");
    }
    expect(preview).toHaveBeenCalledExactlyOnceWith({text:"退开。",instructions:"愤怒",voice_id:"uniart:speech-2.8-turbo:female-yujie-jingpin"});
    expect(screen.queryByLabelText("江灼对白")).toBeNull();
});

afterEach(() => { cleanup(); localStorage.clear(); send.mockReset(); });

it.each([
    ["摸你脸", "放尊重点，别碰我。"],
    ["我们才见面，我能摸你的脸吗？", "不成，你也知道才见面，我可没许你这份亲近。"],
])("adjudicates contact after %s and answers location from scene state", async (request, refusal) => {
    window.history.replaceState(null, "", "#after");
    send.mockResolvedValue({ok:true, json:async () => ({reply:refusal, model:"test"})});
    render(<TavernPage />);
    const submit = (question: string) => {
        fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:question}});
        fireEvent.click(screen.getByRole("button", {name:"发送"}));
    };
    submit(request);
    await screen.findByText("江灼：" + refusal);
    submit("我顺势抓住你的手，吻了一下");
    submit("这是哪里");
    const rows = Object.keys(localStorage).filter(k => k.startsWith("tavern.playtest.")).sort()
        .map(k => JSON.parse(localStorage.getItem(k)!));
    expect(rows[1]).toMatchObject({dialogue:null, narration:"江灼避开了，你没有碰到她。", state_delta:{}});
    expect(rows[2]).toMatchObject({dialogue:null, narration:"你现在的位置是青溪镇长街。", system:{intent:"观察"}});
    expect(send).toHaveBeenCalledTimes(1);
});

it("keeps both NPCs on the street after the player boards", () => {
    window.location.hash = "after";
    render(<TavernPage />);
    for (const question of ["我登船了", "你是谁？", "前往江宁城"]) {
        fireEvent.change(screen.getByLabelText("试玩提问"), { target: { value: question } });
        fireEvent.click(screen.getByRole("button", { name: "发送" }));
    }
    const records = Object.keys(localStorage).filter(key => key.startsWith("tavern.playtest."))
        .sort().map(key => JSON.parse(localStorage.getItem(key)!));
    expect(records.map(r => r.scene.player.location)).toEqual(["船上", "船上", "江宁城"]);
    for (const row of records) {
        expect(row.dialogue).toBeNull();
        expect(row.scene.npcs).toEqual(["江灼", "苏砚"].map(name => ({
            name, location: "青溪镇长街", present_in_scene: false, contact_state: "已离开",
        })));
    }
    expect(send).not.toHaveBeenCalled();
});

it.each([
    { q: "江少侠怎么看？", matched: [2], injected: [2] },
    { q: "江宁城在哪里？", matched: [-1], injected: [-1] },
    { q: "嗯。", matched: [], injected: [0, 1, 2, 3] },
])("keeps the request and export consistent for $q", async ({ q, matched, injected }) => {
    window.location.hash = "after";
    send.mockResolvedValue({ ok: true, json: async () => ({ reply: "听见了。", model: "test" }) });
    render(<TavernPage />);
    fireEvent.change(screen.getByLabelText("试玩提问"), { target: { value: q } });
    fireEvent.click(screen.getByRole("button", { name: "发送" }));
    await waitFor(() => expect(screen.getByText("江灼：听见了。")).toBeInTheDocument());
    const record = JSON.parse(localStorage.getItem(Object.keys(localStorage).find(k => k.startsWith("tavern.playtest."))!)!);
    const messages = JSON.parse(send.mock.calls[0][1].body).messages;
    expect(record.request.messages).toEqual(messages);
    expect(record.hits).toEqual(matched);
    expect(record.injectedIds).toEqual(injected);
    for (const entry of [...after.data.character_book.entries, { id: -1, content: destinations.江宁城 }]) {
        expect(messages[0].content.includes(entry.content)).toBe(injected.includes(entry.id));
    }
});
