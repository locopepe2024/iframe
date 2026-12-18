import { npcNames, type ScriptNpc } from "./AuthorOpening";
import { storyChoices } from "./storyChoices";
import { readExploration } from "./SceneCard";
import { readEvent, readFeeling, readMotivation } from "./relationship";
import { readStoryObject } from "./StoryObjectCard";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { getAssetUrl } from "@/lib/utils";

export type Speech = import("./scriptLibrary").NpcChange & {speakerId?: string; speaker: string; text: string};

export function parsePerformance(raw: string, lead = "", roster?: ScriptNpc[]) {
    const text = raw.trim().replace(/^```(?:json)?\s*|\s*```$/gi, "").trim();
    if (!/^[{\[]/.test(text)) return {reply:text, emotion:null, leave:false};
    const data = JSON.parse(text);
    const speeches: Speech[] = [];
    if (Array.isArray(data?.speeches)) {
        for (const entry of data.speeches.slice(0, 4)) {
            const speaker = typeof entry?.speaker === "string" ? entry.speaker.trim() : "";
            const text = typeof entry?.text === "string" ? entry.text.trim() : "";
            if (!speaker || speaker.length > 24 || /[：:\r\n]|^(玩家|旁白|用户|我|你)$/.test(speaker) || !text) throw new Error("Invalid dialogue");
            const person = roster?.find(candidate => npcNames(candidate).includes(speaker));
            if (person && !person.present) throw new Error("该人物本场不在场");
            const promise = entry.promise;
            const valid = ["open","done","cancel"].includes(promise?.action) && typeof promise?.text === "string" && promise.text.trim() && promise.text.length <= 160;
            speeches.push(person ? {speaker:person.name.trim(),speakerId:person.id,text,
                relationship:readEvent(entry.relationship),
                ...(valid ? {promise:{action:promise.action,text:promise.text.trim()}} : {}),
            } : {speaker,text});
        }
    }
    const reply = speeches.length ? speeches.map(entry => `${entry.speaker}：${entry.text}`).join("\n") : typeof data?.line === "string" ? data.line.trim() : "";
    if (!reply) throw new Error("Missing dialogue");
    const leadSpoke = !speeches.length || speeches.some(entry => entry.speaker === lead);
    const emotion = ["平静","高兴","悲伤","愤怒","害怕","厌恶","惊讶"].includes(data.emotion) ? data.emotion : null;
    const choices = storyChoices(data.choices);
    const exploration = readExploration(data.exploration);
    const feeling = readFeeling(data.feeling);
    const relationship = readEvent(data.relationship);
    const motivation = readMotivation(data.motivation);
    const storyObject = readStoryObject(data.storyObject);
    const narration = typeof data.narration === "string" ? data.narration.trim() : "";
    return {
        reply, emotion: leadSpoke ? emotion : null, leave: leadSpoke && data.leave === true,
        ...(speeches.length ? {speeches} : {}),
        ...(narration && narration.length <= 96 && narration !== reply ? {narration} : {}),
        ...(leadSpoke && feeling ? {feeling} : {}),
        ...(leadSpoke && relationship ? {relationship} : {}),
        ...(leadSpoke && motivation ? {motivation} : {}),
        ...(exploration ? {exploration} : {}),
        ...(storyObject ? {storyObject} : {}),
        ...(choices ? {choices} : {}),
    };
}

export function dialogueLines(lead:string, voiceId:string | undefined, roster:ScriptNpc[] | undefined, text:string, speeches?:Speech[]) {
    const lines: {text:string; voiceId:string; lead:boolean}[] = [];
    for (const speech of speeches?.length ? speeches : [{speaker:lead, text, speakerId:undefined}]) {
        const main = !speech.speakerId && speech.speaker === lead;
        const person = roster?.find(candidate => candidate.present && (speech.speakerId ? candidate.id === speech.speakerId : candidate.name === speech.speaker));
        const voice = main ? voiceId : person?.voiceId;
        if (voice && speech.text.trim()) lines.push({text:speech.text, voiceId:voice, lead:main});
    }
    return lines;
}

export function useDialogueAudio() {
    const generation = useRef(0);
    const cache = useRef(new Map<string, string>());
    const active = useRef<((status:string)=>void) | null>(null);
    const element = useRef<HTMLAudioElement>(null);
    const [clip, setClip] = useState<{url:string; report:(status:string)=>void} | null>(null);
    const [status, setStatus] = useState("");
    function interrupt() {
        active.current?.("interrupted");
        generation.current++;
        if (element.current && !element.current.paused) element.current.pause();
    }
    useEffect(() => {
        const onHide = () => stop();
        window.addEventListener("pagehide", onHide);
        return () => { window.removeEventListener("pagehide", onHide); interrupt(); };
    }, []);
    function stop() {
        interrupt();
        setClip(null);
        setStatus("");
        return generation.current;
    }
    async function speak(id:number, text:string, voice_id:string, emotion:string | null, log:(state:string)=>void) {
        if (id !== generation.current) return log("interrupted");
        const instructions = emotion || "平静";
        const key = JSON.stringify([voice_id, text, instructions]);
        function report(state:string) {
            if (active.current !== report) return;
            if (["completed","failed","interrupted","synthesis_failed"].includes(state)) active.current = null;
            log(state);
            if (state === "playing") setStatus("");
            if (state === "blocked") setStatus("请点播放收听对白。");
            if (state === "failed") { cache.current.delete(key); setStatus("音频播放失败，请重新播放。"); }
        }
        active.current = report;
        report("synthesizing");
        setStatus("正在合成对白…");
        try {
            const cached = cache.current.get(key);
            const url = cached || (await api.previewVoice({text, voice_id, instructions})).url;
            if (active.current !== report) return;
            if (!url) throw new Error("Missing audio");
            if (!cached) {
                if (cache.current.size >= 30) cache.current.delete(Array.from(cache.current.keys())[0]);
                cache.current.set(key, url);
            }
            setClip({url:getAssetUrl(url), report});
            setStatus("");
            report("ready");
        } catch {
            if (active.current !== report) return;
            report("synthesis_failed");
            setStatus("对白朗读暂时不可用。");
        }
    }
    useEffect(() => {
        const audio = element.current;
        if (!audio || !clip || active.current !== clip.report) return;
        audio.play()?.catch(error => clip.report(error.name === "NotAllowedError" ? "blocked" : "failed"));
    }, [clip]);
    function clearAudio() {
        cache.current.clear();
        stop();
    }
    return {stop, clearAudio, speak, clip, element, status};
}
