import type { AssetReferenceIndexEntry } from "@/lib/api";

type Profile = {id:string; description?:unknown; profile?:unknown; personality?:unknown; backstory?:unknown; biography?:unknown; speech_style?:unknown; voice_id?:unknown};
export type RoleSource = {id:string; name:string; persona:string; voiceId?:string};

export function projectRoles(project:string, index:AssetReferenceIndexEntry[], characters:Profile[]): RoleSource[] {
    const roles = index.filter(item => item.asset_type === "character" && item.name?.trim());
    return roles.map(item => {
        const matches = characters.filter(person => person.id === item.asset_id);
        const unique = roles.filter(other => other.asset_id === item.asset_id).length === 1;
        const person = unique && matches.length === 1 ? matches[0] : undefined;
        const notes = [person?.profile,person?.description,item.description].filter((value): value is string => typeof value === "string");
        function labeled(pattern: RegExp) {
            for (const note of notes) {
                const match = note.match(pattern);
                if (match?.[1]?.trim()) return match[1].trim();
            }
        }
        const fields = [
            ["性格",person?.personality || labeled(/(?:^|[。；;\n])\s*(?:人物)?性格(?:特点)?[：:\s]*([^。；;\n]+)/)],
            ["人物经历",person?.biography || person?.backstory || labeled(/(?:^|[。；;\n])\s*(?:人物小传|人物经历|身世)[：:]\s*([^。；;\n]+)/)],
            ["说话风格",person?.speech_style || labeled(/(?:^|[。；;\n])\s*(?:语言风格|说话风格|说话方式)[：:]\s*([^。；;\n]+)/)],
        ];
        const persona = fields.flatMap(([label,value]) => typeof value === "string" && value.trim() ? [`${label}：${value.trim().slice(0,300)}`] : []).join("\n");
        return {id:JSON.stringify([project,item.source_scope,item.asset_id,item.source_container_id ?? null]),name:item.name!.trim(),persona,
            voiceId:typeof person?.voice_id === "string" ? person.voice_id.trim() || undefined : undefined};
    });
}
