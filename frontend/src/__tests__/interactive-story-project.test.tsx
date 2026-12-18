// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { DesignCatalog as InteractiveStory } from "@/app/worldbook-design/DesignCatalog";
import { AuthorOpening } from "@/app/tavern/AuthorOpening";

vi.mock("@/lib/scriptEditorApi", () => ({scriptEditorApi:{
    startScriptRewrite: async (input:{project_id:string;model:string;selected_text:string}) => ({
        id:"rewrite",status:"completed",result:{draft:input.project_id === "fog" && input.model === "deepseek-v4.1-flash" && !input.selected_text.includes("请进") ? "雾散了吗？" : "错误场次或模型"},
    }),
}}));
vi.mock("@/lib/api", () => ({getApiKeyIdentity: () => "tester",api: {
    getPolishOptimizers: async () => ({default_provider:"llm",providers:[{id:"llm",label:"LLM"},{id:"deepseek",label:"DeepSeek"}]}),

    listSeries: async () => [{id:"series",title:"系列作品"}],
    getSeriesEpisodes: async () => [{id:"part",title:"未命名剧本",originalText:"沈知晚：请进。\n顾清棠：钥匙呢？",characters:[{name:"沈知晚"}]}],
    getProjects: async () => [{id:"fog",title:"雾港夜航"},{id:"part",title:"已有分集",series_id:"series"}],
    getProject: async () => ({id:"fog",title:"雾港夜航",scenes:[{id:"pier",name:"码头",description:"分镜描述：大雾。\n沈知晚：你好。"}],originalText:"沈知晚：请进。",characters:[{name:"沈知晚"}]}),
    getAssetReferenceIndex: async (project:string) => ({assets:project === 'fog' ? ['a','b'].map(id => ({
        asset_id:id, asset_type:'character', name:'沈知晚', source_scope:'episode', source_container_id:project,
        description:`性格：${id}`,
    })) : []}),
}}));

it("generates and saves a multi-speaker episode without randomUUID", async () => {
    history.replaceState(null,"","/tavern?storySeries=series&storyEpisode=part");
    const save = vi.fn();
    vi.stubGlobal("crypto", {getRandomValues: crypto.getRandomValues.bind(crypto)});
    try {
        render(<AuthorOpening openings={[]} onSave={save}/>);
        await screen.findByDisplayValue(/钥匙呢/);
        fireEvent.click(screen.getByText("仅提取原文"));
        expect(screen.getByLabelText("开场对白")).toHaveValue("请进。");
        expect(screen.getByDisplayValue("顾清棠")).toBeVisible();
        fireEvent.click(screen.getByText("保存并试玩"));
        expect(save).toHaveBeenCalledWith(expect.objectContaining({episodeId:"part",cast:"沈知晚、顾清棠"}));
    } finally {
        vi.unstubAllGlobals();
    }
});

it("lists a standalone project without duplicating a series episode",async()=>{
    history.replaceState(null,"","/worldbook-design");
    render(<InteractiveStory/>);
    expect((await screen.findAllByText("雾港夜航"))[0].closest("a")?.getAttribute("href")).toContain("project%3Afog");
    expect(screen.queryByText("已有分集")).toBeNull();
    expect(screen.queryByText("武林传")).toBeNull();
});

it('binds only the selected namesake and clears the binding for script text', async()=>{
    history.replaceState(null,'','/tavern?storySeries=project%3Afog&storyEpisode=fog');
    const save = vi.fn();
    render(<AuthorOpening openings={[]} onSave={save}/>);
    await screen.findByRole('option',{name:'沈知晚 · 角色 2'});
    const select = screen.getByLabelText('主要对话对象');
    expect(select).toHaveValue('沈知晚');
    const binding = JSON.stringify(['fog','episode','b','fog']);
    fireEvent.change(select,{target:{value:binding}});
    fireEvent.click(screen.getByText('仅提取原文'));
    fireEvent.click(screen.getByText('保存并试玩'));
    expect(save.mock.calls[0][0]).toMatchObject({leadAsset:binding,confirmedLeadAsset:binding,leadPersona:'性格：b'});
    fireEvent.change(select,{target:{value:'沈知晚'}});
    fireEvent.click(screen.getByText('仅提取原文'));
    fireEvent.click(screen.getByText('保存并试玩'));
    expect(save.mock.calls[1][0].confirmedLeadAsset).toBeUndefined();
    expect(save.mock.calls[1][0].leadAsset).toBeUndefined();
    expect(save.mock.calls[1][0].leadPersona).toBeUndefined();
});

it("imports the standalone text and produces an editable greeting without sample dialogue",async()=>{
    history.replaceState(null,"","/tavern?storySeries=project%3Afog&storyEpisode=fog");
    render(<AuthorOpening openings={[]} onSave={vi.fn()}/>);
    await screen.findByDisplayValue("沈知晚：请进。");
    fireEvent.click(screen.getByText("仅提取原文"));
    expect(screen.getByText(/已根据原文生成草稿/)).toBeVisible();
    expect(screen.queryByText(/江灼/)).toBeNull();
});

it("uses the chosen storyboard model and excludes shot labels from scene cast",async()=>{
    history.replaceState(null,"","/tavern?storySeries=project%3Afog&storyEpisode=fog&storyScene=pier");
    render(<AuthorOpening openings={[]} onSave={vi.fn()}/>);
    await screen.findByDisplayValue(/分镜描述/);
    expect(screen.queryByRole("option",{name:/分镜描述/})).toBeNull();
    fireEvent.change(screen.getByLabelText("分镜文字模型"),{target:{value:"deepseek"}});
    fireEvent.click(screen.getByText("生成草稿"));
    expect(await screen.findByDisplayValue("雾散了吗？")).toBeVisible();
});
