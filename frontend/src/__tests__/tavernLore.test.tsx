// @vitest-environment jsdom
import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import TavernPage from "../app/tavern/page";
import after from "../app/tavern/2-江灼·交手后.json";
import { destinations } from "../app/tavern/sceneRules";

const { send } = vi.hoisted(() => ({ send: vi.fn() }));
vi.mock("@/lib/api", () => ({ API_URL: "", authenticatedFetch: send, getApiKeyIdentity: () => "test" }));

afterEach(() => { cleanup(); localStorage.clear(); send.mockReset(); });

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
