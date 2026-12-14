import { useEffect, useRef, useState } from 'react';
import { getApiKeyIdentity, playgroundApi } from '@/lib/api';
import { referenceKey, referenceName } from './referenceMedia';
import { usePlaygroundStore, type PlaygroundDraft } from './usePlaygroundStore';

type Entry = { draft: PlaygroundDraft; saving: boolean; failed: boolean; timer?: ReturnType<typeof setTimeout>; backup?: string };

const draftKey = (owner: string, id: string) => JSON.stringify(['playground.unsaved.v1', owner, id]);

export function useSessionDrafts(ready: boolean) {
  const pending = useRef(new Map<string, Entry>()).current;
  const owner = useRef(getApiKeyIdentity());
  const [, refresh] = useState(0);
  const redraw = () => refresh(value => value + 1);

  async function save(id: string, entry: Entry) {
    clearTimeout(entry.timer);
    if (entry.saving || pending.get(id) !== entry || owner.current !== getApiKeyIdentity()) return;
    entry.saving = true;
    entry.failed = false;
    redraw();
    const draft = entry.draft;
    try {
      await playgroundApi.updateSession(id, { draft });
      if (entry.draft === draft) {
        pending.delete(id);
        if (owner.current && entry.backup) {
          const key = draftKey(owner.current, id);
          try {
            if (sessionStorage.getItem(key) === entry.backup) sessionStorage.removeItem(key);
          } catch {}
        }
      }
    } catch {
      entry.failed = entry.draft === draft;
    } finally {
      entry.saving = false;
      if (entry.draft !== draft) void save(id, entry);
      redraw();
    }
  }

  useEffect(() => {
    if (!ready) return;
    owner.current = getApiKeyIdentity();
    const store = usePlaygroundStore.getState();
    if (owner.current) {
      for (const session of store.sessions) {
        if (pending.has(session.id)) continue;
        try {
          const backup = sessionStorage.getItem(draftKey(owner.current, session.id));
          if (!backup) continue;
          const { draft } = JSON.parse(backup);
          if (typeof draft?.prompt !== 'string' || !Array.isArray(draft.input_media)
            || typeof draft.model_id !== 'string' || typeof draft.mode !== 'string') continue;
          pending.set(session.id, { draft, backup, saving: false, failed: true });
          store.updateSession({ ...session, draft });
          if (session.id === store.activeSessionId) store.applySessionDraft(draft);
        } catch {}
      }
      if (pending.size) redraw();
    }
    const unsubscribe = usePlaygroundStore.subscribe((state, previous) => {
      const id = state.activeSessionId;
      if (previous.activeSessionId !== id) {
        const prior = previous.activeSessionId;
        const entry = prior && pending.get(prior);
        if (prior && entry && !entry.failed) void save(prior, entry);
        return;
      }
      if (!id || state.sessions !== previous.sessions || state.history !== previous.history) return;
      const session = state.sessions.find(item => item.id === id);
      if (!session) return;
      const { mode, modelId, prompt, negativePrompt, inputMedia, mediaNames, history, parameters, batchSize, parentGenerationId } = state;
      const keys = ['mode', 'modelId', 'prompt', 'negativePrompt', 'inputMedia', 'mediaNames', 'parameters', 'batchSize', 'parentGenerationId'] as const;
      if (keys.every(key => state[key] === previous[key])) return;
      const draft: PlaygroundDraft = {
        mode, model_id: modelId, prompt, negative_prompt: negativePrompt || undefined,
        input_media: inputMedia, media_names: Object.fromEntries(inputMedia.map(path => [referenceKey(path), referenceName(path, mediaNames, history)])),
        parameters, batch_size: batchSize, parent_generation_id: parentGenerationId || undefined,
      };
      const entry: Entry = pending.get(id) ?? { draft, saving: false, failed: false };
      if (owner.current && owner.current === getApiKeyIdentity()) {
        try {
          entry.backup = JSON.stringify({ draft, revision: crypto.randomUUID() });
          sessionStorage.setItem(draftKey(owner.current, id), entry.backup);
        } catch {}
      }
      clearTimeout(entry.timer);
      entry.draft = draft;
      entry.failed = false;
      pending.set(id, entry);
      state.updateSession({ ...session, draft });
      entry.timer = setTimeout(() => void save(id, entry), 700);
      redraw();
    });
    const flush = () => {
      pending.forEach((entry, id) => { if (!entry.failed) void save(id, entry); });
    };
    const onVisibilityChange = () => { if (document.hidden) flush(); };
    document.addEventListener('visibilitychange', onVisibilityChange);
    window.addEventListener('pagehide', flush);
    return () => {
      unsubscribe();
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.removeEventListener('pagehide', flush);
      flush();
    };
  }, [ready, pending]);

  const active = usePlaygroundStore(state => state.activeSessionId);
  const entry = active ? pending.get(active) : undefined;
  return { savingDraft: !!entry && !entry.failed, draftFailed: entry?.failed,
    retryDraft: () => { if (active && entry) void save(active, entry); }, pending };
}
