// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { MediaComposer, MediaResult, mediaMode } from "../app/tavern/MediaComposer";
import { playgroundApi } from "@/lib/api";

vi.mock("@/components/shared/ReferenceMaterialBrowser", () => ({default: ({onClose}: {onClose: () => void}) => <button onClick={onClose}>关闭素材库</button>}));
vi.mock("@/lib/utils", () => ({getAssetUrl:(path:string) => path}));
vi.mock("@/lib/api", () => ({api:{getProjects:async () => [{id:"town", title:"青溪镇"}]}, playgroundApi:{
    getUniArtModels:async () => ({models:[{id:"model", display_name:"测试",capabilities:["i2v"],params:{resolution:{options:["720p","1080p"],default:"720p"},ratio:{options:["16:9"]}},duration:{type:"fixed",value:5}}]}),
    generate:vi.fn(async () => ({id:"job"})),
    getGenerationStatus:vi.fn(async () => ({id:"job", mode:"t2i",status:"completed", outputs:[{id:"out",media_type:"image",media_path:"/shop.png"}]})),
    saveToLibrary:vi.fn(async () => ({})),
}}));

it("opens the asset library without a project and returns to the draft", async () => {
    const dialog = {open:true, close:vi.fn(function () { dialog.open = false; }), showModal:vi.fn(function () { dialog.open = true; })};
    const view = render(<MediaComposer video={false} prompt="粮铺" dialog={{current:dialog as unknown as HTMLDialogElement}} onResult={vi.fn()} />);
    await screen.findByText("青溪镇");
    const trigger = screen.getByRole("button", {name:"资产库"});
    fireEvent.click(trigger);
    expect(dialog.close).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", {name:"关闭素材库"}));
    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(screen.queryByText("关闭素材库")).toBeNull();
    expect(playgroundApi.generate).not.toHaveBeenCalled();
    view.unmount();
});

it("chooses the workbench mode from the media, independent of frames", () => {
    expect([0,1,2].map(count => mediaMode(true, count))).toEqual(["t2v","i2v","r2v"]);
    expect([0,1].map(count => mediaMode(false, count))).toEqual(["t2i","i2i"]);
});

it("reviews an image-to-video request before submitting once without a storyboard", async () => {
    const done = vi.fn();
    const view = render(<MediaComposer video initial={{path:"/shop.png",label:"粮铺"}} prompt="镜头轻推" dialog={{current:null}} onResult={done} />);
    await screen.findByText("青溪镇");
    await screen.findByText("测试");
    fireEvent.click(screen.getByText("预览生成参数"));
    expect(playgroundApi.generate).not.toHaveBeenCalled();
    expect(screen.getByLabelText("分辨率")).toHaveProperty("value", "720p");
    fireEvent.change(screen.getByLabelText("分辨率"), {target:{value:"1080p"}});
    expect(screen.queryByText("确认生成视频")).toBeNull();
    fireEvent.change(screen.getByLabelText("机位"), {target:{value:"过肩"}});
    fireEvent.click(screen.getByText("预览生成参数"));
    const button = screen.getByText("确认生成视频");
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(playgroundApi.generate).toHaveBeenCalledTimes(1);
    const request = vi.mocked(playgroundApi.generate).mock.calls[0][0];
    expect(request).toMatchObject({mode:"i2v",input_media:["/shop.png"],prompt:"镜头轻推\n机位：过肩",parameters:{resolution:"1080p",aspect_ratio:"16:9",duration:5}});
    expect(request).not.toHaveProperty("frame_id");
    view.unmount();
});

it("restores a result without resubmitting and saves only after confirmation", async () => {
    const video = vi.fn();
    render(<MediaResult id="job" onVideo={video} />);
    fireEvent.click(await screen.findByText("生成视频"));
    expect(video).toHaveBeenCalledWith("/shop.png");
    expect(playgroundApi.saveToLibrary).not.toHaveBeenCalled();
    const confirm = vi.spyOn(window,"confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    fireEvent.click(screen.getByText("保存为资产"));
    expect(playgroundApi.saveToLibrary).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("保存为资产"));
    await screen.findByText("已保存");
    expect(playgroundApi.saveToLibrary).toHaveBeenCalledExactlyOnceWith("job","out");
    confirm.mockRestore();
});
