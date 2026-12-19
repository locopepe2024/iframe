"use client";

import { useEffect, useRef, useState } from "react";
import { API_URL, api, authenticatedFetch, getApiKeyIdentity } from "@/lib/api";
import { toast } from "@/store/toastStore";
import { parsePerformance, useDialogueAudio } from "../tavern/performance";

const initial = {name:"", background:"", knowledge:"", personality:"", mood:"平静", voice:""};
const fields = {background:"背景", knowledge:"知识与经历", personality:"性格与说话方式"};
const emotions = ["平静","高兴","悲伤","愤怒","害怕","厌恶","惊讶"];
type Turn = {question:string; reply:string; emotion:string};
type Chat = {profile:typeof initial; turns:Turn[]};
const input = "block w-full min-h-11 rounded-lg border border-glass-border bg-transparent p-2";

export default function Companion() {
    const [owner,setOwner] = useState("");
    useEffect(() => {
        const refresh = () => setOwner(getApiKeyIdentity() || "");
        refresh();
        window.addEventListener("iframe:workspace-identity-changed",refresh);
        return () => window.removeEventListener("iframe:workspace-identity-changed",refresh);
    },[]);
    return owner ? <ChatRoom key={owner} owner={owner}/> : <p className="p-6">请先在<a href="/" className="underline">工作区</a>登录后使用虚拟伴侣。</p>;
}

function ChatRoom({owner}:{owner:string}) {
    const key = `companion.chat.v1.${owner}`;
    const [chat,setChat] = useState<Chat>(() => {
        try {
            const saved = JSON.parse(localStorage.getItem(key) || "null");
            if (saved?.profile?.name && Array.isArray(saved.turns)) return saved;
        } catch {}
        return {profile:initial,turns:[]};
    });
    const [profile,setProfile] = useState(chat.profile);
    const [editing,setEditing] = useState(!profile.name);
    const [question,setQuestion] = useState("");
    const [busy,setBusy] = useState(false);
    const [voices,setVoices] = useState<Awaited<ReturnType<typeof api.getVoices>>>([]);
    const pane = useRef<HTMLDivElement>(null);
    const audio = useDialogueAudio();
    useEffect(() => {
        let active = true;
        api.getVoices().then(list => { if (active) setVoices(list); }).catch(() => { if(active) toast.error("音色目录暂不可用，可以继续文字对话。"); });
        return () => { active = false; };
    },[]);
    useEffect(() => { if (pane.current) pane.current.scrollTop = pane.current.scrollHeight; },[chat,editing]);
    function persist(next:Chat) {
        if (owner !== getApiKeyIdentity()) return;
        setChat(next);
        try { localStorage.setItem(key,JSON.stringify(next)); }
        catch { toast.error("本机保存失败，请勿关闭当前页面。"); }
    }
    async function send() {
        const text = question.trim();
        if (!text || busy || owner !== getApiKeyIdentity()) return;
        setBusy(true);
        const {voice,...persona} = chat.profile;
        const messages = [
            {role:"system",content:`你是${persona.name}，和用户一对一日常交流。遵循以下人物资料和知识边界：${JSON.stringify(persona)}。自然回应，不替用户发言。只返回一个 JSON 对象，line 为你的对白，emotion 从${emotions.join("、")}中选择。`},
            ...chat.turns.slice(-8).flatMap(turn => [{role:"user",content:turn.question},{role:"assistant",content:turn.reply}]),
            {role:"user",content:text},
        ];
        try {
            const response = await authenticatedFetch(`${API_URL}/agent/tavern/chat`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({messages}),signal:AbortSignal.timeout(90000)});
            if (!response.ok) throw new Error();
            const result = parsePerformance((await response.json()).reply,persona.name);
            if (owner !== getApiKeyIdentity()) return;
            if (result.speeches?.some(speech => speech.speaker !== persona.name)) throw new Error();
            const turn = {question:text,reply:result.speeches?.map(item=>item.text).join("\n") || result.reply,emotion:result.emotion || persona.mood};
            persist({...chat,turns:[...chat.turns,turn]});
            setQuestion("");
        } catch { if (owner === getApiKeyIdentity()) toast.error("对话未完成，已保留输入，请重试。"); }
        finally { setBusy(false); }
    }
    return <main className="mx-auto flex h-[100dvh] max-w-3xl flex-col gap-4 p-4">
        <header className="flex items-center justify-between gap-3"><a href="/">返回工作区</a><h1 className="truncate text-xl font-semibold">{editing ? "虚拟伴侣" : chat.profile.name}</h1>
            {!editing && <button disabled={busy} className="min-h-11" onClick={()=>{audio.stop();setEditing(true);}}>编辑资料</button>}</header>
        {editing ? <form className="space-y-4 overflow-y-auto" onSubmit={event=>{
            event.preventDefault();
            if (!profile.name.trim()) return;
            persist({...chat,profile:{...profile,name:profile.name.trim()}});
            setEditing(false);
        }}>
            <p>资料和对话仅保存在当前账户的这台设备上。</p>
            <label className="block">名字<input className={input} required maxLength={40} value={profile.name} onChange={event=>setProfile({...profile,name:event.target.value})}/></label>
            {Object.entries(fields).map(([field,label])=><label key={field} className="block">{label}<textarea className={input} rows={3} maxLength={3000} value={profile[field as keyof typeof fields]} onChange={event=>setProfile({...profile,[field]:event.target.value})}/></label>)}
            <label className="block">初始情绪<select className={input} value={profile.mood} onChange={event=>setProfile({...profile,mood:event.target.value})}>{emotions.map(item=><option key={item}>{item}</option>)}</select></label>
            <label className="block">音色<select className={input} value={profile.voice} onChange={event=>setProfile({...profile,voice:event.target.value})}><option value="">仅文字</option>{voices.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
            <button className="min-h-11 rounded-lg bg-primary px-4" disabled={!profile.name.trim()}>保存并对话</button>
            {chat.profile.name && <button type="button" className="min-h-11 px-4" onClick={()=>{setProfile(chat.profile);setEditing(false);}}>取消</button>}
        </form> : <>
            <div className="min-h-0 flex-1 space-y-5 overflow-y-auto break-words" ref={pane} role="log">
                {!chat.turns.length && <p>和{chat.profile.name}打个招呼吧。</p>}
                {chat.turns.map((turn,index)=><article className="space-y-2" key={index}><p className="ml-auto w-fit max-w-[85%] rounded-xl bg-hover-bg p-3">{turn.question}</p><p className="text-sm text-text-secondary">{chat.profile.name} · {turn.emotion}</p><p>{turn.reply}</p>
                    {chat.profile.voice && <button className="min-h-11" onClick={()=>void audio.speak(audio.stop(),turn.reply,chat.profile.voice,turn.emotion,()=>{})}>朗读</button>}</article>)}
                {busy && <p>正在回复…</p>}
            </div>
            {audio.status && <p role="status">{audio.status}</p>}
            {audio.clip && <audio ref={audio.element} aria-label="伴侣对白" controls src={audio.clip.url} onPlaying={()=>audio.clip?.report("playing")} onEnded={()=>audio.clip?.report("completed")} onError={()=>audio.clip?.report("failed")} />}
            <form className="flex shrink-0 items-end gap-2" onSubmit={event=>{event.preventDefault();void send();}}><textarea className={input} aria-label="消息" placeholder="聊点什么…" disabled={busy} maxLength={4000} value={question} onChange={event=>setQuestion(event.target.value)}/><button className="min-h-11 shrink-0 rounded-lg bg-primary px-4" disabled={busy || !question.trim()}>发送</button></form>
        </>}
    </main>;
}
