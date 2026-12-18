import { npcNames, type ScriptNpc } from "./AuthorOpening";
import { storyChoices } from "./storyChoices";
import { readExploration } from "./SceneCard";
import { readEvent, readFeeling, readMotivation } from "./relationship";
import { readStoryObject } from "./StoryObjectCard";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { getAssetUrl } from "@/lib/utils";

export type Speech = import("./scriptLibrary").NpcChange & {speakerId?: string; speaker: string; text: string};

export function builtinVoiceId(binding: string, available: {id: string}[]) {
    const [, model, voice] = binding.split(":");
    if (!model || !voice) return undefined;
    const matches = available.filter(item => item.id.split(":").slice(1).join(":") === `${model}:${voice}`);
    return matches.find(item => item.id === binding)?.id ?? (matches.length === 1 ? matches[0].id : undefined);
}

export function parsePerformance(raw: string, lead = "", roster?: ScriptNpc[], playerChoice?: string) {
    const result = parseDialogue(raw, lead, roster);
    if (playerChoice) {
        const normalize = (line: string) => line.replace(/[\s，。！？；：、“”‘’「」,.!?:;"']/g, "");
        const chosen = normalize(playerChoice);
        const lines = result.speeches?.map(entry => entry.text) ?? result.reply.split(/\r?\n/);
        if (chosen && lines.some((line: string) => {
            const body = line.trim().replace(/^(玩家|你|我)[：:]/, "");
            const dialogue = body.startsWith(lead + "：") || body.startsWith(lead + ":") ? body.slice(lead.length + 1) : body;
            return normalize(dialogue) === chosen;
        })) throw new Error("Player choice echoed");
    }
    return result;
}

export class DialogueError extends Error {
    constructor(readonly category: string) { super('Invalid dialogue'); }
}

function parseTurnObject(source: string) {
    try {
        return JSON.parse(source);
    } catch (error) {
        if (!(error instanceof SyntaxError)) throw error;
        const repaired = source.replace(/"(?:[^"\\]|\\[\s\S])*"|,(?=\s*[}\]])/g, (token, offset) => {
            if (token !== ',') return token.replace(/[\r\n\t]/g, char => JSON.stringify(char).slice(1, -1));
            return /[\[,{]$/.test(source.slice(0, offset).trimEnd()) ? token : '';
        });
        if (repaired === source) throw error;
        return JSON.parse(repaired);
    }
}

function readTurn(raw: string, lead: string, roster?: ScriptNpc[]) {
    const text = raw.replace(/^\s*<think>[\s\S]*?<\/think>\s*/i, '')
        .split(/<\|?channel\|?>|<\|(?:end|start|im_end)\|>|<\/?think>/i, 1)[0].trim()
        .replace(/^```(?:json)?\s*|\s*```$/gi, '').trim()
        .replace(/^玩家情绪[：:][^\r\n：:]{1,16}、情绪强度[：:][^\r\n：:]{1,12}、表达意图[：:][^\r\n：:]{1,24}(?:\r?\n|$)/, '').trim();
    if (!text || /<\||\|>/.test(text)) throw new DialogueError('empty_or_control');
    const start = text.indexOf("{");
    const prefix = (start < 0 ? text : text.slice(0, start).replace(/```(?:json)?\s*$/i, "")).trim();
    const blocks: Record<string, unknown>[] = [];
    if (start >= 0) {
        let depth = 0, quoted = false, offset = start, lastField = -1, arrays = 0;
        for (let index = start; index < text.length; index++) {
            const char = text[index];
            if (!depth && /\s/.test(char)) continue;
            if (!depth && char !== "{") throw new DialogueError('unexpected_suffix');
            if (quoted && char === "\\") { index++; continue; }
            if (char === '"') quoted = !quoted;
            if (quoted) continue;
            if (char === "[") arrays++;
            if (char === "]") arrays--;
            if (depth === 1 && arrays === 0 && char === ",") lastField = index;
            if (char === "{" && depth++ === 0) offset = index;
            if (char === "}" && --depth === 0) blocks.push(parseTurnObject(text.slice(offset, index + 1)));
        }
        if (depth) {
            const boundary = lastField > offset ? lastField : offset;
            const field = text.slice(boundary + 1);
            if (!/^\s*"(?:choices|exploration|storyObject|motivation|feeling|relationship|emotion)"\s*:/.test(field)) {
                throw new Error("Incomplete dialogue");
            }
            if (boundary > offset) blocks.push(parseTurnObject(text.slice(offset, boundary) + "}"));
            else if (!blocks.length) throw new Error("Incomplete dialogue");
        }
    }
    const data = Object.create(null);
    for (const block of blocks) {
        for (const [key,value] of Object.entries(block)) {
            if (key in data && JSON.stringify(data[key]) !== JSON.stringify(value)) throw new DialogueError('conflicting_fields');
            data[key] = value;
        }
    }
    if (!prefix) return data;
    const names = new Set([lead, ...(roster ?? []).flatMap(person => npcNames(person))]);
    const labels = Array.from(prefix.matchAll(/(?:^|\s|[。！？…」”])([^\s：:，。！？、…」”]{1,24})[：:]/g))
        .filter((label, index) => !index || names.has(label[1]) || !/^(注意|提醒|小心|例如|比如|时间|地点|地址|提示|\d{1,2})$/.test(label[1]));
    if (!labels.length) {
        if (blocks.length || /[{}\[\]`]|旁白：/.test(prefix)) throw new DialogueError('unlabelled_prefix');
        return {line:prefix};
    }
    const action = prefix.slice(0, labels[0].index! + labels[0][0].length - labels[0][1].length - 1).trim();
    if (action) {
        if (!/^[^：:「」“”"`{}\[\]<>]{1,160}。$/.test(action) || data.narration) throw new DialogueError('ambiguous_prefix');
        data.narration = action;
    }
    const lines = [];
    for (let index = 0; index < labels.length; index++) {
        const label = labels[index];
        const speaker = label[1];
        const next = labels[index + 1];
        const end = next ? next.index! + next[0].length - next[1].length - 1 : prefix.length;
        const body = prefix.slice(label.index! + label[0].length, end).trim();
        if (!body) throw new DialogueError('empty_line');
        if (speaker === '旁白' || (speaker === lead && /^旁白[：:]/.test(body))) data.narration = body.replace(/^旁白[：:]\s*/, '');
        else if (names.has(speaker)) lines.push({speaker,text:body});
        else throw new DialogueError('unknown_label');
    }
    if (lines.length) {
        if (lines.length > 4 || data.speeches) throw new DialogueError('ambiguous_speeches');
        data.speeches = lines;
        delete data.line;
    }
    return data;
}

function parseDialogue(raw: string, lead: string, roster?: ScriptNpc[]) {
    const data = readTurn(raw, lead, roster);
    const speeches: Speech[] = [];
    if (Array.isArray(data?.speeches)) {
        for (const entry of data.speeches) {
            const speaker = typeof entry?.speaker === "string" ? entry.speaker.trim() : "";
            const text = typeof entry?.text === "string" ? entry.text.trim() : "";
            if (speaker === "旁白") {
                if (text && !data.narration) data.narration = text;
                continue;
            }
            if (speeches.length === 4) break;
            if (lead && roster?.length === 0 && speaker !== lead) throw new DialogueError('unknown_label');
            if (!speaker || speaker.length > 24 || /[：:\r\n]|^(玩家|旁白|用户|我|你)$/.test(speaker) || !text) throw new DialogueError('invalid_speech');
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
        } catch (error) {
            if (active.current !== report) return;
            report("synthesis_failed");
            const message = error instanceof Error ? error.message : "";
            setStatus(message.startsWith("Voice preview failed: 409 ")
                ? message.includes("不可使用此模型") ? "当前账户无法使用此音色的模型，请在语音设置中核对可用音色。" : "请在设置中检查当前语音网关和 API Key。"
                : "对白合成失败，请点击播放重试。");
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
