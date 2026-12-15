// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { CandidateImage } from "../app/tavern/CandidateImage";
import { api } from "@/lib/api";

vi.mock("@/lib/api", () => ({api: {
    getProjects: async () => [{id:"project", title:"青溪镇"}],
    getProject: async () => ({frames:[{id:"shot", description:"粮铺"}]}),
    previewFrameCandidate: vi.fn(), renderFrameCandidate: vi.fn(),
}}));
vi.mock("@/lib/utils", () => ({getAssetUrl:(url:string) => url}));

it("blocks missing references and submits only the reviewed candidate once", async () => {
    const preview = {prompt:"最终画面",negative_prompt:"字幕",context_token:"review",model:"test",aspect_ratio:"16:9",size:"1024*576",character_ids:["hero"],scene_id:null};
    vi.mocked(api.previewFrameCandidate)
        .mockResolvedValueOnce({...preview, reference_asset_labels:["江灼（无参考图）"]})
        .mockResolvedValueOnce({...preview, reference_asset_labels:["江灼（已选参考图）"]});
    vi.mocked(api.renderFrameCandidate).mockResolvedValue({image_url:"/view.png"});
    const result = vi.fn();
    render(<CandidateImage prompt="草稿" cast={["江灼"]} onResult={result} />);
    fireEvent.click(screen.getByText("选用项目分镜参考"));
    fireEvent.change(await screen.findByLabelText("参考项目"), {target:{value:"project"}});
    await screen.findByText(/1 · 粮铺/);
    const select = screen.getByLabelText("参考分镜");
    fireEvent.change(select, {target:{value:"shot"}});
    fireEvent.click(screen.getByText("预览生成参数"));
    await screen.findByRole("alert");
    expect(screen.queryByText("确认生成 1 张候选图")).toBeNull();
    fireEvent.change(select, {target:{value:""}});
    fireEvent.change(select, {target:{value:"shot"}});
    fireEvent.click(screen.getByText("预览生成参数"));
    const confirm = await screen.findByText("确认生成 1 张候选图");
    expect(api.renderFrameCandidate).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await waitFor(() => expect(result).toHaveBeenCalledWith("/view.png"));
    expect(api.renderFrameCandidate).toHaveBeenCalledExactlyOnceWith("project","shot","最终画面","字幕","review");
});
