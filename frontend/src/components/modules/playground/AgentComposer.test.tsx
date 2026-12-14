import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { beforeEach, expect, it, vi } from 'vitest';
import AgentComposer from './AgentComposer';
import { usePlaygroundStore } from './usePlaygroundStore';
import { installUniArtCatalog } from './playgroundModels';
import { normalizePlaygroundSubmission } from './playgroundSubmission';
import { referenceKey, referenceName } from './referenceMedia';

vi.mock('next-intl', () => ({ useTranslations: () => (key: string) => key }));
vi.mock('@/lib/api', () => ({ API_URL: 'https://garage.uniart.fun' }));
vi.mock('./ModelSelector', () => ({ default: () => null }));
vi.mock('./MediaInput', () => ({ default: () => <div>Media selection panel</div> }));
vi.mock('./PromptTemplateModal', () => ({ default: () => null }));
vi.mock('./PromptHistoryDrawer', () => ({ default: () => null }));
vi.mock('./VoiceTranscriptionButton', () => ({ default: () => <button type="button" aria-label="开始语音输入">录音</button> }));

beforeEach(() => {
    installUniArtCatalog([{ id: 'uniart/gpt-image-2', api_model_id: 'gpt-image-2', display_name: 'GPT Image', description: '', family: 'gpt-image', provider: 'uniart', capabilities: ['t2i', 'i2i'], duration: null, params: { size: { options: ['1k', '2k', '4k'], default: '1k' } }, inputs: {} }]);
    usePlaygroundStore.setState({ mode: 'i2i', modelId: 'uniart/gpt-image-2', parameters: {}, inputMedia: ['picture.png'], history: [], mediaNames: {}, prompt: 'hello', negativePrompt: '' });
});

it.each([
    ['Image', 'i2i'],
    ['Video', 'i2v'],
] as const)('keeps Agent references and mentions when switching to %s', (output, expectedMode) => {
    const inputMedia = ['/playground/input-media/portrait.png'];
    const mediaNames = { [inputMedia[0]]: 'Portrait' };
    const prompt = '@Portrait 换一个背景';
    usePlaygroundStore.setState({ mode: 't2i', inputMedia, mediaNames, prompt, modelPreferences: {} });
    function Composer() {
        const [active, setActive] = useState(true);
        return <AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} onAgentChange={setActive} agent={{
            active, model: 'chat', models: [], setModel: vi.fn(),
            knowledgeSearch: false, setKnowledgeSearch: vi.fn(), knowledgeQuery: '', setKnowledgeQuery: vi.fn(),
        }} />;
    }
    render(<Composer />);
    fireEvent.click(screen.getByRole('button', { name: 'Agent' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: `mode.output${output}` }));
    const state = usePlaygroundStore.getState();
    expect(state.mode).toBe(expectedMode);
    expect(state.inputMedia).toEqual(inputMedia);
    expect(state.mediaNames).toEqual(mediaNames);
    expect(state.prompt).toBe(prompt);
    expect(screen.getByRole('button', { name: '移除 Portrait' })).toBeInTheDocument();
    const referenceNames = Object.fromEntries(state.inputMedia.map(path => [
        referenceKey(path), referenceName(path, state.mediaNames, state.history),
    ]));
    expect(normalizePlaygroundSubmission(state.mode, state.inputMedia, state.prompt, referenceNames))
        .toEqual({ mode: expectedMode, inputMedia, prompt });
});

it('keeps one add button and separates creation methods from media selection', () => {
    render(<AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} />);
    expect(screen.getAllByRole('button', { name: '添加参考素材' })).toHaveLength(1);
    expect(within(screen.getByLabelText('参考素材列表')).getByRole('button', { name: '添加参考素材' })).toBeInTheDocument();
    expect(within(screen.getByLabelText('参考素材列表')).getByRole('img')).toBeInTheDocument();
    expect(screen.getByLabelText('字数统计')).toHaveTextContent('5 字');
    fireEvent.click(screen.getByRole('button', { name: 'mode.i2i' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByRole('button', { name: 'mode.t2i' })).toBeInTheDocument();
    expect(screen.queryByText('Media selection panel')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '添加参考素材' }));
    expect(screen.getByText('Media selection panel')).toBeInTheDocument();
});

it('persists image ratio and quality selection in submission parameters', () => {
    render(<AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '1:1' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '16:9' }));
    expect(usePlaygroundStore.getState().parameters.aspect_ratio).toBe('16:9');
    fireEvent.click(screen.getByRole('button', { name: 'high' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'medium' }));
    expect(usePlaygroundStore.getState().parameters).toEqual({ aspect_ratio: '16:9', quality: 'medium' });
});

it('uses the existing type popup and composer for Agent while keeping shared actions', () => {
    const change = vi.fn();
    const send = vi.fn();
    render(<AgentComposer canGenerate batchSize={4} onGenerate={send} onAgentChange={change}
        agent={{ active: true, model: 'chat-real', models: [{ api_model_id: 'chat-real', display_name: 'GPT 6' }], setModel: vi.fn(), knowledgeSearch: false, setKnowledgeSearch: vi.fn(), knowledgeQuery: '', setKnowledgeQuery: vi.fn() }} />);
    expect(screen.getByRole('button', { name: '开始语音输入' }).parentElement).toHaveClass('border-t');
    fireEvent.click(screen.getByRole('button', { name: 'Agent' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByRole('button', { name: 'Agent' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(within(dialog).getByRole('button', { name: 'mode.outputImage' }));
    expect(change).toHaveBeenCalledWith(false);
    expect(screen.queryByRole('button', { name: '×4' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'mode.i2i' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'sessions.templates' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'sessions.allHistory' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    expect(send).toHaveBeenCalledOnce();
});

it('shows three independently configurable companion skills only in Agent mode', () => {
    const toggle = vi.fn();
    render(<AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()}
        agent={{ active: true, model: 'chat', models: [], setModel: vi.fn(), companionSkills: ['listening'], toggleCompanionSkill: toggle, knowledgeSearch: false, setKnowledgeSearch: vi.fn(), knowledgeQuery: '', setKnowledgeQuery: vi.fn() }} />);
    fireEvent.click(screen.getByRole('button', { name: '陪护技能 1' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getAllByRole('checkbox')).toHaveLength(3);
    expect(within(dialog).getByLabelText('倾听与话题引导')).toBeChecked();
    fireEvent.click(within(dialog).getByLabelText('日程与备忘'));
    expect(toggle).toHaveBeenCalledWith('schedule');
});

it('switches video resolution to image tiers without submitting stale video parameters', () => {
    usePlaygroundStore.setState({ mode: 't2v', modelId: 'video-model', modelPreferences: {}, parameters: { resolution: '720p', duration: 5, audio: true }, prompt: 'keep me' });
    render(<AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'mode.outputVideo' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'mode.outputImage' }));
    expect(usePlaygroundStore.getState().parameters).toEqual({});
    expect(usePlaygroundStore.getState().prompt).toBe('keep me');
    fireEvent.click(screen.getByRole('button', { name: '1k' }));
    expect(within(screen.getByRole('dialog')).getByRole('button', { name: '2k' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '720p' })).not.toBeInTheDocument();
});

it('opens the knowledge panel and changes the search setting', () => {
    function KnowledgeComposer() {
        const [knowledgeSearch, setKnowledgeSearch] = useState(false);
        const [knowledgeQuery, setKnowledgeQuery] = useState('');
        return <AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} agent={{
            active: true, model: 'chat', models: [], setModel: vi.fn(),
            knowledgeSearch, setKnowledgeSearch, knowledgeQuery, setKnowledgeQuery,
        }} />;
    }
    render(<KnowledgeComposer />);
    const tools = screen.getByRole('button', { name: 'Agent' }).parentElement;
    expect(tools?.children[1]).toHaveTextContent('知识库');
    fireEvent.click(screen.getByRole('button', { name: '知识库' }));
    const dialog = screen.getByRole('dialog');
    const checkbox = within(dialog).getByRole('checkbox', { name: '检索公共库和个人库' });
    expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox);
    expect(checkbox).toBeChecked();
    expect(screen.getByRole('button', { name: '知识库已开启' })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByPlaceholderText('留空则使用当前提问'), { target: { value: '印刷政策' } });
    expect(within(dialog).getByDisplayValue('印刷政策')).toBeInTheDocument();
});

it('only enables live research when a provider is configured', () => {
    function ResearchComposer() {
        const [liveResearch, setLiveResearch] = useState(false);
        return <AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} agent={{
            active: true, model: 'chat', models: [], setModel: vi.fn(),
            knowledgeSearch: true, setKnowledgeSearch: vi.fn(), knowledgeQuery: '', setKnowledgeQuery: vi.fn(),
            liveResearch, setLiveResearch, liveResearchAvailable: true,
        }} />;
    }
    render(<ResearchComposer />);
    fireEvent.click(screen.getByRole('button', { name: '知识库已开启' }));
    const checkbox = within(screen.getByRole('dialog')).getByRole('checkbox', { name: '联网研究' });
    fireEvent.click(checkbox);
    expect(checkbox).toBeChecked();
});

it('explains that H3 prompt optimization cannot search the knowledge base', () => {
    render(<AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} agent={{
        active: true, model: 'minimax-h3-ir', models: [], setModel: vi.fn(),
        knowledgeSearch: false, setKnowledgeSearch: vi.fn(), knowledgeQuery: '', setKnowledgeQuery: vi.fn(),
    }} />);
    fireEvent.click(screen.getByRole('button', { name: '知识库' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByRole('checkbox', { name: '检索公共库和个人库' })).toBeDisabled();
    expect(within(dialog).getByText(/H3 提示词优化模型不支持知识库检索/)).toBeInTheDocument();
});

it('preserves long drafts across modes and submits Chat beyond sixteen thousand characters', () => {
    const send = vi.fn();
    const agent = { active: true, model: 'chat', models: [], setModel: vi.fn(), knowledgeSearch: false, setKnowledgeSearch: vi.fn(), knowledgeQuery: '', setKnowledgeQuery: vi.fn() };
    const text = '长提示词'.repeat(700);
    usePlaygroundStore.setState({ prompt: text });
    const view = render(<AgentComposer canGenerate batchSize={1} onGenerate={send} agent={agent} />);
    expect(screen.getByLabelText('字数统计')).toHaveTextContent('2800 字');
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    view.rerender(<AgentComposer canGenerate batchSize={1} onGenerate={send} agent={{ ...agent, active: false }} />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'compose.generate' })).toBeEnabled();
    expect(screen.getByLabelText('字数统计')).toHaveTextContent('2800 字');
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter', ctrlKey: true });
    expect(send).toHaveBeenCalledOnce();
    expect(usePlaygroundStore.getState().prompt).toBe(text);
    view.rerender(<AgentComposer canGenerate batchSize={1} onGenerate={send} agent={agent} />);
    act(() => usePlaygroundStore.getState().setPrompt('字'.repeat(16001)));
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByLabelText('字数统计')).toHaveTextContent('16001 字');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter', ctrlKey: true });
    expect(send).toHaveBeenCalledTimes(3);
    expect(usePlaygroundStore.getState().prompt).toBe('字'.repeat(16001));
});

it('shows automatic frame ratio for H3 V2 image and first-last-frame modes', () => {
    installUniArtCatalog([{ id: 'uniart/minimax-h3-discount', api_model_id: 'minimax-h3-discount', display_name: 'H3', description: '', family: 'minimax', provider: 'uniart', capabilities: ['t2v', 'i2v', 'r2v', 'f2v'], duration: null, params: { ratio: { options: ['16:9', '9:16'], default: '16:9' } }, inputs: {} }]);
    usePlaygroundStore.setState({ mode: 'i2v', modelId: 'uniart/minimax-h3-discount', parameters: { aspect_ratio: '16:9' } });
    render(<AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} />);
    expect(screen.getByText('比例跟随首帧')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '16:9' })).not.toBeInTheDocument();
    act(() => usePlaygroundStore.setState({ mode: 'f2v' }));
    expect(screen.getByText('比例跟随首帧')).toBeInTheDocument();
    act(() => usePlaygroundStore.setState({ mode: 't2v' }));
    expect(screen.queryByText('比例跟随首帧')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '16:9' })).toBeInTheDocument();
});


it('exposes and selects first-last-frame mode for an older three-mode H3 catalog', () => {
    installUniArtCatalog([{ id: 'uniart/minimax-h3-discount', api_model_id: 'minimax-h3-discount', display_name: 'H3', description: '', family: 'minimax', provider: 'uniart', capabilities: ['t2v', 'i2v', 'r2v'], duration: null, params: {}, inputs: {} }]);
    usePlaygroundStore.setState({ mode: 'i2v', modelId: 'uniart/minimax-h3-discount', inputMedia: ['first.webp'], parameters: {} });
    render(<AgentComposer canGenerate batchSize={1} onGenerate={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'mode.i2v' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'mode.f2v' }));
    expect(usePlaygroundStore.getState().mode).toBe('f2v');
    expect(usePlaygroundStore.getState().inputMedia).toEqual(['first.webp']);
});
