// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { PublishedIdentity } from "@/app/tavern/PublishedIdentity";
import type { Opening } from "@/app/tavern/AuthorOpening";
import { publishedVoice } from "@/app/tavern/scriptLibrary";
import InteractiveStory from "@/app/interactive-story/page";

vi.mock("@/lib/api", () => ({getApiKeyIdentity: () => "player", api: {
    getPlatformReferenceLibrary: async () => ({resources: [
        { title:"第二集", episode_key:"two", episode_number:2, status:"active" },
        { title:"第一集", episode_key:"one", episode_number:1, status:"active" },
        { title:"未公开", episode_key:"three", episode_number:3, status:"candidate" },
        { title:"旧版", episode_key:"one", episode_number:1, status:"retired" },
    ].map(item => ({...item, kind:"worldbook", work_key:"fog", work_title:"雾港夜航", revision:1}))}),
}}));

it("keeps the chosen player separate from cast and remembers it only for that account", () => {
    const opening = {id:"fog-1",name:"船长", player:"访客",npcs:[{name:"水手"}]} as Opening;
    const start = vi.fn();
    const mount = (owner:string) => render(<PublishedIdentity opening={opening} owner={owner} onStart={start}/>);
    const view = mount("one");
    const field = screen.getByLabelText("我的角色");
    expect(screen.queryByLabelText(/虚拟伴侣/)).toBeNull();
    fireEvent.change(field,{target:{value:"水手"}});
    fireEvent.click(screen.getByText("开始 / 继续"));
    expect(start).not.toHaveBeenCalled();
    fireEvent.change(field,{target:{value:" 领航员 "}});
    fireEvent.click(screen.getByText("开始 / 继续"));
    expect(start).toHaveBeenCalledWith({player:"领航员"});
    view.unmount();
    const resumed = mount("one");
    expect(screen.getByDisplayValue("领航员")).toBeTruthy();
    resumed.unmount();
    mount("two");
    expect(screen.getByDisplayValue("访客")).toBeTruthy();
});

it("groups released episodes and excludes unpublished revisions", async () => {
    history.replaceState(null, "", "/interactive-story");
    const view = render(<InteractiveStory />);
    expect(await screen.findByText("已发布 2 集")).toBeTruthy();
    view.unmount();
    history.replaceState(null, "", "/interactive-story?book=fog");
    render(<InteractiveStory />);
    const episodes = await screen.findAllByRole("listitem");
    expect(episodes.map(item => item.textContent?.includes("第一集"))).toEqual([true, false]);
    expect(screen.queryByText(/未公开|旧版/)).toBeNull();
    expect(screen.getAllByRole("link", {name:"开始 / 继续"}).map(link => link.getAttribute("href"))).toEqual([
        "/tavern?book=fog&published=one", "/tavern?book=fog&published=two",
    ]);
});

it("keeps same-name published voices separate and leaves an unbound lead silent", () => {
    expect(publishedVoice("江灼", "first")?.voice_id).toBe("first");
    expect(publishedVoice("江灼", "second")?.voice_id).toBe("second");
    expect(publishedVoice("江灼", "")).toBeNull();
});
