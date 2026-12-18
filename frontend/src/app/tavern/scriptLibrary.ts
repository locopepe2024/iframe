import { characterState, readEvent, type RelationshipEvent } from "./relationship";

export type ScriptIdentity = {id: string; name: string; aliases: string; persona: string};
export type ScriptNpc = ScriptIdentity & {
    voiceId?: string;
    knowledge: string; present: boolean; location?: string; goal?: string; publicGoal?: boolean;
};

type ScriptScene = {scriptId?: string; npcs?: ScriptNpc[]};

export function scriptLibrary(scenes: ScriptScene[], scriptId: string): ScriptIdentity[] {
    if (!scriptId) return [];
    const identities = new Map<string, ScriptIdentity>();
    for (const scene of scenes) {
        if (scene.scriptId !== scriptId) continue;
        for (const {id, name, aliases, persona} of scene.npcs ?? []) {
            identities.set(id, {id, name:name.trim(), aliases, persona});
        }
    }
    return Array.from(identities.values());
}

export function sceneNpc({id, name, aliases, persona}: ScriptIdentity): ScriptNpc {
    return {id, name, aliases, persona, location:"", goal:"", knowledge:"", present:true};
}

export type NpcChange = {relationship?:RelationshipEvent; promise?:{action:"open"|"done"|"cancel"; text:string}};
export type Encounter = NpcChange & {scriptId:string; openingId:string; speakerId:string; question:string; answer:string};
type EncounterScene = ScriptScene & {id?:string; player:string};
export function carryEncounters(source: EncounterScene, destination: EncounterScene, previous: Encounter[],
    turns: {question:string; speeches?: (NpcChange & {speakerId?:string; text:string})[]}[]): Encounter[] {
    const {id, scriptId} = source;
    if (!id || !scriptId || scriptId !== destination.scriptId || source.player !== destination.player) return [];
    const next = previous.filter(item => item.scriptId === scriptId);
    for (const turn of turns) {
        const scored = new Set<string>();
        for (const speech of turn.speeches ?? []) {
            const speakerId = speech.speakerId;
            if (!speakerId || !source.npcs?.some(person => person.present && person.id === speakerId)) continue;
            const relationship = scored.has(speakerId) ? undefined : readEvent(speech.relationship);
            if (relationship) scored.add(speakerId);
            next.push({relationship,promise:speech.promise,scriptId,openingId:id,speakerId,question:turn.question,answer:speech.text.slice(0,2000)});
        }
    }
    const recent = next.slice(-60);
    const events = next.slice(0,-60).filter(entry => entry.relationship || entry.promise);
    return [...events,...recent].slice(-1000);
}

export function recalledEncounters(scene: EncounterScene, encounters: Encounter[]) {
    return encounters.filter(item => item.scriptId === scene.scriptId && scene.npcs?.some(person =>
        person.present && person.id === item.speakerId)).slice(-6);
}

export function npcStanding(scene: EncounterScene, previous: Encounter[], turns: Parameters<typeof carryEncounters>[3]) {
    const history = carryEncounters(scene,scene,previous,turns);
    return (scene.npcs ?? []).filter(person => person.present).map(person => {
        const own = history.filter(entry => entry.speakerId === person.id);
        const pending = new Set<string>();
        for (const {promise} of own) {
            if (!promise) continue;
            if (promise.action === "open") pending.add(promise.text);
            else pending.delete(promise.text);
        }
        const {trust,affection,guard} = characterState(own,person.name,true);
        return {name:person.name,trust,affection,guard,promises:Array.from(pending)};
    });
}

export function publishedVoice(name: string, voiceId?: string) {
    const voice = voiceId?.trim();
    return voice ? {name, voice_id:voice} : null;
}
