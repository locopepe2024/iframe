// @vitest-environment jsdom
import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import TavernPage from "../app/tavern/page";
import after from "../app/tavern/2-江灼·交手后.json";
import { destinations } from "../app/tavern/sceneRules";

const { send, preview } = vi.hoisted(() => ({ send: vi.fn(), preview: vi.fn() }));
vi.mock("@/lib/api", () => ({ API_URL: "", api:{previewVoice:preview}, authenticatedFetch: send, getApiKeyIdentity: () => "test" }));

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
