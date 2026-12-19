// @vitest-environment jsdom
import React from "react";
import { toast } from '@/store/toastStore';
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { parsePerformance } from "../app/tavern/performance";
import TavernPage from "../app/tavern/page";
import { DesignCatalog as InteractiveStory } from "../app/worldbook-design/DesignCatalog";
import after from "../app/tavern/2-江灼·交手后.json";
import { destinations } from "../app/tavern/sceneRules";

const { send, preview } = vi.hoisted(() => ({ send: vi.fn(), preview: vi.fn() }));
vi.mock('../app/tavern/storySource', () => ({hasStorySource: () => true}));
beforeEach(()=>{
    vi.spyOn(toast, 'error').mockReturnValue('error-toast');
    preview.mockReset();
    vi.spyOn(HTMLMediaElement.prototype,"play").mockResolvedValue(undefined);
});
afterEach(() => {
    sessionStorage.clear();
    window.history.replaceState(null, "", location.pathname);
    vi.restoreAllMocks();
});

it("resolves the same title against each script and rejects absent speakers", async () => {
    const npc = {id:"a", name:"林青", aliases:"掌柜、林叔", persona:"", knowledge:"", present:true};
    const raw = JSON.stringify({speeches:[{speaker:"掌柜",text:"请进。"}]});
    expect(parsePerformance(raw,"小雨",[npc]).speeches?.[0]).toMatchObject({speakerId:"a", speaker:"林青"});
    expect(parsePerformance(raw,"小雨",[{...npc,id:"b",name:"叶白"}]).reply).toBe("叶白：请进。");
    expect(() => parsePerformance(raw,"小雨",[{...npc,present:false}])).toThrow("不在场");
});

it("opens both tavern sections before starting a conversation", async () => {
    render(<TavernPage />);
    const draft = await screen.findByLabelText("试玩提问");
    fireEvent.change(draft,{target:{value:"留在输入框的草稿"}});
    fireEvent.click(screen.getByRole("button", {name:"酒馆大厅"}));
    expect(screen.getByText("选择开场")).toBeVisible();
    fireEvent.click(screen.getByRole("button", {name:"本场人物"}));
    expect(screen.getByText("近期关系记忆")).toBeVisible();
    fireEvent.click(screen.getByRole("button", {name:"创作管理"}));
    expect(screen.getByText("生成草稿")).toBeVisible();
    fireEvent.click(screen.getByRole("button", {name:/返回对话/}));
    expect(screen.getByDisplayValue("留在输入框的草稿")).toBeVisible();
    expect(send).not.toHaveBeenCalled();
});

it("restores the shopkeeper's answer and keeps the speaker in the next request", async () => {
    const reply = JSON.stringify({speeches:[{speaker:"掌柜",text:"在呢。"}], emotion:"愤怒"});
    send.mockResolvedValueOnce({ok:true,json:async () => ({reply})})
        .mockResolvedValueOnce({ok:true,json:async () => ({reply:JSON.stringify({speeches:[{speaker:"掌柜",text:"往东走。"},{speaker:"江灼",text:"多谢。"}]})})});
    const page = render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    submit("掌柜的在么？");
    const answer = await screen.findByText("掌柜：在呢。");
    expect(answer.closest("article")!.textContent).not.toContain("愤怒");
    page.unmount();
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    await screen.findByText("掌柜：在呢。");
    submit("先不去码头，问掌柜怎么走");
    await screen.findByText("掌柜：往东走。");
    expect(screen.getByText("江灼：多谢。")).toBeTruthy();
    expect(JSON.parse(send.mock.calls[1][1].body).messages.at(-2).content).toContain("掌柜：在呢。");
});

it("opens a saved letter locally and includes the clue in a follow-up", async () => {
    const storyObject = {kind:"letter", title:"旧信", body:"桥头见。"};
    const reply = JSON.stringify({line:"看看这封信。", storyObject});
    send.mockResolvedValueOnce({ok:true, json:async () => ({reply})})
        .mockResolvedValueOnce({ok:true, json:async () => ({reply:"在东边。"})});
    const page = render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:"有什么消息？"}});
    fireEvent.click(screen.getByRole("button", {name:"发送"}));
    await screen.findByText("旧信");
    page.unmount();
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:"桥在哪里？"}});
    const title = await screen.findByText("旧信");
    fireEvent.click(title);
    expect(title.closest("details")?.open).toBe(true);
    fireEvent.click(title);
    expect(title.closest("details")?.open).toBe(false);
    expect(send).toHaveBeenCalledTimes(1);
    expect(screen.getByDisplayValue("桥在哪里？")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", {name:"发送"}));
    await screen.findByText(/在东边。/);
    expect(JSON.parse(send.mock.calls[1][1].body).messages.at(-2).content).toContain("桥头见。");
});

it("renders the current turn's choices without inventing old replies when the topic changes", async () => {
    const responses = ["他身手不差，凭什么就说是他让着我？", JSON.stringify({line:"去哪儿还没定。", choices:["要不要同行？", "那就此别过。"]}), "走吧。"];
    for (const reply of responses) send.mockResolvedValueOnce({ok:true, json:async () => ({reply})});
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    const ask = (value: string) => {
        fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value}});
        fireEvent.click(screen.getByRole("button", {name:"发送"}));
    };
    ask("他在让你吧？");
    await screen.findByText(/凭什么就说/);
    expect(screen.queryByText("他一直在让着你。")).toBeNull();
    ask("一会你去哪");
    await screen.findByText("你怎么回应？");
    fireEvent.click(screen.getByRole("button", {name:"要不要同行？"}));
    await screen.findByText("已选：要不要同行？");
    expect(screen.queryByRole("button", {name:"那就此别过。"})).toBeNull();
    expect(send).toHaveBeenCalledTimes(3);
});

it("shows the character's expression and actual relationship changes under the original line", async () => {
    const reply = JSON.stringify({line:"你是在试探我？", emotion:"愤怒", relationship:{kind:"test", reason:"玩家承认试探"}});
    send.mockResolvedValueOnce({ok:true, json:async () => ({reply})})
        .mockResolvedValueOnce({ok:true, json:async () => ({reply:"先让我想想。"})});
    const page = render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    const ask = (value: string) => {
        fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value}});
        fireEvent.click(screen.getByRole("button", {name:"发送"}));
    };
    ask("刚才是在试探你");
    await screen.findByText("信任 −13");
    ask("我明白了");
    await screen.findByText(/先让我想想/);
    expect(JSON.parse(send.mock.calls[1][1].body).messages[0].content).toContain('"emotion":"愤怒"');
    page.unmount();
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    const delta = screen.getByText("信任 −13");
    expect(delta.closest("article")?.textContent).toContain("愤怒");
    expect(screen.getAllByText("信任 −13")).toHaveLength(1);
    fireEvent.click(delta);
    expect(delta.closest("details")?.open).toBe(true);
    expect(send).toHaveBeenCalledTimes(2);
});

it("investigates an object once, restores its finding and keeps the next scene in context", async () => {
    const targets = [{kind:"item", name:"麻袋", detail:"袋角有字", action:"观察麻袋上的标记"}];
    const replies = [
        {line:"留意袋角。", exploration:{location:"粮铺", targets}},
        {line:"这字有些眼熟。", exploration:{location:"粮铺", finding:"袋角印着江字", openQuestion:"谁送来的？", targets:[]}},
        {line:"问问掌柜吧。"},
    ];
    for (const reply of replies) send.mockResolvedValueOnce({ok:true, json:async () => ({reply:JSON.stringify(reply)})});
    const page = render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    const ask = (value: string) => {
        fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value}});
        fireEvent.click(screen.getByRole("button", {name:"发送"}));
    };
    ask("往粮铺那边走。");
    fireEvent.click(await screen.findByRole("button", {name:"观察麻袋上的标记"}));
    await screen.findByText("袋角印着江字");
    page.unmount();
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    expect(screen.getAllByText("观察麻袋上的标记")).toHaveLength(1);
    expect(screen.queryByRole("button", {name:"观察麻袋上的标记"})).toBeNull();
    ask("谁送来的？");
    await screen.findByText(/问问掌柜吧/);
    expect(send).toHaveBeenCalledTimes(3);
    expect(JSON.parse(send.mock.calls[2][1].body).messages[0].content).toContain("袋角印着江字");
});

it("carries the chosen destination and its surroundings into the next turn after reload", async () => {
    const replies = [
        JSON.stringify({line:"往哪边走由你挑。", choices:["往粮铺那边走。", "沿长街往另一头走。"]}),
        JSON.stringify({line:"你看那边。", narration:"粮铺门前，掌柜正望着街口。", choices:["问问掌柜。", "看看街口。"]}),
        "他在等送粮的人。",
    ];
    for (const reply of replies) send.mockResolvedValueOnce({ok:true, json:async () => ({reply})});
    const page = render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:"要不要一起走一段？"}});
    fireEvent.click(screen.getByRole("button", {name:"发送"}));
    fireEvent.click(await screen.findByRole("button", {name:"往粮铺那边走。"}));
    await screen.findByText("旁白：粮铺门前，掌柜正望着街口。");
    expect(send).toHaveBeenCalledTimes(2);
    page.unmount();
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    fireEvent.click(await screen.findByRole("button", {name:"问问掌柜。"}));
    await screen.findByText(/他在等送粮的人/);
    const messages = JSON.parse(send.mock.calls[2][1].body).messages;
    expect(messages.at(-2).content).toBe("旁白：粮铺门前，掌柜正望着街口。\n你看那边。");
    expect(messages.at(-1).content).toBe("【玩家已选择以下回应】\n问问掌柜。");
    expect(send).toHaveBeenCalledTimes(3);
});

it("offers a one-click response when the destination is undecided in plain dialogue", async () => {
    send.mockResolvedValueOnce({ok:true, json:async () => ({reply:"我还没定，先离开这条街，省得再听那些大道理。"})})
        .mockResolvedValueOnce({ok:true, json:async () => ({reply:"好，一起走吧。"})});
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    const input = screen.getByLabelText("试玩提问");
    fireEvent.change(input, {target:{value:"一会你去哪？"}});
    fireEvent.click(screen.getByRole("button", {name:"发送"}));
    const option = await screen.findByRole("button", {name:"要不要一起走一段？"});
    expect(send).toHaveBeenCalledTimes(1);
    fireEvent.change(input, {target:{value:"未发草稿"}});
    fireEvent.click(option);
    await screen.findByText("已选：要不要一起走一段？");
    expect(send).toHaveBeenCalledTimes(2);
    expect(JSON.parse(send.mock.calls[1][1].body).messages.at(-1).content).toBe("【玩家已选择以下回应】\n要不要一起走一段？");
    expect(screen.getByDisplayValue("未发草稿")).toBeTruthy();
});

it("retries a failed choice without sending the draft and restores the locked choice", async () => {
    const reply = JSON.stringify({line:"有什么事？", choices:["说明来意", "保持沉默"]});
    send.mockResolvedValueOnce({ok:true, json:async () => ({reply})})
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce({ok:true, json:async () => ({reply:"我知道了。"})});
    const page = render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    const input = screen.getByLabelText("试玩提问");
    fireEvent.change(input, {target:{value:"我有件事想说"}});
    fireEvent.click(screen.getByRole("button", {name:"发送"}));
    const choice = await screen.findByRole("button", {name:"说明来意"});
    fireEvent.change(input, {target:{value:"未发送的草稿"}});
    fireEvent.click(choice);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('本轮对话未完成')));
    expect(screen.getByDisplayValue("未发送的草稿")).toBeTruthy();
    fireEvent.click(choice);
    await screen.findByText("已选：说明来意");
    page.unmount();
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    expect(screen.getByDisplayValue("未发送的草稿")).toBeTruthy();
    const selected = screen.getByText("已选：说明来意");
    fireEvent.click(selected);
    expect(selected.closest("details")?.open).toBe(true);
    expect(screen.queryByRole("button", {name:"保持沉默"})).toBeNull();
    expect(screen.queryByRole("group", {name:"剧情选择"})).toBeNull();
    expect(send).toHaveBeenCalledTimes(3);
    expect(JSON.parse(send.mock.calls[2][1].body).messages.at(-1).content).toBe("【玩家已选择以下回应】\n说明来意");
});

it("does not resubmit an interrupted turn after reload", async () => {
    send.mockReturnValue(new Promise(() => {}));
    const page = render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:"今天的市集怎么样？"}});
    fireEvent.click(screen.getByRole("button", {name:"发送"}));
    page.unmount();
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    expect(screen.getByDisplayValue("今天的市集怎么样？")).toBeTruthy();
    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('上一轮结果未确认'));
    expect(send).toHaveBeenCalledTimes(1);
});

it("restores the draft and completed turns without regenerating similar replies", async () => {
    window.history.replaceState(null, "", "#after");
    send.mockResolvedValue({ok:true, json:async () => ({reply:"我们在长街相遇。", model:"test"})});
    const page = render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    for (const question of ["你还记得那天吗？", "那天还发生了什么？"]) {
        fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:question}});
        fireEvent.click(screen.getByRole("button", {name:"发送"}));
        await waitFor(() => expect((screen.getByLabelText("试玩提问") as HTMLInputElement).value).toBe(""));
    }
    fireEvent.change(screen.getByLabelText("试玩提问"), {target:{value:"未发送"}});
    page.unmount();
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    expect(screen.getByDisplayValue("未发送")).toBeTruthy();
    expect(screen.getAllByText("江灼：我们在长街相遇。")).toHaveLength(2);
    expect(send).toHaveBeenCalledTimes(2);
});
it("logs blocked autoplay, manual playback and completion on the original turn", async()=>{
    window.history.replaceState(null,"","#after");
    vi.mocked(HTMLMediaElement.prototype.play).mockRejectedValueOnce(new DOMException("blocked","NotAllowedError"));
    preview.mockResolvedValueOnce({url:"/test.mp3"});
    render(<TavernPage/>);
    await screen.findByLabelText("试玩提问");
    fireEvent.click(await screen.findByLabelText("自动朗读角色对白"));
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
    preview.mockResolvedValueOnce({url:"/plain.mp3"}).mockRejectedValueOnce(new Error("unavailable"));
    render(<TavernPage/>);
    await screen.findByLabelText("试玩提问");
    fireEvent.click(await screen.findByLabelText("自动朗读角色对白"));
    submit("等等");
    await screen.findByText("江灼：且慢。");
    await screen.findByLabelText("江灼对白");
    expect(preview).toHaveBeenCalledWith(expect.objectContaining({text:"且慢。",instructions:"平静"}));
    submit("你是谁");
    await screen.findByText("对白合成失败，请点击播放重试。");
    submit("观察四周");
    expect(records().map(row=>row.performance?.playback)).toEqual(["interrupted","synthesis_failed",undefined]);
});
it("previews the voice and replays a single line without another synthesis", async()=>{
    preview.mockResolvedValue({url:"/voice.mp3"});
    render(<TavernPage/>);
    await screen.findByLabelText("试玩提问");
    fireEvent.click(await screen.findByRole("button",{name:"试听音色"}));
    await screen.findByLabelText("江灼对白");
    submit("你是谁");
    const play = screen.getByRole("button",{name:"播放第1条对白"});
    fireEvent.click(play);
    await screen.findByLabelText("江灼对白");
    fireEvent.click(play);
    await waitFor(()=>expect(HTMLMediaElement.prototype.play).toHaveBeenCalledTimes(3));
    expect(preview).toHaveBeenCalledTimes(2);
});
it("discards delayed synthesis after switching off", async()=>{
    window.history.replaceState(null,"","#after");
    let resolve!: (value:{url:string})=>void;
    const pending = new Promise<{url:string}>(done=>{resolve=done;});
    preview.mockReturnValueOnce(pending);
    render(<TavernPage/>);
    await screen.findByLabelText("试玩提问");
    const toggle = await screen.findByLabelText("自动朗读角色对白");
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
    await screen.findByLabelText("试玩提问");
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
vi.mock("@/lib/api", () => ({ API_URL: "", api:{getVoices:async()=>[{id:"uniart:speech-2.8-turbo:female-yujie-jingpin"}], previewVoice:preview, listSeries:async()=>[], getProjects:async()=>[]}, authenticatedFetch: (url:string,options:unknown) => url.endsWith("/tavern/player") ? Promise.resolve({ok:true,json:async () => ({player:"a".repeat(64)})}) : send(url,options), getApiKeyIdentity: () => "test" }));

it("restores auto-read after reopening without synthesizing existing dialogue", async () => {
    window.history.replaceState(null, "", "/tavern#after");
    const first = render(<TavernPage />);
    fireEvent.click(await screen.findByLabelText("自动朗读角色对白"));
    first.unmount();
    render(<TavernPage />);
    expect((await screen.findByLabelText("自动朗读角色对白") as HTMLInputElement).checked).toBe(true);
    expect(preview).not.toHaveBeenCalled();
});

it("guides angry delivery only for spoken turns and preserves the model's punctuation", async () => {
    window.history.replaceState(null, "", "/tavern#before");
    const line = "你看着我！把刚才那句话，再说一遍！";
    send.mockResolvedValueOnce({ ok: true, json: async () => ({ reply: "我听着。" }) });
    send.mockResolvedValueOnce({ ok: true, json: async () => ({ reply: JSON.stringify({ line, emotion: "愤怒" }) }) });
    preview.mockResolvedValueOnce({ url: "test.mp3" });
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    submit("你听见了吗？");
    await screen.findByText(/我听着。/);
    expect(send.mock.calls.at(-1)?.[1].body).not.toContain("愤怒时");
    fireEvent.click(screen.getByLabelText(/自动朗读角色对白/));
    submit("你是不敢反驳吗？");
    await waitFor(() => expect(preview).toHaveBeenCalled());
    const { messages } = JSON.parse(send.mock.calls.at(-1)?.[1].body);
    const prompt = messages.find((message: { role: string }) => message.role === "system").content;
    expect(prompt).toContain("当众污蔑");
    expect(prompt).toContain("普通争执");
    expect(prompt).toContain("不要套用固定开场白");
    expect(prompt).toContain("简短的口语反问");
    expect(prompt).toContain("收尾保留怒气");
    expect(prompt).not.toContain("少胡说");
    expect(preview).toHaveBeenLastCalledWith({ text: line, voice_id: expect.any(String), instructions: "愤怒" });
});

it("clears the selected delivery after a local identity reply", async () => {
    window.history.replaceState(null, "", "/tavern#before");
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    fireEvent.click(screen.getByText("玩家语气 · 自动"));
    fireEvent.change(screen.getByLabelText("表达意图"), { target: { value: "质问" } });
    submit("你是谁？");
    await screen.findByText(/我是江灼，江湖人叫我赤焰女/);
    expect(screen.getByLabelText("表达意图")).toHaveValue("自动");
    expect(send).not.toHaveBeenCalled();
});

it("keeps player delivery through retries, separate from the character voice", async () => {
    window.history.replaceState(null, "", "/tavern#before");
    send.mockResolvedValueOnce({ ok: false, status: 401 });
    send.mockResolvedValueOnce({ ok: true, json: async () => ({ reply: JSON.stringify({ line: "多谢夸奖。", emotion: "平静" }) }) });
    preview.mockResolvedValue({ url: "/test.mp3" });
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
    fireEvent.click(await screen.findByLabelText("自动朗读角色对白"));
    fireEvent.change(screen.getByLabelText("玩家情绪"), { target: { value: "愤怒" } });
    fireEvent.change(screen.getByLabelText("情绪强度"), { target: { value: "强" } });
    fireEvent.change(screen.getByLabelText("表达意图"), { target: { value: "讥讽" } });
    submit("你可真厉害");
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.getByLabelText("表达意图")).toHaveValue("讥讽");
    submit("你可真厉害");
    await waitFor(() => expect(preview).toHaveBeenCalled());
    const { messages } = JSON.parse(send.mock.calls[1][1].body);
    expect(messages.at(-1).content).toBe("你可真厉害");
    expect(messages[0].content).toContain("玩家情绪：愤怒、情绪强度：强、表达意图：讥讽");
    expect(records().at(-1).playerDelivery).toEqual({ emotion: "愤怒", intensity: "强", intent: "讥讽" });
    expect(preview).toHaveBeenCalledWith(expect.objectContaining({ instructions: "平静" }));
    expect(screen.getByLabelText("玩家情绪")).toHaveValue("自动");
    expect(screen.getByLabelText("情绪强度")).toHaveValue("自动");
    expect(screen.getByLabelText("表达意图")).toHaveValue("自动");
});

it("does not offer the retired demo through an old design link", async()=>{
    window.history.replaceState(null,"","/interactive-story?book=wulin&chapter=street");
    render(<InteractiveStory/>);
    expect(await screen.findByText('当前工作区没有作品。')).toBeVisible();
    expect(screen.queryByText('武林传')).toBeNull();
    expect(screen.queryByRole('button',{name:'开始试玩'})).toBeNull();
});

it.each([
    [409,"UniArt API key is not configured for this user","当前工作区未配置"],
    [409,"other conflict","HTTP 409"],
    [502,"uniart_auth_failed","UniArt 认证失败"],
    [502,"other upstream error","HTTP 502"],
    [401,"expired","登录已失效"],
] as const)("keeps input available after %s %s",async(status, detail, expected)=>{
    window.history.replaceState(null,"","/tavern#before");
    send.mockResolvedValueOnce({ok:false,status,json:async()=>({detail})});
    render(<TavernPage/>);
    await screen.findByLabelText("试玩提问");
    submit("你怎么看他？");
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining(expected)));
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
    await screen.findByLabelText("试玩提问");
    fireEvent.click(await screen.findByLabelText("自动朗读角色对白"));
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
    await screen.findByLabelText("试玩提问");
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

it("keeps both NPCs on the street after the player boards", async () => {
    window.location.hash = "after";
    render(<TavernPage />);
    await screen.findByLabelText("试玩提问");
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
    await screen.findByLabelText("试玩提问");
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
