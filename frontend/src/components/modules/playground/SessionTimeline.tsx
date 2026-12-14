'use client';

import { ArrowUpLeft, GitBranch, Image as ImageIcon, Sparkles } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useTranslations } from 'next-intl';
import { agentRequest, knowledgeRequest, playgroundApi, type ChatMessage, type ResearchRun } from '@/lib/api';
import ResultCard from './ResultCard';
import OverflowActions from './OverflowActions';
import { usePlaygroundStore, type PlaygroundGeneration } from './usePlaygroundStore';
import { shortReferenceLabel } from './referenceMedia';
import PreviewImage from '@/components/shared/preview/PreviewImage';
import { toast } from '@/store/toastStore';

const MODE_LABELS: Record<string, string> = {
  t2i: 'T2I', i2i: 'I2I', t2v: 'T2V', i2v: 'I2V', r2v: 'R2V', f2v: 'F2V', v2v: 'V2V',
};

function parameterSummary(parameters: Record<string, any>): string {
  return Object.entries(parameters)
    .filter(([, value]) => value !== undefined && value !== null && value !== '')
    .slice(0, 4)
    .map(([key, value]) => `${key}: ${String(value)}`)
    .join(' · ');
}

function PromptWithReferences({ prompt, mediaNames, mediaPaths = [], mediaMap = {} }: { prompt: string; mediaNames: string[]; mediaPaths?: string[]; mediaMap?: Record<string, string> }) {
  const names = mediaNames.filter(Boolean).sort((a, b) => b.length - a.length);
  if (!names.length) return <>{prompt}</>;
  const pattern = new RegExp(`@(${names.map((name) => name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'g');
  const parts: ReactNode[] = [];
  let cursor = 0;
  for (const match of Array.from(prompt.matchAll(pattern))) {
    const index = match.index ?? 0;
    if (index > cursor) parts.push(prompt.slice(cursor, index));
    const fullName = match[1];
    const path = Object.entries(mediaMap).find(([, name]) => name === fullName)?.[0] || mediaPaths[names.indexOf(fullName)] || mediaPaths[0];
    parts.push(<span key={`${index}-${fullName}`} title={fullName} className="mx-0.5 inline-flex max-w-[9rem] items-center gap-1 rounded-md bg-emerald-500/15 px-1 py-0.5 align-baseline text-emerald-300 ring-1 ring-inset ring-emerald-400/20">
      {path && <PreviewImage src={path} alt="" noLightbox className="h-5 w-5 rounded object-cover" />}
      <span className="truncate">@{shortReferenceLabel(fullName)}</span>
    </span>);
    cursor = index + match[0].length;
  }
  if (!parts.length) return <>{prompt}</>;
  if (cursor < prompt.length) parts.push(prompt.slice(cursor));
  return <>{parts}</>;
}

function GenerationTurn({ generation }: { generation: PlaygroundGeneration }) {
  const t = useTranslations('playground.timeline');
  const restoreGeneration = usePlaygroundStore((state) => state.restoreGeneration);
  const useResultAsReference = usePlaygroundStore((state) => state.useResultAsReference);
  const [error, setError] = useState('');
  const retry = () => {
    const state = usePlaygroundStore.getState();
    const sessionId = generation.session_id || state.activeSessionId;
    if (!sessionId) {
      setError('当前会话不可用，请重新打开一个会话后再试。');
      return;
    }
    setError('');
    state.enqueueRequest({
      mode: generation.mode,
      modelId: generation.model_id,
      prompt: generation.prompt,
      negativePrompt: generation.negative_prompt,
      inputMedia: [...generation.input_media],
      mediaNames: { ...generation.media_names },
      parameters: { ...generation.parameters },
      batchSize: generation.batch_size,
      sessionId,
      parentGenerationId: generation.id,
    });
    toast.info('已加入重试队列', { body: '将使用原模型、提示词、参考素材和参数重新提交。' });
  };
  const remove = async () => {
    try {
      await playgroundApi.deleteGeneration(generation.id);
      usePlaygroundStore.getState().removeGeneration(generation.id);
    } catch { setError('删除失败，请重试 / Could not delete'); }
  };
  const summary = parameterSummary(generation.parameters);

  return (
    <article className="relative pl-9">
      <div className="absolute left-[11px] top-0 h-full w-px bg-border-subtle" />
      <div className="absolute left-0 top-1 flex h-6 w-6 items-center justify-center rounded-full border border-glass-border bg-surface text-text-muted">
        <ArrowUpLeft size={12} />
      </div>

      <section className="mb-3 rounded-[18px] border border-glass-border bg-glass px-4 py-3">
        <div className="mb-2 flex flex-wrap items-center gap-2 font-mono text-[0.625rem] uppercase tracking-[0.1em] text-text-muted">
          <span>{MODE_LABELS[generation.mode] || generation.mode}</span>
          <span>·</span>
          <span className="normal-case tracking-normal">{generation.model_id}</span>
          {generation.parent_generation_id && (
            <span className="inline-flex items-center gap-1 rounded bg-surface-inset px-1.5 py-0.5 normal-case tracking-normal">
              <GitBranch size={10} /> {t('continued')}
            </span>
          )}
        </div>
        <p className="whitespace-pre-wrap text-sm leading-6 text-foreground"><PromptWithReferences prompt={generation.prompt} mediaNames={Object.values(generation.media_names || {})} mediaPaths={generation.input_media} mediaMap={generation.media_names || {}} /></p>
        {(generation.input_media.length > 0 || summary) && (
          <div className="mt-3 flex flex-wrap gap-2 text-[0.6875rem] text-text-muted">
            {generation.input_media.length > 0 && (
              <span className="inline-flex items-center gap-1 rounded-lg bg-surface-inset px-2 py-1">
                <ImageIcon size={12} /> {t('references', { count: generation.input_media.length })}
              </span>
            )}
            {summary && <span className="rounded-lg bg-surface-inset px-2 py-1">{summary}</span>}
          </div>
        )}
        <button
          type="button"
          onClick={() => restoreGeneration(generation)}
          className="mt-3 inline-flex min-h-10 items-center gap-2 rounded-xl border border-glass-border px-3 text-xs font-medium text-text-secondary transition hover:border-primary/40 hover:text-primary"
        >
          <ArrowUpLeft size={14} /> {t('editContinue')}
        </button>
      </section>

      <section className="mb-8">
        {error && <p role="alert" className="text-xs text-status-failed-fg">{error}</p>}
        <div className="mb-2 flex items-center gap-2 font-mono text-[0.625rem] uppercase tracking-[0.12em] text-text-muted">
          <Sparkles size={12} className="text-primary" /> {t('result')}
        </div>
        <div className="grid grid-cols-1 gap-3 xl:grid-cols-2 2xl:grid-cols-3">
          {generation.status === 'completed' && generation.outputs.length > 0
            ? generation.outputs.map((output, index) => (
                <ResultCard
                  key={output.id}
                  generation={generation}
                  outputIndex={index}
                  onDelete={() => { void remove(); }}
                  onGenerateVideo={(path) => useResultAsReference(path, 'image', 'i2v')}
                />
              ))
            : <ResultCard generation={generation} onDelete={() => { void remove(); }} onRetry={retry} />}
        </div>
      </section>
    </article>
  );
}

function ResearchTask({ runId, answered }: { runId: string; answered: boolean }) {
  const sessionId = usePlaygroundStore((state) => state.activeSessionId);
  const [run, setRun] = useState<ResearchRun | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState('');
  const answering = useRef(false);
  async function answer() {
    if (!sessionId || answering.current) return;
    answering.current = true;
    setError('');
    try { await agentRequest(`/sessions/playground-${sessionId}/research/${runId}/answer`, 'POST'); }
    catch (cause) { setError(cause instanceof Error ? cause.message : '生成简报失败'); }
  }
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const current = await knowledgeRequest<ResearchRun>(`/research/${runId}`);
        if (cancelled) return;
        setRun(current);
        if ((current.status === 'ready' || current.status === 'partial') && !answered && sessionId && !answering.current) {
          await answer();
        }
      } catch (cause) { if (!cancelled) setError(cause instanceof Error ? cause.message : '读取研究任务失败'); }
      finally { if (!cancelled && !answered) timer = setTimeout(refresh, 2500); }
    }
    void refresh();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [runId, answered, sessionId]);
  async function collect() {
    if (!selected.length) return;
    try {
      const next = await knowledgeRequest<ResearchRun>(`/research/${runId}/sources`, 'POST', { urls: selected });
      setRun(next); setError('');
    } catch (cause) { setError(cause instanceof Error ? cause.message : '提交来源失败'); }
  }
  if (!run) return <p role="status" className="mt-3 text-xs text-text-muted">正在读取研究任务…</p>;
  return <div className="mt-3 border-t border-border-subtle pt-3 text-xs text-text-secondary">
    <div className="font-medium text-foreground">研究任务 · {run.status === 'awaiting_selection' ? '选择来源' : run.status === 'capturing' ? '采集中' : run.status === 'ready' ? '资料已入库' : run.status === 'partial' ? '部分资料已入库' : run.status === 'failed' ? '未完成' : '检索中'}</div>
    {run.status === 'awaiting_selection' && <>
      <div className="mt-2 space-y-2">{run.candidates.map(candidate => <label key={candidate.url} className="flex items-start gap-2 break-all">
        <input type="checkbox" checked={selected.includes(candidate.url)} disabled={candidate.access_status !== 'public'} onChange={event => setSelected(current => event.target.checked ? [...current, candidate.url] : current.filter(url => url !== candidate.url))} className="mt-0.5 h-4 w-4 accent-primary" />
        <span><span className="font-medium text-foreground">{candidate.title}</span> · {candidate.publisher} · 发现时间 {candidate.seen_at || '未知'}{candidate.access_status !== 'public' && ' · 不在采集范围'}</span>
      </label>)}</div>
      <button type="button" disabled={!selected.length} onClick={() => { void collect(); }} className="mt-3 min-h-9 rounded border border-glass-border px-3 text-xs text-foreground disabled:opacity-50">采集所选来源</button>
    </>}
    {!!run.jobs.length && <p className="mt-2">{run.jobs.filter(job => job.state === 'ready').length}/{run.jobs.length} 个来源已入库{run.jobs.some(job => job.state === 'failed') && '，部分失败'}</p>}
    {run.status === 'failed' && <p className="mt-2">{({ no_results: '未发现匹配的来源', rate_limited: '来源服务请求受限', ambiguous_subject: '公司名称与证券代码不一致或匹配不唯一', subject_not_found: '公开证券目录未找到该公司', provider_failed: '来源服务暂不可用' } as Record<string, string>)[run.error_code || ''] || run.error_code || run.jobs.find(job => job.error_code)?.error_code || '采集失败'}</p>}
    {error && <p role="alert" className="mt-2 text-status-failed-fg">{error}</p>}
    {error && (run.status === 'ready' || run.status === 'partial') && <button type="button" onClick={() => { answering.current = false; void answer(); }} className="mt-2 min-h-9 rounded border border-glass-border px-3 text-xs text-foreground">重试生成简报</button>}
  </div>;
}

function ChatCard({ message, onDelete, answered }: { message: ChatMessage; onDelete: (id: string) => void; answered: boolean }) {
  const [error, setError] = useState('');
  const restore = () => {
    const state = usePlaygroundStore.getState();
    state.setPrompt(message.content);
    if (message.input_media) {
      state.setInputMedia(message.input_media);
      usePlaygroundStore.setState({ mediaNames: { ...state.mediaNames, ...Object.fromEntries(message.input_media.map((path, i) => [path, message.asset_names?.[i] || path])) } });
    }
  };
  return <article className="relative pl-9 mb-8">
    <div className="absolute left-[11px] top-0 h-full w-px bg-border-subtle" />
    <div className="absolute left-0 top-1 flex h-6 w-6 items-center justify-center rounded-full border border-glass-border bg-surface text-text-muted"><Sparkles size={12} /></div>
    <section className="rounded-[18px] border border-glass-border bg-glass px-4 py-3">
      <div className="mb-2 flex items-center gap-2 font-mono text-[0.625rem] text-text-muted"><span>{message.role === 'user' ? '你 · Agent' : message.research_failure_stage ? 'Agent · 研究未完成' : 'Agent'}</span><span title={message.model}>{message.model && (message.model.length > 10 ? message.model.slice(0, 10) + '...' : message.model)}</span></div>
      <p className="whitespace-pre-wrap break-words text-sm leading-6 text-foreground"><PromptWithReferences prompt={message.content} mediaNames={message.asset_names || []} mediaPaths={message.input_media || []} mediaMap={Object.fromEntries((message.input_media || []).map((path, i) => [path, message.asset_names?.[i] || path]))} /></p>
      {!!message.knowledge_citations?.length && <div className="mt-3 border-t border-border-subtle pt-3 text-xs text-text-secondary">
        <div className="mb-2 font-medium text-foreground">检索来源</div>
        <ul className="space-y-2">{message.knowledge_citations.map(citation => <li key={citation.unit_id} className="break-all">
          <span className="font-medium text-foreground">{citation.title}</span> · {citation.locator} · {citation.scope === 'owner' ? '个人库' : '公共库'} · {citation.rights_status}
          <div className="font-mono text-[10px] text-text-muted">{citation.unit_id} · {citation.revision_id}</div>
          <span className="text-text-muted">{citation.source_uri}</span>
        </li>)}</ul>
      </div>}
      {message.research_run_id && <ResearchTask runId={message.research_run_id} answered={answered} />}
      {!!message.asset_names?.length && <div className="mt-3 flex flex-wrap gap-2">{message.asset_names.map((name, i) => <span key={i} title={name} className="rounded-md bg-emerald-500/15 px-1.5 py-0.5 text-xs text-emerald-300">@{shortReferenceLabel(name)}</span>)}</div>}
      {message.delivery_error && <p role="alert" className="mt-3 text-xs text-status-failed-fg">未发送：{message.delivery_error}</p>}
      <button type="button" onClick={restore} className="mt-3 inline-flex min-h-10 items-center gap-2 rounded-xl border border-glass-border px-3 text-xs text-text-secondary hover:text-primary"><ArrowUpLeft size={14} />{message.role === 'assistant' ? '填入输入框' : '编辑继续'}</button>
      <div className="mt-2 flex items-center text-xs text-text-muted"><time>{message.pending ? '提交中' : message.created_at ? new Date(message.created_at * 1000).toLocaleString() : '历史消息'}</time>{!message.pending && <OverflowActions label="消息操作" actions={[
        { label: '复制', onClick: () => { void navigator.clipboard.writeText(message.content).catch(() => setError('复制失败，请重试')); } },
        { label: '删除', danger: true, onClick: () => onDelete(message.id) },
      ]} />}</div>
      {error && <p role="alert" className="text-xs text-status-failed-fg">{error}</p>}
    </section>
  </article>;
}

export function mergeTimeline(history: PlaygroundGeneration[], messages: ChatMessage[]) {
  // Legacy messages have no timestamp: keep their existing order before dated entries.
  return [
    ...history.map(generation => ({ kind: 'generation' as const, id: generation.id, at: new Date(generation.created_at).getTime(), generation })),
    ...messages.map(message => ({ kind: 'chat' as const, id: message.id, at: (message.created_at || 0) * 1000, message })),
  ].sort((a, b) => a.at - b.at);
}

export default function SessionTimeline({ messages = [], busy = false, error = '', onDeleteMessage = () => {} }: {
  messages?: ChatMessage[]; busy?: boolean; error?: string; onDeleteMessage?: (id: string) => void;
} = {}) {

  const t = useTranslations('playground.timeline');
  const history = usePlaygroundStore((state) => state.history);
  const sorted = useMemo(() => mergeTimeline(history, messages), [history, messages]);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);
  const currentSession = usePlaygroundStore(state => state.activeSessionId);

  useEffect(() => {
    stickToBottomRef.current = true;
  }, [currentSession]);

  useEffect(() => {
    if (!stickToBottomRef.current) return;
    const element = scrollRef.current;
    if (!element) return;
    const frame = requestAnimationFrame(() => {
      if (stickToBottomRef.current && element === scrollRef.current) element.scrollTop = element.scrollHeight;
    });
    return () => cancelAnimationFrame(frame);
  }, [history, messages, busy, currentSession]);

  const hasContent = sorted.length > 0 || busy || !!error;
  useEffect(() => {
    const element = scrollRef.current;
    if (!element || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (stickToBottomRef.current) element.scrollTop = element.scrollHeight;
    });
    observer.observe(element);
    if (element.firstElementChild) observer.observe(element.firstElementChild);
    return () => observer.disconnect();
  }, [hasContent, currentSession]);

  if (sorted.length === 0 && !busy && !error) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-6 text-center">
        <Sparkles className="mb-4 h-11 w-11 text-text-muted opacity-40" />
        <p className="font-display text-base text-foreground">{t('emptyTitle')}</p>
        <p className="mt-1 max-w-sm text-xs leading-5 text-text-muted">{t('emptyBody')}</p>
      </div>
    );
  }

  return (
    <div
      ref={scrollRef}
      onScroll={(event) => {
        const element = event.currentTarget;
        stickToBottomRef.current = element.scrollHeight - element.scrollTop - element.clientHeight < 120;
      }}
      className="playground-scrollbar flex-1 overflow-y-auto px-4 py-5 md:px-6"
    >
      <div className="mx-auto max-w-5xl">
        {sorted.map(entry => entry.kind === 'generation' ? <GenerationTurn key={'generation-' + entry.id} generation={entry.generation} /> : <ChatCard key={'chat-' + entry.id} message={entry.message} onDelete={onDeleteMessage} answered={!!entry.message.research_run_id && messages.some(item => item.research_answer_id === entry.message.research_run_id)} />)}
        {busy && <p role="status" className="pl-9 py-3 text-sm text-text-muted">Agent 正在回复…</p>}
        {error && <p role="alert" className="pl-9 py-3 text-sm text-status-failed-fg">{error}</p>}
      </div>
    </div>
  );
}
