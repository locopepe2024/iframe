"use client";

import { useEffect, useRef, useState } from "react";
import { API_URL, api, authenticatedFetch, getApiKeyIdentity } from "@/lib/api";
import MemorySettingsDialog from '@/components/modules/playground/MemorySettingsDialog';
import { toast } from "@/store/toastStore";
import { createVoiceCapture } from '@/lib/companionVoiceCapture';
import { parsePerformance, useDialogueAudio } from "../tavern/performance";
import { characterState, readEvent, relationshipPrompt, type Temperament } from '../tavern/relationship';

const initial = {name:"", background:"", knowledge:"", personality:"", mood:"平静", voice:""};
const writer = {
    ...initial, name:"林笺", background:"口述史采访者、日记和回忆录作者。喜欢从一张旧照片或一句家常话开始写故事。",
    knowledge:"擅长梳理时间、人物关系和生活细节。区分自己的观点与用户亲历，保留不确定的日期，不虚构共同经历、引语或查证结果。",
    personality:"温和、细腻，有自己的判断。对人和故事有好奇心，为了写出真实、有个人特点的作品，留心转折处的动作、声音和原话。先听再问，一次只追问一个值得展开的细节。对方不想谈时就停下。受托起草时只用用户讲过的素材，保留原有口吻，直接给出可修改的第一人称初稿。",
};
const interview = `日常分享时先接住一个具体细节，允许只听，不必每轮提问。被问看法时先给自己的判断和理由，把猜测说成猜测。
接着聊之前，区分用户亲口说过的、你自己提过的、用户已纠正或拒绝展开的。以用户最新意愿为先。自己曾问到的事情不算用户确认，已回答或被跳过的问题不要再追。
愿意接受采访时，选一个用户刚提到、还没展开的细节。遇见了谁，可以听听见面时说了什么；说到愿望，可以问后续。只问一个简短的开放问题，问完即停。不给备选答案，不补写场景、职业动作、动机或感受。用户只想讲述时，不要借机开启另一个问题。
明确拒绝就立刻停问，不换种说法再问；连续简短回应或记不清就留白。转题时跟随新话题。纠正以最新说法为准。要求写稿时直接写，排除不愿收录的内容，保留不确定性，不把你的比喻当作事实。不要声称已保存或已预约。`;
const fields = {background:"背景", knowledge:"知识与经历", personality:"性格与说话方式"};
const emotions = ["平静","高兴","悲伤","愤怒","害怕","厌恶","惊讶"];
type Turn = {question:string; reply:string; emotion:string; created_at?:string; temperament?:Temperament} & Pick<ReturnType<typeof parsePerformance>, 'relationship'|'feeling'|'motivation'>;
type Narrative = {temperament?:Temperament;topics:Record<string,string>;current:string;quiet:boolean;pending?:{
    topic:string;target:string;motive?:'fact'|'emotion'|'relationship'|'writing';goal?:string;
}|null};
type Chat = {profile:typeof initial; turns:Turn[];narrative?:Narrative|null};
const input = "block w-full min-h-11 rounded-lg border border-glass-border bg-transparent p-2";

export default function Companion() {
    const [owner,setOwner] = useState("");
    useEffect(() => {
        const refresh = () => setOwner(getApiKeyIdentity() || "");
        refresh();
        window.addEventListener("iframe:workspace-identity-changed",refresh);
        return () => window.removeEventListener("iframe:workspace-identity-changed",refresh);
    },[]);
    return owner ? <AssistantHome key={owner} owner={owner}/> : <p className="p-6">请先在<a href="/" className="underline">工作区</a>登录后使用虚拟伴侣。</p>;
}

type Assistant = {id:string; name:string; enabled:boolean};
type Session = Chat & {revision:number;last_submission_id?:string};
type MemoryRef = {memory_id:string;source_agent:string;revision:number;source_type:string;purpose:string;content:string};
type TurnRequest = {local_timezone:string;casual:boolean;submission_id:string; revision:number; question:string; expression_context:string; character:unknown};
type TurnReceipt = {submission_id:string; revision:number; turn:Turn; narrative:Narrative};
function ChatTime({value,pending=false}:{value?:string;pending?:boolean}) {
    const date = value ? new Date(value) : null;
    const style = 'block text-center text-sm text-text-secondary';
    if (!date || !Number.isFinite(date.getTime())) return <span className={style}>{pending?'发送时间未知':'聊天日期未知'}</span>;
    return <time className={style} dateTime={value}>{pending?'发送于 ':''}{date.toLocaleString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})}</time>;
}
class EvidenceRejected extends Error {}
class RevisionConflict extends Error {}
class TurnRejected extends Error {}

async function request<T>(owner:string, path:string, method='GET', data?:unknown, signal?:AbortSignal):Promise<T> {
    if (owner !== getApiKeyIdentity()) throw new Error('账户已切换');
    const response = await authenticatedFetch(API_URL+'/agent/instances'+path, {
        method, signal, headers:{'Content-Type':'application/json'}, body:data === undefined ? undefined : JSON.stringify(data),
    });
    if (path.endsWith('/companion/turn') && response.status === 502) {
        const detail = (await response.json().catch(()=>null))?.detail;
        const reasons:Record<string,string> = {
            '未能识别本轮话题':'助理没能识别这轮话题，请重试。',
            '本轮回复格式无效':'助理回复格式异常，请重试。',
            '云模型返回空回复':'云端模型返回了空回复，请重试。',
            'uniart_auth_failed':'云端模型认证失败，请检查模型设置。',
            '云模型请求失败，请检查当前账号的模型权限后重试':'云端模型请求失败，请检查模型权限。',
            '本轮模型结果不完整':'话题分析未完成，请重试。',
            '本轮回复不完整':'回复被截断，请重试。',
            '日记草稿格式无效':'日记草稿格式异常，请重试。',
            '日记草稿生成不完整':'日记草稿被截断，请缩短素材后重试。',
            '记忆核验片段无效':'记忆片段核验失败，请重试。',
        };
        if (typeof detail==='string' && Object.prototype.hasOwnProperty.call(reasons,detail)) {
            throw new TurnRejected(reasons[detail]);
        }
    }
    if (path.endsWith('/companion/turn') && response.status === 422) {
        throw new TurnRejected('输入、会话长度或写作素材超出限制，请缩短内容或新建会话。');
    }
    if (path.endsWith('/companion/turn') && response.status === 410) throw new TurnRejected('本轮已取消。');
    if (path.endsWith('/companion/diary') && response.status===422) throw new Error('请检查素材是否为空或过长，必要时分批选择。');
    if (response.status === 412) throw new EvidenceRejected('记忆依据不足或授权已变更，已保留输入，请重新发送。');
    if (response.status === 409) throw new RevisionConflict('对话状态已变化，请核对最新记录。');
    if (!response.ok) throw new Error('操作失败，请重试。');
    const result = await response.json();
    if (owner !== getApiKeyIdentity()) throw new Error('账户已切换');
    return result;
}

function AssistantHome({owner}:{owner:string}) {
    const [active,setActive] = useState<{agent:Assistant; session:Session}|null>(null);
    const [agents,setAgents] = useState<Assistant[]>([]);
    const [loading,setLoading] = useState(true);
    const [error,setError] = useState('');
    const [start,setStart] = useState(false);
    async function refresh() {
        setLoading(true);
        setError('');
        try {
            const list = await request<Assistant[]>(owner,'');
            const personal = list.filter(item=>item.id!=='default');
            setAgents(personal);
            setStart(!personal.length);
        } catch { setError('助理列表加载失败'); }
        finally { setLoading(false); }
    }
    useEffect(()=>{void refresh();},[owner]);
    async function open(agent:Assistant) {
        setLoading(true);
        try {
            const data = await request<Session>(owner,'/'+agent.id+'/companion');
            setActive({agent,session:{...data,profile:{...initial,...data.profile}}});
        } catch { setError('对话加载失败'); }
        finally { setLoading(false); }
    }
    if (loading) return <p role="status" className="p-6">正在打开我的助理…</p>;
    if (error) return <div className="p-6" role="alert">{error} <button onClick={()=>void refresh()}>重试</button></div>;
    if (active || start) return <ChatRoom owner={owner} current={active} leave={()=>{setStart(false);setActive(null);void refresh();}}/>;
    return <main className="mx-auto max-w-3xl space-y-5 p-5">
        <a href="/">返回工作区</a><h1 className="text-xl font-semibold">我的助理</h1>
        <div className="grid gap-3 sm:grid-cols-2">{agents.map((agent,index)=><button key={agent.id} className="rounded-xl border border-glass-border p-4 text-left hover:bg-hover-bg" onClick={()=>void open(agent)}>
            <strong>{agent.name}</strong><p className="text-sm text-text-secondary">助理 {index+1} · {agent.enabled?'长期记忆已开启':'长期记忆已关闭'}</p>
        </button>)}</div>
        <button className="min-h-11 rounded-lg bg-primary px-4" onClick={()=>setStart(true)}>新建助理</button>
    </main>;
}


function DiaryPicker({chat,generate,close}:{chat:Chat;generate:(messages:number[],edits:Record<number,string>,note:string)=>Promise<{draft:string}>;close:()=>void}) {
    const [selected,select] = useState<number[]>([]);
    const [from,setFrom] = useState('');
    const [until,setUntil] = useState('');
    const [preview,setPreview] = useState(false);
    const [edits,edit] = useState<Record<number,string>>({});
    const [note,setNote] = useState('');
    const [draft,setDraft] = useState('');
    const [error,setError] = useState('');
    const [loading,setLoading] = useState(false);
    const state = chat.narrative as {history_start?:number;project?:{chat_start?:number}}|null;
    const start = Math.max(state?.history_start ?? 0,state?.project?.chat_start ?? 0);
    function day(date:Date) {
        return Number.isFinite(date.getTime()) ? [date.getFullYear(),String(date.getMonth()+1).padStart(2,'0'),String(date.getDate()).padStart(2,'0')].join('-') : '';
    }
    const rows = chat.turns.slice(start).map((turn,offset)=>{
        const index = start+offset;
        const prior = index>start ? chat.turns[index-1].reply.trim() : '';
        return {id:index*2,date:turn.created_at ? day(new Date(turn.created_at)) : '',text:turn.question,prior:/[？?]$/.test(prior)?prior:''};
    });
    const chosen = rows.filter(row=>selected.includes(row.id));
    const visible = preview ? chosen : rows.filter(row=>(!from&&!until)||row.date && (!from||row.date>=from)&&(!until||row.date<=until));
    function toggle(id:number,checked:boolean) {
        select(previous=>checked ? [...previous,id] : previous.filter(value=>value!==id && (id%2!==0||value!==id-1)));
    }
    async function write() {
        setLoading(true);
        setError('');
        try {
            const changes = Object.fromEntries(chosen.filter(row=>edits[row.id]!==undefined).map(row=>[row.id,edits[row.id]]));
            const result = await generate(selected,changes,note);
            setDraft(result.draft);
        } catch (failure) { setError(failure instanceof Error ? failure.message : '生成失败，请重试'); }
        finally {setLoading(false);}
    }
    return <section aria-label="日记取材" className="flex min-h-0 flex-1 flex-col gap-3">
        <div className="flex items-center justify-between"><button className="min-h-11" onClick={close}>取消</button><strong>{draft?'日记草稿':preview?'梳理素材':'选择聊天记录'}</strong><span>已选 {selected.length} 条</span></div>
        {draft ? <textarea aria-label="日记草稿" className="min-h-0 flex-1 rounded-xl bg-hover-bg p-3 text-base" value={draft} onChange={event=>setDraft(event.target.value)}/> : <>
        {!preview && <div className="flex flex-wrap items-center gap-2 text-sm">
            {['今天','昨天','最近七天','全部日期'].map((label,index)=><button key={label} className="min-h-11" onClick={()=>{
                const date = new Date();
                date.setDate(date.getDate()-[0,1,6,0][index]);
                setFrom(index===3?'':day(date));setUntil(index===3?'':day(index===1?date:new Date()));
            }}>{label}</button>)}
            <input className="min-h-11 min-w-0 bg-transparent" aria-label="开始日期" type="date" value={from} onChange={event=>setFrom(event.target.value)}/>
            <input className="min-h-11 min-w-0 bg-transparent" aria-label="结束日期" type="date" value={until} onChange={event=>setUntil(event.target.value)}/>
            <button className="min-h-11" onClick={()=>select(Array.from(new Set([...selected,...visible.map(row=>row.id)])))}>全选当前原话</button>
            <button className="min-h-11" onClick={()=>select([])}>清空选择</button></div>}
        <p className="text-sm text-text-secondary">{preview?'核对原话，矛盾处可在补充中说明。修改只用于本次草稿。':'跨日期选择会保留。勾选上一问可帮助理解短答，问题本身不作为事实。'}</p>
        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto">
        {!visible.length && <p>没有符合条件的聊天记录</p>}
        {visible.map(row=><article key={row.id} className="rounded-xl bg-hover-bg p-3 break-words">
            <small>{row.date||'日期未知'}</small>
            {row.prior && selected.includes(row.id) && <label className="flex min-h-11 items-center gap-2 text-sm"><input type="checkbox" checked={selected.includes(row.id-1)} onChange={event=>toggle(row.id-1,event.target.checked)}/>关联上一问：{row.prior}</label>}
            <label className="flex min-h-11 items-center gap-2 whitespace-pre-wrap"><input type="checkbox" checked={selected.includes(row.id)} onChange={event=>toggle(row.id,event.target.checked)}/>我：{row.text}</label>
            {preview && <textarea aria-label="编辑素材" className="w-full bg-transparent text-base" maxLength={4000} value={edits[row.id]??row.text} onChange={event=>edit({...edits,[row.id]:event.target.value})}/>}
        </article>)}
        {preview && <textarea aria-label="补充说明" maxLength={4000} placeholder="补充说明或更正（可选）" className="w-full rounded-xl bg-hover-bg p-3 text-base" value={note} onChange={event=>setNote(event.target.value)}/>}
        </div></>}
        {error && <p role="alert">{error}</p>}
        <div className="flex flex-wrap items-center justify-between gap-2">
        {preview && <button className="min-h-11" disabled={loading} onClick={()=>{if(draft)setDraft('');else setPreview(false);setError('');}}>{draft?'返回素材':'返回选择'}</button>}
        {draft && <a className="py-3" download="日记草稿.txt" href={'data:text/plain;charset=utf-8,'+encodeURIComponent(draft)}>下载草稿</a>}
        <button className="min-h-11 rounded-lg bg-primary px-4 disabled:opacity-50" disabled={!chosen.length||loading} onClick={()=>preview?void write():setPreview(true)}>{loading?'正在整理…':draft?'重新生成':preview?'生成日记':'梳理素材'}</button>
        </div></section>;
}

function VoiceBar({owner,agent,receive,interrupt}:{owner:string;agent:string;receive:(text:string,live:()=>boolean)=>void;interrupt:()=>void}) {
    const path = `/${agent}/companion/voice-`;
    const [availability,setAvailability] = useState<'checking'|'ready'|'unavailable'|'failed'>('checking');
    const [attempt,setAttempt] = useState(0);
    const [stunUrl,setStunUrl] = useState<string>();
    const [state,setState] = useState<'text'|'connecting'|'live'|'muted'>('text');
    const end = useRef<null|(()=>void)>(null);
    const mic = useRef<MediaStreamTrack|null>(null);
    const latest = useRef({receive,interrupt});
    useEffect(()=>{latest.current={receive,interrupt};});
    useEffect(()=>{
        const controller = new AbortController();
        setAvailability('checking');
        void request<{cloud:boolean;stun_url?:string}>(owner,path+'capability','GET',undefined,AbortSignal.any([controller.signal,AbortSignal.timeout(10000)]))
            .then(result=>{
                if (controller.signal.aborted) return;
                if (typeof result.cloud !== 'boolean') throw new Error();
                setStunUrl(result.stun_url);
                setAvailability(result.cloud ? 'ready' : 'unavailable');
            }).catch(()=>{if (!controller.signal.aborted) setAvailability('failed');});
        const leave = ()=>end.current?.();
        window.addEventListener('pagehide',leave);
        return ()=>{controller.abort();window.removeEventListener('pagehide',leave);leave();};
    },[owner,path,attempt]);
    if (availability !== 'ready') return <div className="flex shrink-0 flex-wrap items-center gap-x-3 text-sm">
        <span>文字＋语音 · 云端</span>
        <span role="status">{availability==='checking'?'检查中…':availability==='failed'?'检查失败':'当前账户暂不可用'}</span>
        {availability!=='checking' && <button type="button" className="min-h-11" onClick={()=>setAttempt(value=>value+1)}>重新检查</button>}
    </div>;
    async function start() {
        if (end.current || !window.confirm('允许本次通话将麦克风原声上传至云端识别吗？转写将自动发送并保存到对话，不会自动写入长期记忆。挂断后停止上传。')) return;
        const capture = createVoiceCapture();
        const mode = path+'mode';
        let epoch = 0;
        let closed = false;
        const live = ()=>!closed && owner===getApiKeyIdentity();
        const revoke = ()=>request(owner,mode,'PUT',{mode:'text',expected_epoch:epoch,operation_id:crypto.randomUUID()}).catch(()=>{});
        const finish = ()=>{
            if (closed) return;
            closed=true;
            clearTimeout(timer);
            clearInterval(check);
            capture.stop();
            mic.current=null;
            end.current=null;
            latest.current.interrupt();
            setState('text');
            if (epoch) void revoke();
        };
        const fail = ()=>{if (!closed) {finish(); toast.error('语音连接已断开，可以继续打字。');}};
        const timer = window.setTimeout(fail,30000);
        const check = window.setInterval(()=>{if (!live()) finish();},500);
        end.current=finish;
        setState('connecting');
        try {
            const current = await request<{mode_epoch:number}>(owner,mode);
            if (!live()) return finish();
            epoch = (await request<{mode_epoch:number}>(owner,mode,'PUT',{mode:'cloud',expected_epoch:current.mode_epoch,operation_id:crypto.randomUUID(),audio_allowed:true})).mode_epoch;
            if (closed) return void revoke();
            const started = await capture.start({sessionId:agent,epoch},async()=>true,live,async peer=>{
                mic.current=peer.getSenders()[0].track;
                mic.current?.addEventListener('ended',fail,{once:true});
                const port=peer.createDataChannel('transcript');
                port.onopen=()=>{if(live()){clearTimeout(timer);setState('live');}};
                port.onclose=fail;
                port.binaryType='arraybuffer';
                port.onmessage=event=>{
                    if (!live() || !mic.current?.enabled) return;
                    if (typeof event.data==='string') latest.current.receive(event.data,live);
                    else if (event.data instanceof ArrayBuffer && event.data.byteLength===1 && new Uint8Array(event.data)[0]===1) latest.current.interrupt();
                };
                peer.onconnectionstatechange=()=>{if(['failed','disconnected','closed'].includes(peer.connectionState)) fail();};
                await peer.setLocalDescription(await peer.createOffer());
                if (peer.iceGatheringState!=='complete') await new Promise<void>(resolve=>{
                    const timeout=window.setTimeout(resolve,8000);
                    peer.onicegatheringstatechange=()=>{if(peer.iceGatheringState==='complete'){clearTimeout(timeout);resolve();}};
                });
                if(!live()) return;
                const answer=await request<RTCSessionDescriptionInit>(owner,path+'offer','POST',{epoch,sdp:peer.localDescription?.sdp});
                if(live()) await peer.setRemoteDescription(answer);
            },stunUrl);
            if(!started) fail();
        } catch {fail();}
    }
    return <div className="flex shrink-0 flex-wrap items-center gap-x-3 text-sm">
        {state==='text' ? <button className="min-h-11" onClick={()=>void start()}>文字＋语音 · 云端</button> : <>
            <span role="status">{state==='connecting'?'正在连接…':state==='muted'?'已静音':'正在听'}</span>
            {state!=='connecting' && <><button className="min-h-11" onClick={()=>{if(mic.current){mic.current.enabled=state==='muted';setState(mic.current.enabled?'live':'muted');}}}>{state==='muted'?'开麦':'静音'}</button>
            <button className="min-h-11" onClick={interrupt}>停止朗读</button></>}
            <button className="min-h-11" onClick={()=>end.current?.()}>挂断</button>
        </>}
    </div>;
}

function ChatRoom({owner,current,leave}:{owner:string; current:{agent:Assistant;session:Session}|null; leave:()=>void}) {
    const [agent,setAgent] = useState(current?.agent);
    const [revision,setRevision] = useState(current?.session.revision ?? 0);
    const [chat,setChat] = useState<Chat>(current?.session ?? {profile:initial,turns:[]});
    const [memoryOpen,setMemoryOpen] = useState(false);
    const [legacy,setLegacy] = useState<Chat|null>(()=>{
        if(current) return null;
        try { return JSON.parse(localStorage.getItem('companion.chat.v1.'+owner)||'null'); } catch { return null; }
    });
    const [pending,setPending] = useState<{next:Chat;refs:MemoryRef[];submissionId:string}|null>(null);
    const [profile,setProfile] = useState(chat.profile);
    const [diary,setDiary] = useState(false);
    const [editing,setEditing] = useState(!profile.name);
    const [question,setQuestion] = useState("");
    const [voiceDraft,setVoiceDraft] = useState(false);
    const queuedVoice = useRef<{text:string;live:()=>boolean;expectedRevision:number}|null>(null);
    const [waitingVoice,setWaitingVoice] = useState('');
    function retainVoice(text:string) {
        setQuestion(draft=>[draft,text].filter(Boolean).join('\n'));
        setVoiceDraft(true);
    }
    useEffect(()=>{ if (!question) setVoiceDraft(false); },[question]);
    const [needsSync,setNeedsSync] = useState(false);
    const [syncing,setSyncing] = useState(false);
    const [busy,setBusy] = useState(false);
    const [inFlight,setInFlight] = useState('');
    const sentAt = useRef<string | undefined>(undefined);
    const active = useRef<AbortController|null>(null);
    const isWriter = chat.profile.background === writer.background;
    const running = useRef<TurnRequest|null>(null);
    const [stopping,setStopping] = useState(false);
    const [uncertain,setUncertain] = useState(false);
    const recoveryKey = agent && `companion.pending.v1.${encodeURIComponent(owner)}.${agent.id}`;
    useEffect(()=>{
        if (!recoveryKey) return;
        try {
            const stored = JSON.parse(sessionStorage.getItem(recoveryKey) || 'null');
            if (!stored) return;
            setQuestion(stored.draft || '');
            if (stored.sent && stored.sent.revision === revision) {
                running.current = stored.sent;
                sentAt.current = stored.sentAt;
                setInFlight(stored.sent.question);
                setBusy(true);
                setUncertain(true);
            } else if (stored.sent && (current?.session.last_submission_id !== stored.sent.submission_id
                    || revision !== stored.sent.revision + 1)) {
                setQuestion([stored.sent.question,stored.draft].filter(Boolean).join('\n'));
            }
        } catch {}
    },[recoveryKey]);
    useEffect(()=>{
        if (!recoveryKey) return;
        try {
            const draft = [question,waitingVoice].filter(Boolean).join('\n');
            if (running.current || draft) sessionStorage.setItem(recoveryKey,JSON.stringify({sent:running.current,sentAt:sentAt.current,draft}));
            else sessionStorage.removeItem(recoveryKey);
        } catch {}
    },[recoveryKey,question,waitingVoice,inFlight,uncertain,busy]);
    const canAppend = isWriter && !!inFlight && !pending && !stopping && !uncertain;
    useEffect(()=>()=>active.current?.abort(),[]);
    const [voices,setVoices] = useState<Awaited<ReturnType<typeof api.getVoices>>>([]);
    const pane = useRef<HTMLDivElement>(null);
    const audio = useDialogueAudio();
    useEffect(() => {
        let active = true;
        api.getVoices().then(list => { if (active) setVoices(list); }).catch(() => { if(active) toast.error("音色目录暂不可用，可以继续文字对话。"); });
        return () => { active = false; };
    },[]);
    useEffect(() => { if (pane.current) pane.current.scrollTop = pane.current.scrollHeight; },[chat,editing,inFlight]);
    function acceptReceipt(receipt:TurnReceipt, sent:TurnRequest) {
        if (receipt.submission_id !== sent.submission_id || receipt.revision !== sent.revision+1 || !receipt.turn) {
            throw new Error('未能确认保存结果');
        }
        setRevision(receipt.revision);
        setChat(previous=>({...previous,turns:[...previous.turns,receipt.turn],narrative:receipt.narrative}));
    }
    async function cancelRunning() {
        const sent = running.current;
        if (!sent || !agent) return true;
        setStopping(true);
        setUncertain(false);
        active.current?.abort();
        active.current = null;
        const path = '/'+agent.id+'/companion/turn';
        try {
            const status = await request<{cancelled:boolean}>(owner,path+'/cancel','POST',sent,AbortSignal.timeout(15000));
            if (typeof status.cancelled !== 'boolean') throw new Error('未能确认保存结果');
            if (!status.cancelled) {
                acceptReceipt(await request<TurnReceipt>(owner,path,'POST',sent,AbortSignal.timeout(15000)),sent);
                setInFlight('');
                setBusy(false);
            }
            running.current = null;
            return status.cancelled;
        } catch (error) {
            if (error instanceof RevisionConflict) {
                setNeedsSync(true);
                running.current = null;
                setQuestion(draft=>[sent.question,draft].filter(Boolean).join('\n'));
                setInFlight('');
                setBusy(false);
            } else {
                setUncertain(true);
            }
            toast.error(error instanceof Error ? error.message : '请再次确认保存结果');
            return false;
        } finally { setStopping(false); }
    }
    useEffect(()=>{
        if (!uncertain || stopping || !inFlight) return;
        const reconnect = ()=>void stopWaiting();
        window.addEventListener('online',reconnect,{once:true});
        return ()=>window.removeEventListener('online',reconnect);
    },[uncertain,stopping,inFlight]);
    async function stopWaiting() {
        if (stopping) return;
        if (running.current) {
            if (await cancelRunning()) {
                setQuestion(draft=>[inFlight,draft].filter(Boolean).join('\n'));
                setInFlight('');
                setBusy(false);
            }
            return;
        }
        if (!active.current || pending || !inFlight) return;
        active.current.abort();
        active.current = null;
        setQuestion(draft=>[inFlight,draft].filter(Boolean).join('\n'));
        setInFlight('');
        setBusy(false);
    }
    async function persist(next:Chat,memoryRefs:MemoryRef[] = [],submissionId?:string) {
        let target = agent;
        if (!target) {
            target = await request<Assistant>(owner,'','POST',{name:next.profile.name});
            setAgent(target);
        }
        const saved = await request<{revision:number;narrative?:Narrative}>(owner,'/'+target.id+'/companion','PUT',{...next,revision,memory_refs:memoryRefs,submission_id:submissionId}).catch(error=>{
            if (submissionId && (error instanceof EvidenceRejected || error instanceof RevisionConflict)) {
                setPending(null);
                setQuestion(draft=>[next.turns.at(-1)?.question,draft].filter(Boolean).join('\n'));
            }
            throw error;
        });
        setRevision(saved.revision);
        setChat(saved.narrative ? {...next,narrative:saved.narrative} : next);
        setPending(null);
    }
    async function action(work:()=>Promise<void>) {
        if (busy) return;
        setBusy(true);
        try { await work(); }
        catch (error) { toast.error(error instanceof Error ? error.message : '操作失败，请重试。'); }
        finally { setBusy(false); }
    }
    async function syncChat() {
        if (!agent || syncing || busy || active.current) return;
        setSyncing(true);
        try {
            const latest = await request<Session>(owner,'/'+agent.id+'/companion','GET',undefined,AbortSignal.timeout(15000));
            if (owner !== getApiKeyIdentity()) return;
            if (!latest.profile || !Array.isArray(latest.turns) || !Number.isInteger(latest.revision) || latest.revision < revision) throw new Error();
            setRevision(latest.revision);
            setChat(latest);
            setProfile(latest.profile);
            setNeedsSync(false);
            toast.success('对话已同步。请核对最近的消息，再决定是否发送草稿。');
        } catch {
            toast.error('同步失败，输入已保留，请再次同步。');
        } finally { setSyncing(false); }
    }
    useEffect(()=>{
        const queued = queuedVoice.current;
        if (!queued || busy || active.current) return;
        queuedVoice.current = null;
        setWaitingVoice('');
        if (revision!==queued.expectedRevision || !queued.live() || !agent || pending || uncertain || needsSync || syncing || queued.text.length>4000) {
            retainVoice(queued.text);
            return;
        }
        void send(queued.text,queued.live);
    });
    async function send(transcript?:string, live?:()=>boolean) {
        if (needsSync || syncing) return;
        const message = (transcript ?? question).trim();
        if (!message || (busy && !canAppend) || pending || owner !== getApiKeyIdentity() || !agent) return;
        const text = [inFlight,message].filter(Boolean).join('\n');
        if (text.length > 4000) return toast.error('本轮内容较长，请等保存后再发送补充。');
        active.current?.abort();
        if (running.current && !(await cancelRunning())) return;
        const controller = new AbortController();
        active.current = controller;
        const stale = () => controller.signal.aborted || owner !== getApiKeyIdentity();
        setInFlight(text);
        if (!transcript) setQuestion('');
        setBusy(true);
        const {voice,...persona} = chat.profile;
        try {
        const character = characterState(chat.turns, persona.name, true);
        if (revision > 0) {
            const sent = {local_timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,casual:!isWriter,submission_id:crypto.randomUUID(),revision,question:text,
                expression_context:isWriter ? interview+"\n"+relationshipPrompt(chat.turns,persona.name,true,chat.turns.length) : "",
                character:character && {...character,emotion:character.emotion || persona.mood}};
            running.current = sent;
            sentAt.current = new Date().toISOString();
            try {
                const receipt = await request<TurnReceipt>(owner,'/'+agent.id+'/companion/turn','POST',sent,AbortSignal.any([controller.signal,AbortSignal.timeout(120000)]));
                if (!stale()) {
                    acceptReceipt(receipt,sent);
                    if (!queuedVoice.current && live?.() && voice && receipt.turn.reply) void audio.speak(audio.stop(),receipt.turn.reply,voice,receipt.turn.emotion,()=>{});
                }
            } catch (error) {
                if (stale()) return;
                if (error instanceof EvidenceRejected || error instanceof RevisionConflict || error instanceof TurnRejected) throw error;
                if (await cancelRunning()) {
                    setQuestion(draft=>[text,draft].filter(Boolean).join('\n'));
                    setBusy(false);
                    setInFlight('');
                    toast.error('本轮未保存，已保留输入。');
                }
                return;
            } finally { if (!stale()) running.current = null; }
            return;
        }
        throw new Error('请先保存助理资料。');
        } catch (error) { if (!stale()) {
            setQuestion(draft=>[text,draft].filter(Boolean).join('\n'));
            if (error instanceof RevisionConflict) setNeedsSync(true);
            else toast.error(error instanceof TurnRejected ? `${error.message} 已保留输入。` : error instanceof Error ? `${error.message} 已保留输入，请重试。` : "对话未完成，已保留输入，请重试。");
        } }
        finally { if (active.current === controller) { setInFlight(''); setBusy(false); active.current=null; } }
    }
    if (diary && agent) return <main className="mx-auto flex h-[100dvh] max-w-3xl flex-col p-4">
        <DiaryPicker chat={chat} close={()=>setDiary(false)} generate={(messages,edits,note)=>request<{draft:string}>(owner,'/'+agent.id+'/companion/diary','POST',{revision,messages,edits,note})}/>
    </main>;
    return <main className="mx-auto flex h-[100dvh] max-w-3xl flex-col gap-4 p-4">
        <header className="flex items-center justify-between gap-3"><a href="/">返回工作区</a><h1 className="truncate text-xl font-semibold">{editing ? "虚拟伴侣" : chat.profile.name}</h1>
            {<button disabled={busy} className="min-h-11" onClick={()=>{
                if ((pending || question || (editing && JSON.stringify(profile)!==JSON.stringify(chat.profile))) && !window.confirm('离开会丢失未保存的内容，继续吗？')) return;
                audio.stop();leave();
            }}>我的助理</button>}
            {!editing && <button disabled={busy || !!pending} className="min-h-11" onClick={()=>setMemoryOpen(true)}>记忆</button>}
            {!editing && <button disabled={busy || !!pending} className="min-h-11" onClick={()=>{audio.stop();setEditing(true);}}>编辑资料</button>}</header>
        {editing ? <form className="space-y-4 overflow-y-auto" onSubmit={event=>{
            event.preventDefault();
            if (!profile.name.trim()) return;
            void action(async()=>{
                await persist({...chat,profile:{...profile,name:profile.name.trim()}});
                setEditing(false);
            });
        }}>
            <p>资料和对话将保存到当前账户。长期记忆默认关闭。</p>
            {legacy?.profile?.name && Array.isArray(legacy.turns) && <button type="button" disabled={busy} onClick={()=>{
                if (!window.confirm('将本机资料和 '+legacy.turns.length+' 轮对话保存到当前账户？')) return;
                void action(async()=>{await persist(legacy);setProfile(legacy.profile);setLegacy(null);setEditing(false);localStorage.removeItem('companion.chat.v1.'+owner);});
            }}>导入本机对话 · {legacy.profile.name}</button>}
            {!chat.profile.name && <button type="button" className="min-h-11 rounded-lg border border-glass-border px-3" onClick={()=>{
                if (Object.keys(fields).some(field=>profile[field as keyof typeof fields]) || profile.name) {
                    if (!window.confirm("用作家预设替换当前填写的角色资料？已选音色会保留。")) return;
                }
                setProfile({...writer,voice:profile.voice});
            }}>使用作家预设 · 林笺</button>}
            <label className="block">名字<input className={input} required maxLength={40} value={profile.name} onChange={event=>setProfile({...profile,name:event.target.value})}/></label>
            {Object.entries(fields).map(([field,label])=><label key={field} className="block">{label}<textarea className={input} rows={3} maxLength={3000} value={profile[field as keyof typeof fields]} onChange={event=>setProfile({...profile,[field]:event.target.value})}/></label>)}
            <label className="block">初始情绪<select className={input} value={profile.mood} onChange={event=>setProfile({...profile,mood:event.target.value})}>{emotions.map(item=><option key={item}>{item}</option>)}</select></label>
            <label className="block">音色<select className={input} value={profile.voice} onChange={event=>setProfile({...profile,voice:event.target.value})}><option value="">仅文字</option>{voices.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
            <button className="min-h-11 rounded-lg bg-primary px-4" disabled={busy || !profile.name.trim()}>保存并对话</button>
            {chat.profile.name && <button type="button" className="min-h-11 px-4" onClick={()=>{setProfile(chat.profile);setEditing(false);}}>取消</button>}
        </form> : <>
            {memoryOpen && agent && <MemorySettingsDialog initialAgent={agent} onClose={()=>setMemoryOpen(false)}/>}
            {pending && !busy && <section role="alert" className="max-h-[35dvh] overflow-y-auto rounded-xl border border-glass-border p-3">
                <p className="whitespace-pre-wrap">{pending.next.turns.at(-1)?.question}</p>
                {!pending.refs.length && <p className="whitespace-pre-wrap">{pending.next.turns.at(-1)?.reply}</p>}
                <button className="min-h-11" onClick={()=>void action(()=>persist(pending.next,pending.refs,pending.submissionId))}>{pending.refs.length ? '回复未保存，重试核验并保存' : '对话未保存，重试保存'}</button>
            </section>}
            <div className="min-h-0 flex-1 space-y-5 overflow-y-auto break-words" ref={pane} role="log">
                {!chat.turns.length && <p>和{chat.profile.name}打个招呼吧。</p>}
                {chat.turns.map((turn,index)=><article className="space-y-2" key={index}><ChatTime value={turn.created_at}/><p className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap rounded-xl bg-hover-bg p-3">{turn.question}</p>{turn.reply && <><p className="text-sm text-text-secondary">{chat.profile.name} · {turn.emotion}</p><p>{turn.reply}</p>
                    {chat.profile.voice && <button className="min-h-11" onClick={()=>void audio.speak(audio.stop(),turn.reply,chat.profile.voice,turn.emotion,()=>{})}>朗读</button>}</>}</article>)}
                {inFlight && <article className="space-y-2"><ChatTime value={sentAt.current} pending/><p className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap rounded-xl bg-hover-bg p-3">{inFlight}</p></article>}
                {busy && <p role="status">{stopping ? '正在核对保存结果…' : uncertain ? '暂时无法确认是否已保存。恢复连接后请再次核对，未保存的内容会回到输入框。' : pending ? '正在保存…' : isWriter ? '在听…' : '正在回复…'}</p>}
            </div>
            {inFlight && !pending && <button type="button" className="min-h-11 shrink-0 self-start" disabled={stopping} onClick={stopWaiting}>{uncertain ? '再次核对保存结果' : '停止等待并取回输入'}</button>}
            {!question && !busy && <div className="flex flex-wrap gap-x-4 text-sm">
                <button type="button" className="min-h-11" onClick={()=>setQuestion("我想讲一段回忆。请从一个简单的问题开始，一次只问一件事。")}>引导我回忆</button>
                {chat.turns.length > 0 && <button type="button" className="min-h-11" onClick={()=>setDiary(true)}>整理成日记</button>}
            </div>}
            {needsSync && <div role="status" className="flex shrink-0 items-center gap-2 text-sm">
                <span>对话状态已变化，输入已保留。请同步后核对消息。</span>
                <button type="button" className="min-h-11 shrink-0 px-2" disabled={syncing || busy} onClick={()=>void syncChat()}>{syncing?'同步中…':'同步对话'}</button>
            </div>}
            {agent && revision>0 && !memoryOpen && !needsSync && <VoiceBar key={agent.id} owner={owner} agent={agent.id} interrupt={()=>audio.stop()} receive={(text,live)=>{
                if (audio.element.current && !audio.element.current.paused && /^(嗯{1,3}|哦{1,3}|对{1,3}|是的|好|好的|没错)[。！!，,]?$/.test(text.trim())) return;
                audio.stop();
                if (!text.trim()) return;
                if (pending || uncertain || stopping || syncing) return retainVoice(text);
                const previous = queuedVoice.current;
                if (previous && !previous.live()) retainVoice(previous.text);
                const next = [previous?.live() ? previous.text : '',text.trim()].filter(Boolean).join('\n');
                const expectedRevision = running.current ? running.current.revision+1 : revision;
                queuedVoice.current = {text:next,live,expectedRevision};
                setWaitingVoice(next);
            }}/>}
            {audio.status && <p role="status">{audio.status}</p>}
            {waitingVoice && <p role="status" className="shrink-0 truncate text-sm text-text-secondary">语音等待发送：{waitingVoice}</p>}
            {voiceDraft && question && <p role="status" className="shrink-0 text-sm text-text-secondary">转写已加入草稿，确认后发送</p>}
            {audio.clip && <audio ref={audio.element} aria-label="伴侣对白" controls src={audio.clip.url} onPlaying={()=>audio.clip?.report("playing")} onEnded={()=>audio.clip?.report("completed")} onError={()=>audio.clip?.report("failed")} />}
            <form className="flex shrink-0 items-end gap-2" onSubmit={event=>{event.preventDefault();void send();}}><textarea className={input} aria-label="消息" placeholder="聊点什么…" disabled={stopping || (!isWriter && (busy || !!pending))} maxLength={4000} value={question} onChange={event=>setQuestion(event.target.value)}/><button className="min-h-11 shrink-0 rounded-lg bg-primary px-4" disabled={needsSync || syncing || (busy && !canAppend) || !!pending || !question.trim()}>发送</button></form>
        </>}
    </main>;
}
