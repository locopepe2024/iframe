import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useAgentConversation } from './useAgentConversation';
import { agentRequest, knowledgeRequest } from '@/lib/api';
import { usePlaygroundStore } from './usePlaygroundStore';
import { COMPANION_SKILLS_STORAGE_KEY } from './companionSkills';

vi.mock('@/lib/api', () => ({ agentRequest: vi.fn(), knowledgeRequest: vi.fn().mockResolvedValue({ enabled: false }) }));
beforeEach(() => { vi.mocked(knowledgeRequest).mockResolvedValue({ enabled: false }); });
afterEach(() => {
    vi.resetAllMocks();
    window.localStorage.clear();
    usePlaygroundStore.setState({ prompt: '', inputMedia: [] });
});

it('clears the previous knowledge query when changing conversations', async () => {
    mockConversation(Promise.resolve({}));
    const hook = renderHook(({ id }) => useAgentConversation(true, id), { initialProps: { id: 'session' } });
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    act(() => hook.result.current.setKnowledgeQuery('项目 A 的角色设定'));
    expect(hook.result.current.knowledgeQuery).toBe('项目 A 的角色设定');
    hook.rerender({ id: 'other' });
    expect(hook.result.current.knowledgeQuery).toBe('');
    hook.unmount();
});

it('keeps both turns when an old poll lands after the second reply within one clock tick', async () => {
    vi.useFakeTimers();
    const stale = deferred<unknown>();
    let reads = 0;
    let writes = 0;
    vi.mocked(agentRequest).mockImplementation(async path => {
        if (path === '/models') return { models: [{ api_model_id: 'chat' }] };
        if (path === '/playground/session') return ++reads === 1 ? { messages: [], busy_until: 0 } : stale.promise;
        if (path === '/sessions') return { session: { id: 'chat-session' } };
        if (path !== '/sessions/chat-session/messages') throw new Error(String(path));
        writes++;
        return { user_message: { id: 'user' + writes }, assistant_message: { id: 'reply' + writes } };
    });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    try {
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        usePlaygroundStore.setState({ prompt: '第一轮' });
        await act(async () => { await hook.result.current.send(); });
        await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
        expect(reads).toBe(2);
        usePlaygroundStore.setState({ prompt: '接着上一轮' });
        await act(async () => { await Promise.all([hook.result.current.send(), hook.result.current.send()]); });
        await act(async () => { stale.resolve({ messages: [], busy_until: 0 }); });
        expect(writes).toBe(2);
        expect(hook.result.current.messages.map(item => item.id)).toEqual(['user1', 'reply1', 'user2', 'reply2']);
    } finally {
        hook.unmount();
        vi.useRealTimers();
    }
});

it('sends only enabled companion skill IDs with a chat request', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '今天心情不好' });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    act(() => hook.result.current.toggleCompanionSkill('listening'));
    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    await waitFor(() => expect(vi.mocked(agentRequest)).toHaveBeenCalledWith('/sessions/chat-session/messages', 'POST', expect.objectContaining({
        companion_skills: ['listening'],
    })));
    await act(async () => { response.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }); await sending; });
    hook.unmount();
});

it('drops the legacy memory skill from saved companion preferences', async () => {
    window.localStorage.setItem(COMPANION_SKILLS_STORAGE_KEY, JSON.stringify(['memory', 'listening']));
    mockConversation(Promise.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }));
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.companionSkills).toEqual(['listening']));
    hook.unmount();
});

it('sends an explicit owner-scoped knowledge search request', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '分析印刷行业' });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    act(() => { hook.result.current.setKnowledgeSearch(true); hook.result.current.setKnowledgeQuery('印刷政策'); });
    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    await waitFor(() => expect(vi.mocked(agentRequest)).toHaveBeenCalledWith('/sessions/chat-session/messages', 'POST', expect.objectContaining({
        knowledge_search: true,
        knowledge_query: '印刷政策',
    })));
    await act(async () => { response.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }); await sending; });
    hook.unmount();
});

it('sends live research only after capability is available and selected', async () => {
    vi.mocked(knowledgeRequest).mockResolvedValue({ enabled: true });
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '英伟达 2026 年 3 月近况' });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.liveResearchAvailable).toBe(true));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    act(() => { hook.result.current.setKnowledgeSearch(true); hook.result.current.setLiveResearch(true); });
    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    await waitFor(() => expect(vi.mocked(agentRequest)).toHaveBeenCalledWith('/sessions/chat-session/messages', 'POST', expect.objectContaining({
        knowledge_search: true, live_research: true,
    })));
    await act(async () => { response.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }); await sending; });
    hook.unmount();
});

it('routes an explicit current news request to live research when available', async () => {
    vi.mocked(knowledgeRequest).mockResolvedValue({ enabled: true });
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '查询美盈森截至目前的公告资讯并分析' });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.liveResearchAvailable).toBe(true));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    await waitFor(() => expect(vi.mocked(agentRequest)).toHaveBeenCalledWith('/sessions/chat-session/messages', 'POST', expect.objectContaining({
        knowledge_search: true, live_research: true,
    })));
    await act(async () => { response.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }); await sending; });
    hook.unmount();
});

it('routes year-to-date company operations to live research when available', async () => {
    vi.mocked(knowledgeRequest).mockResolvedValue({ enabled: true });
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '分析深圳市怡亚通供应链股份有限公司 002183 今年的运营' });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.liveResearchAvailable).toBe(true));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    await waitFor(() => expect(vi.mocked(agentRequest)).toHaveBeenCalledWith('/sessions/chat-session/messages', 'POST', expect.objectContaining({
        knowledge_search: true, live_research: true,
    })));
    await act(async () => { response.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }); await sending; });
    hook.unmount();
});

it('clears knowledge search when switching to H3 prompt optimization', async () => {
    mockConversation(Promise.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }), [
        ...models, { id: 'h3', api_model_id: 'minimax-h3-ir', display_name: 'MiniMax H3 IR' },
    ]);
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    act(() => hook.result.current.setKnowledgeSearch(true));
    expect(hook.result.current.knowledgeSearch).toBe(true);
    act(() => hook.result.current.setModel('minimax-h3-ir'));
    await waitFor(() => expect(hook.result.current.knowledgeSearch).toBe(false));
    hook.unmount();
});

const models = [{ id: 'sol', api_model_id: 'gpt-5.6-sol', display_name: 'GPT 5.6 Sol' }];

function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
    return { promise, resolve, reject };
}

it.each([30, 60])('isolates sessions during a %is reply and restores pending messages', async seconds => {
    let finish!: (result: unknown) => void;
    const reply = new Promise(resolve => { finish = resolve; });
    const history = { id: 'history', role: 'assistant', content: 'B history' };
    vi.mocked(agentRequest).mockImplementation(async (path, method) => {
        if (path === '/models') return { models };
        if (path.startsWith('/playground/')) return { session: { model: 'gpt-5.6-sol' }, messages: path.endsWith('/B') ? [history] : [], busy_until: 0 };
        if (path === '/sessions') return { session: { id: 'chat-A' } };
        if (method === 'POST' && path === '/sessions/chat-A/messages') return reply;
        throw new Error(path);
    });
    const hook = renderHook((id: string) => useAgentConversation(true, id), { initialProps: 'A' });
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    vi.useFakeTimers();
    try {
        usePlaygroundStore.setState({ prompt: 'question A' });
        let sending!: Promise<void>;
        await act(async () => { sending = hook.result.current.send(); });
        expect(hook.result.current.busy).toBe(true);
        hook.rerender('B');
        await act(async () => { await vi.advanceTimersByTimeAsync(seconds * 1000); });
        expect(hook.result.current.busy).toBe(false);
        expect(hook.result.current.messages).toEqual([history]);
        hook.rerender('A');
        await act(async () => { await vi.advanceTimersByTimeAsync(1); });
        expect(hook.result.current.messages.some(message => message.pending && message.content === 'question A')).toBe(true);
        hook.rerender('B');
        usePlaygroundStore.setState({ prompt: 'B draft' });
        await act(async () => {
            finish({ user_message: { id: 'user-A' }, assistant_message: { id: 'reply-A' } });
            await sending;
        });
        expect(hook.result.current.messages).toEqual([history]);
        expect(usePlaygroundStore.getState().prompt).toBe('B draft');
    } finally {
        hook.unmount();
        vi.useRealTimers();
    }
});

function mockConversation(messageRequest: Promise<unknown>, availableModels = models) {
    vi.mocked(agentRequest).mockImplementation((path, method) => {
        if (path === '/models') return Promise.resolve({ models: availableModels });
        if (path.startsWith('/playground/')) return Promise.resolve({ session: { model: 'gpt-5.6-sol' }, messages: [], busy_until: 0 });
        if (path === '/sessions' && method === 'POST') return Promise.resolve({ session: { id: 'chat-session' } });
        if (path === '/sessions/chat-session/messages' && method === 'POST') return messageRequest as Promise<never>;
        throw new Error(`Unexpected request: ${method || 'GET'} ${path}`);
    });
}

it('preloads Chat SKUs in video mode and shows the saved model on first Agent switch', async () => {
    vi.mocked(agentRequest).mockImplementation(async path => path === '/models'
        ? { models } : { session: { model: 'gpt-5.6-sol' }, messages: [], busy_until: 0 });
    const hook = renderHook(({ enabled }) => useAgentConversation(enabled, 'session'), { initialProps: { enabled: false } });
    await waitFor(() => expect(hook.result.current.models).toEqual(models));
    hook.rerender({ enabled: true });
    expect(hook.result.current.model).toBe('gpt-5.6-sol');
    expect(hook.result.current.models).toEqual(models);
    expect(vi.mocked(agentRequest).mock.calls.filter(([path]) => path === '/models')).toHaveLength(1);
    hook.unmount();
});

it('clears the submitted prompt immediately and keeps it clear after success', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '分析这个镜头', inputMedia: ['/reference.png'] });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));

    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    expect(usePlaygroundStore.getState().prompt).toBe('');
    expect(usePlaygroundStore.getState().inputMedia).toEqual(['/reference.png']);

    await act(async () => {
        response.resolve({
            user_message: { id: 'user-message', role: 'user', content: '分析这个镜头' },
            assistant_message: { id: 'assistant-message', role: 'assistant', content: '完成' },
        });
        await sending;
    });
    expect(usePlaygroundStore.getState().prompt).toBe('');
    expect(hook.result.current.messages).toHaveLength(2);
    hook.unmount();
});

it('shows an Agent submission and its referenced media before the reply arrives', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '分析 @reference.png 的镜头', inputMedia: ['/reference.png'], mediaNames: { '/reference.png': 'reference.png' } });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));

    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    expect(hook.result.current.messages).toEqual([expect.objectContaining({
        role: 'user', content: '分析 @reference.png 的镜头',
        input_media: ['/reference.png'], asset_names: ['reference.png'], pending: true,
    })]);

    await act(async () => {
        response.resolve({
            user_message: { id: 'user-message', role: 'user', content: '分析 @reference.png 的镜头', input_media: ['/reference.png'], asset_names: ['reference.png'] },
            assistant_message: { id: 'assistant-message', role: 'assistant', content: '完成' },
        });
        await sending;
    });
    expect(hook.result.current.messages.map(message => message.id)).toEqual(['user-message', 'assistant-message']);
    hook.unmount();
});

it('sends only the reference named in the Agent prompt', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({
        prompt: '解读下 @素材-e0a1-first 的服装，配饰提示词',
        inputMedia: ['/first.png', '/second.png'],
        mediaNames: { '/first.png': '素材-e0a1-first', '/second.png': '素材-e0a1-second' },
    });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    expect(hook.result.current.messages[0]).toMatchObject({
        input_media: ['/first.png'], asset_names: ['素材-e0a1-first'],
    });
    await waitFor(() => expect(agentRequest).toHaveBeenCalledWith('/sessions/chat-session/messages', 'POST', expect.objectContaining({
        input_media: ['/first.png'], asset_names: ['素材-e0a1-first'],
    })));
    await act(async () => { response.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }); await sending; });
    hook.unmount();
});

it('keeps the composer empty when sending fails after submission', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '需要重试的内容' });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));

    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    expect(usePlaygroundStore.getState().prompt).toBe('');
    await act(async () => { response.reject(new Error('上游失败')); await sending; });

    expect(usePlaygroundStore.getState().prompt).toBe('');
    expect(hook.result.current.error).toBe('上游失败');
    expect(hook.result.current.messages).toEqual([expect.objectContaining({ content: '需要重试的内容', delivery_error: '上游失败', pending: false })]);
    hook.unmount();
});

it('keeps two referenced images and the prompt in the local timeline after a failed Chat request', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({
        prompt: '用 @face.png 和 @scene.png 设计镜头',
        inputMedia: ['/face.png', '/scene.png'],
        mediaNames: { '/face.png': 'face.png', '/scene.png': 'scene.png' },
    });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    await act(async () => { response.reject(new Error('Chat 请求失败')); await sending; });
    expect(hook.result.current.messages).toEqual([expect.objectContaining({
        content: '用 @face.png 和 @scene.png 设计镜头',
        input_media: ['/face.png', '/scene.png'], asset_names: ['face.png', 'scene.png'],
        delivery_error: 'Chat 请求失败',
    })]);
    hook.unmount();
});

it('does not send video generation parameters to an ordinary Chat model', async () => {
    mockConversation(Promise.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }));
    usePlaygroundStore.setState({ prompt: '参考 @face.png 和 @scene.png', inputMedia: ['/face.png', '/scene.png'],
        mediaNames: { '/face.png': 'face.png', '/scene.png': 'scene.png' }, parameters: { duration: 30, ratio: '9:16' } });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    await act(async () => { await hook.result.current.send(); });
    const request = vi.mocked(agentRequest).mock.calls.find(([path, method]) => path === '/sessions/chat-session/messages' && method === 'POST')?.[2] as Record<string, unknown>;
    expect(request).toMatchObject({ input_media: ['/face.png', '/scene.png'] });
    expect(request).not.toHaveProperty('duration');
    expect(request).not.toHaveProperty('ratio');
    hook.unmount();
});

it('does not overwrite a new prompt typed while a failed request is pending', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '第一次输入' });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));

    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    act(() => usePlaygroundStore.getState().setPrompt('等待时的新输入'));
    await act(async () => { response.reject(new Error('上游失败')); await sending; });

    expect(usePlaygroundStore.getState().prompt).toBe('等待时的新输入');
    hook.unmount();
});

it('does not restore a failed prompt after the user switches sessions', async () => {
    const response = deferred<unknown>();
    mockConversation(response.promise);
    usePlaygroundStore.setState({ prompt: '第一个会话的输入' });
    const hook = renderHook(({ sessionId }) => useAgentConversation(true, sessionId), { initialProps: { sessionId: 'session' } });
    await waitFor(() => expect(hook.result.current.loading).toBe(false));

    let sending!: Promise<void>;
    act(() => { sending = hook.result.current.send(); });
    hook.rerender({ sessionId: 'next-session' });
    await act(async () => { response.reject(new Error('上游失败')); await sending; });

    expect(usePlaygroundStore.getState().prompt).toBe('');
    hook.unmount();
});

it('finishes loading automatically after switching to Agent while the catalog is pending', async () => {
    let resolve!: (value: unknown) => void;
    const pending = new Promise(r => { resolve = r; });
    vi.mocked(agentRequest).mockImplementation(path => path === '/models' ? pending as Promise<never>
        : Promise.resolve({ session: { model: 'qwen3.8-flash' }, messages: [], busy_until: 0 }) as Promise<never>);
    const hook = renderHook(({ enabled }) => useAgentConversation(enabled, 'session'), { initialProps: { enabled: false } });
    hook.rerender({ enabled: true });
    expect(hook.result.current.modelsLoading).toBe(true);
    await act(async () => resolve({ models: [{ id: 'qwen', api_model_id: 'qwen3.8-flash', display_name: 'Qwen 3.8 Flash' }] }));
    await waitFor(() => expect(hook.result.current.modelsLoading).toBe(false));
    expect(hook.result.current.model).toBe('qwen3.8-flash');
    expect(hook.result.current.models).toHaveLength(1);
    hook.unmount();
});

it('exposes catalog errors and supports an explicit retry without submitting chat', async () => {
    let fail = true;
    vi.mocked(agentRequest).mockImplementation(async path => {
        if (path === '/models') {
            if (fail) throw new Error('目录连接失败');
            return { models: [{ id: 'sol', api_model_id: 'gpt-5.6-sol', display_name: 'Sol' }] };
        }
        return { session: null, messages: [], busy_until: 0 };
    });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.modelsError).toBe('目录连接失败'));
    expect(hook.result.current.loading).toBe(true);
    fail = false;
    act(() => hook.result.current.reloadModels());
    await waitFor(() => expect(hook.result.current.model).toBe('gpt-5.6-sol'));
    expect(hook.result.current.modelsError).toBe('');
    expect(vi.mocked(agentRequest).mock.calls.every(([, method]) => method !== 'POST')).toBe(true);
    hook.unmount();
});

it.each(['请分析文字', '请分析 @reference.png'])('gates selected media on explicit @ intent: %s', async prompt => {
    mockConversation(Promise.resolve({ user_message: { id: 'u' }, assistant_message: { id: 'a' } }));
    usePlaygroundStore.setState({ prompt, inputMedia: ['/reference.png'], mediaNames: { '/reference.png': 'reference.png' } });
    const hook = renderHook(() => useAgentConversation(true, 'session'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    await act(async () => { await hook.result.current.send(); });
    expect(agentRequest).toHaveBeenCalledWith('/sessions/chat-session/messages', 'POST', expect.objectContaining({
        content: prompt,
        input_media: prompt.includes('@') ? ['/reference.png'] : [],
        asset_names: prompt.includes('@') ? ['reference.png'] : [],
    }));
    expect(usePlaygroundStore.getState().inputMedia).toEqual(['/reference.png']);
    hook.unmount();
});
