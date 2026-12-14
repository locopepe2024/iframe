import { act, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { playgroundApi } from '@/lib/api';
import { usePlaygroundStore, type PlaygroundSession } from './usePlaygroundStore';
import { openPlaygroundSession } from './playgroundSessionController';
import { useSessionDrafts } from './useSessionDrafts';
import { isAgentSession, lastPlaygroundSession, rememberPlaygroundView } from './playgroundView';

const identity = vi.hoisted(() => vi.fn(() => 'owner'));
vi.mock('@/lib/api', () => ({ getApiKeyIdentity: identity, playgroundApi: { getHistory: vi.fn(async () => []), updateSession: vi.fn() } }));

function session(id: string): PlaygroundSession {
  return { id, title: id, created_at: '0', updated_at: '0', draft: {
    mode: 'i2i', prompt: id, model_id: 'test', input_media: [], parameters: {}, batch_size: 1,
  } };
}

const first = session('first');
const second = session('second');
const store = usePlaygroundStore.getState;
const save = vi.mocked(playgroundApi.updateSession);

async function setup() {
  vi.useFakeTimers();
  store().setSessions([first, second]);
  await openPlaygroundSession(first);
  return renderHook(() => useSessionDrafts(true));
}

afterEach(() => {
  sessionStorage.clear();
  identity.mockReturnValue('owner');
  vi.useRealTimers();
  save.mockReset();
});

it.each([100, 800])('preserves the latest draft after switching at %ims without resaving restored text', async delay => {
  const hook = await setup();
  await act(async () => {
    store().setPrompt('updated');
    await vi.advanceTimersByTimeAsync(delay);
    await openPlaygroundSession(second);
    expect(store().prompt).toBe('second');
    await openPlaygroundSession(first);
    await vi.advanceTimersByTimeAsync(1000);
  });
  expect(store().prompt).toBe('updated');
  expect(save).toHaveBeenCalledTimes(1);
  expect(save).toHaveBeenCalledWith('first', { draft: expect.objectContaining({ prompt: 'updated' }) });
  hook.unmount();
});

it('flushes text and attachments once before the debounce when the page is hidden', async () => {
  const hook = await setup();
  await act(async () => {
    store().setPrompt('未发送的下一轮');
    usePlaygroundStore.setState({ inputMedia: ['/a.png', '/b.png'] });
    window.dispatchEvent(new Event('pagehide'));
    window.dispatchEvent(new Event('pagehide'));
    expect(save).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(900);
  });
  expect(save).toHaveBeenCalledTimes(1);
  expect(save).toHaveBeenCalledWith('first', { draft: expect.objectContaining({
    prompt: '未发送的下一轮', input_media: ['/a.png', '/b.png'],
  }) });
  hook.unmount();
});

it('isolates an unsaved draft across reloads and retries only on explicit request', async () => {
  const original = await setup();
  save.mockRejectedValueOnce(new Error('offline'));
  await act(async () => {
    store().setPrompt('未保存的第一轮');
    usePlaygroundStore.setState({ inputMedia: ['/first.png'] });
    await vi.advanceTimersByTimeAsync(710);
  });
  original.unmount();
  identity.mockReturnValue('other');
  const other = await setup();
  expect(store().prompt).toBe('first');
  other.unmount();
  identity.mockReturnValue('owner');
  const restored = await setup();
  expect(store().prompt).toBe('未保存的第一轮');
  expect(store().inputMedia).toEqual(['/first.png']);
  expect(restored.result.current.draftFailed).toBe(true);
  expect(save).toHaveBeenCalledTimes(1);
  await act(async () => { restored.result.current.retryDraft(); });
  expect(save).toHaveBeenCalledTimes(2);
  expect(sessionStorage.length).toBe(0);
  restored.unmount();
});

it('restores the selected conversation and its Agent mode independently of draft saves', () => {
  rememberPlaygroundView('first', false);
  rememberPlaygroundView('second', true);
  expect(lastPlaygroundSession()).toBe('second');
  expect(isAgentSession('second')).toBe(true);
  expect(isAgentSession('first')).toBe(false);
  identity.mockReturnValue('other');
  expect(lastPlaygroundSession()).toBeNull();
  expect(isAgentSession('second')).toBe(false);
  identity.mockReturnValue('owner');
  rememberPlaygroundView('second', false);
  expect(isAgentSession('second')).toBe(false);
});

it.each(['t2i', 't2v'] as const)('restores the %s draft after leaving Agent', async mode => {
  const hook = await setup();
  rememberPlaygroundView('first', true);
  await act(async () => {
    rememberPlaygroundView('first', false);
    usePlaygroundStore.setState({ mode, prompt: 'media draft' });
    await openPlaygroundSession(second);
    await openPlaygroundSession(first);
  });
  expect(isAgentSession('first')).toBe(false);
  expect(store().mode).toBe(mode);
  hook.unmount();
});

it('serializes saves while a previous response is outstanding', async () => {
  const hook = await setup();
  let finish!: () => void;
  save.mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve(first); }));
  await act(async () => {
    store().setPrompt('intermediate');
    await vi.advanceTimersByTimeAsync(800);
    await openPlaygroundSession(second);
    await openPlaygroundSession(first);
    expect(store().prompt).toBe('intermediate');
    store().setPrompt('latest');
    await vi.advanceTimersByTimeAsync(800);
    expect(save).toHaveBeenCalledTimes(1);
    finish();
  });
  expect(save).toHaveBeenCalledTimes(2);
  expect(save).toHaveBeenLastCalledWith('first', { draft: expect.objectContaining({ prompt: 'latest' }) });
  expect(store().sessions[0].draft.prompt).toBe('latest');
  hook.unmount();
});

it('keeps failed edits available for explicit retry after returning', async () => {
  const hook = await setup();
  save.mockRejectedValueOnce(new Error('offline'));
  await act(async () => {
    store().setPrompt('retry me');
    await vi.advanceTimersByTimeAsync(800);
    await openPlaygroundSession(second);
    await openPlaygroundSession(first);
  });
  expect(hook.result.current.draftFailed).toBe(true);
  expect(store().prompt).toBe('retry me');
  await act(async () => { hook.result.current.retryDraft(); });
  expect(save).toHaveBeenCalledTimes(2);
  expect(hook.result.current.draftFailed).toBeFalsy();
  hook.unmount();
});
