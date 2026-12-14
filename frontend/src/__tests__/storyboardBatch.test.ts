// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { runStoryboardBatch } from "../lib/api";

afterEach(() => {
    vi.unstubAllGlobals();
    sessionStorage.clear();
});

it("resumes from the last complete event without a second submission", async () => {
    const encoder = new TextEncoder();
    const body = new ReadableStream({ start(controller) {
        controller.enqueue(encoder.encode("id: 7\nevent: frame_refine_start\n"));
        controller.enqueue(encoder.encode('data: {"frame_id":"first"}\n\nid: 8\n'));
        controller.close();
    }});
    const request = vi.fn()
        .mockResolvedValueOnce(Response.json({id:"task1"}))
        .mockResolvedValueOnce(new Response(body))
        .mockResolvedValueOnce(Response.json({status:"running"}))
        .mockResolvedValueOnce(new Response("event: batch_complete\ndata: {}\n\n"))
        .mockResolvedValueOnce(Response.json({status:"completed", result:{success:1, failed:0}}));
    vi.stubGlobal("fetch", request);
    const onEvent = vi.fn();
    await runStoryboardBatch("project", "refine_batch", onEvent);
    expect(request.mock.calls.filter(([, options]) => options?.method === "POST")).toHaveLength(1);
    expect(request.mock.calls[3][0]).toContain("/jobs/task1/events?since_sequence=7");
    expect(onEvent.mock.calls).toEqual([[{type:"frame_refine_start",frame_id:"first"}],
        [{type:"batch_complete",success:1,failed:0}]]);
});
