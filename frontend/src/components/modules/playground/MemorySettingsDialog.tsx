'use client';

import { useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { agentRequest } from '@/lib/api';

type Memory = { id: string; content: string; source_quote: string; revision?: number };
type Candidate = { content: string; category: string; source_session_id: string; source_message_id: string; source_quote: string };
type ExtractionResult = { candidates: Candidate[]; reason?: 'candidates_found' | 'no_history' | 'no_match' | 'already_confirmed'; scanned_turns?: number; scanned_sessions?: number };

type Scope = {id:string; name:string; enabled:boolean};
type RevisionHistory = {
  revision: number;
  original_quote: string | null;
  versions: { revision: number; content: string; replaced_at: string }[];
};

function MemoryHistory({ path, revision }: { path: string; revision: number }) {
  const [history, setHistory] = useState<RevisionHistory>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const load = async () => {
    if (loading || history) return;
    setLoading(true);
    setError('');
    try {
      const result = await agentRequest<RevisionHistory>(path + '/history');
      if (result.revision !== revision) setError('记忆已更新，请重新打开记忆设置。');
      else setHistory(result);
    } catch {
      setError('读取失败，请收起后重新展开。');
    } finally { setLoading(false); }
  };
  return <details className="w-full break-words text-text-muted" onToggle={event => {
    if (event.currentTarget.open) void load();
  }}>
    <summary className="cursor-pointer py-2">更正记录 · 当前第 {revision} 版</summary>
    <p role="status">{loading ? '读取中…' : error}</p>
    {history && <div className="space-y-2">
      <p>以下旧版不参与长期记忆召回。删除记忆会同时删除更正记录。</p>
      {history.versions.map(version => <div key={version.revision}>
        <p>第 {version.revision} 版 · {new Date(version.replaced_at.replace(' ', 'T') + 'Z').toLocaleString()} 被替换</p>
        <p className="whitespace-pre-wrap text-foreground">{version.content}</p>
      </div>)}
      {history.versions.length < revision - 1 && <p>部分早期版本未留存。</p>}
      {history.original_quote && <p>最初来源（非当前依据）：{history.original_quote}</p>}
    </div>}
  </details>;
}

export default function MemorySettingsDialog({onClose,initialAgent}: {onClose:()=>void;initialAgent?:Scope}) {
  const [agents,setAgents] = useState<Scope[]>([]);
  const [selected,setSelected] = useState(initialAgent?.id ?? 'default');
  useEffect(()=>{
    let active = true;
    agentRequest<Scope[]>('/instances').then(list=>{if(active && Array.isArray(list)) setAgents(list);}).catch(()=>{});
    return ()=>{active=false;};
  },[]);
  const options = agents.length ? agents : initialAgent ? [initialAgent] : [];
  return <MemoryPanel key={selected} scope={selected} onClose={onClose} selector={options.length>1 && <label className="mt-3 flex items-center justify-between gap-2 text-sm">记忆归属
    <select className="min-h-11 max-w-[70%] rounded-lg border border-glass-border bg-elevated px-2" value={selected} onChange={event=>setSelected(event.target.value)}>
      {options.map((agent,index)=><option key={agent.id} value={agent.id}>{agent.name}{agent.id==='default'?'（工作台）':' · '+index}</option>)}
    </select></label>}/>;
}

function MemoryPanel({scope,onClose,selector}:{scope:string;onClose:()=>void;selector:React.ReactNode}) {
  const personal = scope!=='default';
  const prefix = personal ? '/instances/'+encodeURIComponent(scope) : '';
  const [note,setNote] = useState('');
  const list = async () => personal ? {memories:await agentRequest<Memory[]>(prefix+'/memories')} : agentRequest<{ memories: Memory[] }>('/memories');
  const t = useTranslations('playground.sessions');
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [memories, setMemories] = useState<Memory[]>([]);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [extractionStatus, setExtractionStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const loadErrorLabel = t('memoryLoadFailed');

  const refreshMemories = async () => {
    const result = await list();
    setMemories(result.memories);
  };
  useEffect(() => {
    let cancelled = false;
    Promise.all([
      agentRequest<{ enabled: boolean }>(prefix+'/memory-settings'),
      list(),
    ]).then(([settings, result]) => {
      if (!cancelled) { setEnabled(settings.enabled); setMemories(result.memories); }
    }).catch(() => { if (!cancelled) setError(loadErrorLabel); });
    return () => { cancelled = true; };
  }, [loadErrorLabel]);
  const toggle = async () => {
    if (enabled === null || busy) return;
    setBusy(true); setError('');
    try {
      const result = await agentRequest<{ enabled: boolean }>(prefix+'/memory-settings', 'PATCH', { enabled: !enabled });
      setEnabled(result.enabled);
    } catch { setError(t('memorySaveFailed')); }
    finally { setBusy(false); }
  };
  const extract = async () => {
    setBusy(true); setError('');
    try {
      const result = await agentRequest<ExtractionResult>(prefix+'/memories/extract', 'POST');
      setCandidates(result.candidates);
      setExtractionStatus(result.candidates.length ? '' : result.reason === 'no_history'
        ? t('memoryCandidatesNoHistory')
        : result.reason === 'already_confirmed'
          ? t('memoryCandidatesAlreadyConfirmed')
          : t('memoryCandidatesNoMatch'));
    } catch { setError(t('memoryActionFailed')); }
    finally { setBusy(false); }
  };
  const save = async (candidate: Candidate) => {
    setBusy(true); setError('');
    try {
      await agentRequest(prefix+'/memories', 'POST', candidate);
      setCandidates(current => current.filter(item => item !== candidate));
      await refreshMemories();
    } catch { setError(t('memoryActionFailed')); }
    finally { setBusy(false); }
  };
  const edit = async (memory: Memory, content: string) => {
    if (!content.trim() || content === memory.content) return;
    setBusy(true); setError('');
    try { await agentRequest(prefix+'/memories/'+memory.id, 'PATCH', { content: content.trim(), revision:memory.revision }); await refreshMemories(); }
    catch { setError(t('memoryActionFailed')); }
    finally { setBusy(false); }
  };
  const remove = async (id: string) => {
    setBusy(true); setError('');
    try { await agentRequest(prefix+'/memories/'+id, 'DELETE'); await refreshMemories(); }
    catch { setError(t('memoryActionFailed')); }
    finally { setBusy(false); }
  };

  return <div role="dialog" aria-label={t('memorySettings')} className="fixed inset-0 z-[90] flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
    <section className="max-h-[80vh] w-full max-w-md overflow-y-auto rounded-xl border border-glass-border bg-elevated p-4 shadow-xl" onClick={event => event.stopPropagation()}>
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-foreground">{t('memorySettings')}</h2>
        <button type="button" onClick={onClose} className="text-xs text-text-muted hover:text-foreground">{t('close')}</button>
      </div>
      {selector}
      <p className="mt-2 text-xs leading-5 text-text-muted">{personal?'仅管理这位助理的记忆。关闭后保留已保存内容，近期对话仍会使用。':t('memorySettingsDescription')}</p>
      <p className="mt-1 text-xs leading-5 text-text-muted">{t('memorySaveDescription')}</p>
      {personal && <form className="mt-3 flex gap-2" onSubmit={async event=>{
        event.preventDefault(); if (busy || !note.trim()) return;
        setBusy(true);setError('');
        try {await agentRequest(prefix+'/memories','POST',{content:note.trim()});setNote('');await refreshMemories();}
        catch {setError(t('memorySaveFailed'));} finally {setBusy(false);}
      }}><input className="min-h-11 min-w-0 flex-1 rounded-lg border border-glass-border bg-transparent px-2" aria-label="新记忆" placeholder="希望助理记住什么？" maxLength={2000} value={note} disabled={busy} onChange={event=>setNote(event.target.value)}/><button disabled={busy || !note.trim()}>保存记忆</button></form>}
      {error && <p role="alert" className="mt-2 text-xs text-status-failed-fg">{error}</p>}
      <label className="mt-3 flex min-h-11 items-center justify-between gap-3 rounded-lg px-2 hover:bg-hover-bg">
        <span className="text-xs text-foreground">{t('memoryEnable')}</span>
        <input type="checkbox" aria-label={t('memoryEnable')} checked={enabled ?? false} disabled={enabled === null || busy} onChange={() => { void toggle(); }} className="h-4 w-4 accent-primary" />
      </label>
      <div className="mt-4 border-t border-border-subtle pt-3">
        <div className="mb-2 flex items-center justify-between gap-3">
          <h3 className="text-xs font-medium text-foreground">{t('confirmedMemories')}</h3>
          <button type="button" disabled={busy} onClick={() => { void extract(); }} className="min-h-9 rounded-lg border border-glass-border px-2 text-xs text-text-secondary hover:text-primary disabled:opacity-50">{t('extractMemoryCandidates')}</button>
        </div>
        {extractionStatus && <p role="status" className="mb-2 rounded-lg bg-surface-inset p-2 text-xs leading-5 text-text-muted">{extractionStatus}</p>}
        {candidates.map(candidate => <div key={`${candidate.source_message_id}-${candidate.source_quote}`} className="mb-2 rounded-lg bg-surface-inset p-2 text-xs">
          <p>{candidate.content}</p><p className="mt-1 text-text-muted">{t('memorySource')}{candidate.source_quote}</p>
          <button type="button" disabled={busy} onClick={() => { void save(candidate); }} className="mt-2 min-h-8 rounded-md bg-primary/15 px-2 text-primary disabled:opacity-50">{t('confirmMemory')}</button>
        </div>)}
        {memories.map(memory => <div key={memory.id} className="mb-2 flex flex-wrap items-center gap-2 rounded-lg bg-surface-inset p-2 text-xs">
          {memory.source_quote && <p className="w-full break-words text-text-muted">{t('memorySource')}{memory.source_quote}</p>}
          <input aria-label={t('editMemory')} defaultValue={memory.content} key={`${memory.id}:${memory.content}`} onBlur={event => { void edit(memory, event.target.value); }} className="min-w-0 flex-1 bg-transparent text-foreground outline-none focus:ring-1 focus:ring-primary" />
          <button type="button" disabled={busy} onClick={() => { void remove(memory.id); }} className="min-h-8 px-2 text-text-muted hover:text-status-failed-fg disabled:opacity-50">{t('delete')}</button>
          {personal && memory.revision && memory.revision > 1 && <MemoryHistory key={memory.revision}
            path={`${prefix}/memories/${memory.id}`} revision={memory.revision} />}
        </div>)}
      </div>
    </section>
  </div>;
}
