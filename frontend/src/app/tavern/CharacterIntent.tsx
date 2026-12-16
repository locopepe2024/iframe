import { useRef } from 'react';
import type { Motivation } from './relationship';

const labels = { goal: '当前目标', concern: '未解心事', need: '眼下需要' };
const keys = Object.keys(labels) as (keyof Motivation)[];

export function CharacterIntent({ name, value, disabled, onApply }: {
    name: string; value: Motivation; disabled: boolean; onApply: (changes: Motivation) => void;
}) {
    const dialog = useRef<HTMLDialogElement>(null);
    return <div className="min-w-0 text-sm">
        <button type="button" className="min-h-11 text-left text-text-secondary" disabled={disabled}
            onClick={() => dialog.current?.showModal()}>调整{name}的打算</button>
        <dialog ref={dialog} aria-labelledby="intent-title" className="m-auto max-h-[80dvh] w-[min(92vw,26rem)] overflow-y-auto rounded-xl bg-surface p-4 text-inherit backdrop:bg-black/40">
            <h3 id="intent-title" className="break-words text-base font-medium">{name}的打算</h3>
            <p className="my-2 text-text-secondary">只影响本分支后续对话。清空可放下这件事，角色也会随剧情改变主意。</p>
            {keys.map(key => <label key={key} className="my-3 block">{labels[key]}
                <input className="block min-h-11 w-full rounded border border-glass-border bg-transparent px-2 text-base"
                    name={key} defaultValue={value[key] ?? ''} maxLength={64} placeholder="由角色决定"
                    onKeyDown={event => event.stopPropagation()} />
            </label>)}
            <div className="flex justify-end gap-4">
                <button type="button" className="min-h-11 min-w-11" onClick={() => {
                    dialog.current?.querySelectorAll('input').forEach(input => { input.value = input.defaultValue; });
                    dialog.current?.close();
                }}>取消</button>
                <button type="button" disabled={disabled} className="min-h-11" onClick={() => {
                    const changes: Motivation = {};
                    for (const key of keys) {
                        const next = dialog.current!.querySelector<HTMLInputElement>(`input[name="${key}"]`)!.value.trim();
                        if (next !== (value[key] ?? '')) changes[key] = next;
                    }
                    dialog.current?.close();
                    if (Object.keys(changes).length) onApply(changes);
                }}>应用到下一轮</button>
            </div>
        </dialog>
    </div>;
}

export function initiative(turns: {reply:string; narration?:string}[], question:string) {
    const instructions = ['依据性格与未完成目标主动采取一个力所能及的行动，或在询问打算时提出可拒绝的具体建议。日常闲聊不强推事件。呼喊或询问在场人物时本轮给出对方回应或可观察的结果；无人应声不等于无人。不得虚构关键事实、泄露秘密或替玩家选择。'];
    if (/离开|不找了|走吧|算了|不问了/.test(question)) return [...instructions, '先判断玩家是否要结束探索，若是则尊重决定，不强留或追加调查。'];
    if (turns.length >= 2 && turns.slice(-2).every(turn => /没看清|看不真切|未看清|未确认|没瞧见|不清楚|没发现|不能断定|没有发现/.test(`${turn.narration ?? ''}${turn.reply}`))) {
        instructions.push('近期连续没有探索结果。若本轮仍在调查同一件事，依据已知场景给出不同的可验证观察；条件不足则明确结束该项调查，说明限制并提出不同办法。不要重复相同选项。');
    }
    return instructions;
}
