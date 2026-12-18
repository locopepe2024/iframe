import { useRef, useState } from 'react';

const axes = [
    ['主动性', '等对方开口', '主动提出计划'],
    ['好奇心', '点到为止', '追问异常细节'],
    ['正义感', '避免介入', '主动为人解围'],
    ['自主判断', '听取同伴安排', '坚持自己的主张'],
    ['冒险倾向', '先确认安全', '愿意探索未知'],
    ['社交意愿', '少与陌生人交谈', '主动与人攀谈'],
    ['耐心', '尽快换个办法', '愿意反复求证'],
] as const;

const moods = ['随剧情变化', '平静', '高兴', '悲伤', '愤怒', '害怕', '厌恶', '惊讶'];

type Profile = Record<string, number>;

export function dispositionKey(player: string, branch: string, script: string, role: string) {
    return 'tavern.disposition.v1.' + JSON.stringify([player, branch, script, role]);
}

function readProfile(key: string): Profile {
    try {
        const data = JSON.parse(localStorage.getItem(key) ?? '{}');
        const traits = Object.fromEntries(axes.flatMap(([label]) => {
            const value = data?.[label];
            return Number.isInteger(value) && value >= 0 && value <= 100 ? [[label, value]] : [];
        }));
        const mood = data?.mood;
        if (Number.isInteger(mood) && mood > 0 && mood < moods.length) traits.mood = mood;
        return traits;
    } catch { return {}; }
}

export function dispositionPrompt(key: string, name?: string) {
    const profile = readProfile(key);
    const cues = axes.flatMap(([label, low, high]) => {
        const value = profile[label];
        if (value === undefined) return [];
        return [`${label} ${value}/100（0：${low}，100：${high}）`];
    });
    if (profile.mood) cues.push(`情绪倾向：${moods[profile.mood]}，可随剧情自然变化`);
    const subject = name ? `角色${JSON.stringify(name)}` : '主对话角色';
    return cues.length ? [subject + '的长期行为偏好：' + cues.join('；') + '。只影响角色自己的选择与表达，不改变既有事实、关系分数或他人的决定。结合当下心事和情境自然表现，不报数值。'] : [];
}

export function Disposition({ storageKey, name, disabled, active }: {
    storageKey: string; name: string; disabled: boolean; active: () => boolean;
}) {
    const dialog = useRef<HTMLDialogElement>(null);
    const [draft, setDraft] = useState<Profile>({});
    const [status, setStatus] = useState('');
    const [error, setError] = useState('');
    function save() {
        if (!active() || disabled) return;
        try {
            if (Object.keys(draft).length) localStorage.setItem(storageKey, JSON.stringify(draft));
            else localStorage.removeItem(storageKey);
            setStatus(Object.keys(draft).length ? '已保存，下轮生效' : '已恢复角色原设');
            dialog.current?.close();
        } catch { setError('浏览器无法保存，请检查存储空间后重试。'); }
    }
    return <div className="text-sm">
        <button type="button" disabled={disabled} className="min-h-11 text-text-secondary" onClick={() => {
            setDraft(readProfile(storageKey)); setError(''); setStatus(''); dialog.current?.showModal();
        }}>角色设置</button>
        <span role="status" className="ml-2">{status}</span>
        <dialog ref={dialog} aria-labelledby="disposition-title" className="m-auto max-h-[85dvh] w-[min(94vw,28rem)] overflow-y-auto rounded-xl bg-surface px-4 text-inherit backdrop:bg-black/40">
            <h3 id="disposition-title" className="mt-4 break-words text-base font-medium">{name} · 角色设置</h3>
            <p className="my-2 text-text-secondary">仅保存在本浏览器，适用于你的当前剧情分支。未调整的项目沿用角色原设。</p>
            <label className="flex min-h-11 items-center justify-between">情绪倾向
                <select className="min-h-11 rounded border border-glass-border bg-surface px-2" value={draft.mood ?? 0} onChange={event => {
                    const next = {...draft};
                    if (event.target.value === '0') delete next.mood;
                    else next.mood = Number(event.target.value);
                    setDraft(next);
                }}>{moods.map((mood, index) => <option key={mood} value={index}>{mood}</option>)}</select>
            </label>
            <h4 className="my-2 font-medium">长期性格</h4>
            {axes.map(([label, low, high]) => <div key={label} className="border-t border-glass-border py-2">
                <div className="flex items-center justify-between">
                    <label htmlFor={'trait-' + label}>{label} · {draft[label] ?? '原设'}</label>
                    <button type="button" className="min-h-11 min-w-11" disabled={draft[label] === undefined} aria-label={'恢复' + label} onClick={() => {
                        const next = {...draft}; delete next[label]; setDraft(next);
                    }}>恢复</button>
                </div>
                <input id={'trait-' + label} type="range" min={0} max={100} value={draft[label] ?? 50}
                    aria-valuetext={draft[label] === undefined ? '沿用角色原设' : String(draft[label])}
                    className="block h-11 w-full" onChange={event => setDraft({...draft, [label]:event.target.valueAsNumber})} />
                <div className="flex justify-between text-text-secondary"><span>{low}</span><span>{high}</span></div>
            </div>)}
            <div className="sticky bottom-0 bg-surface py-2">
                {error && <p role="alert">{error}</p>}
                <div className="flex justify-between gap-2">
                    <button type="button" className="min-h-11" onClick={() => setDraft({})}>全部恢复原设</button>
                    <button type="button" className="min-h-11 min-w-11" onClick={() => dialog.current?.close()}>取消</button>
                    <button type="button" className="min-h-11 min-w-11" disabled={disabled} onClick={save}>保存设置</button>
                </div>
            </div>
        </dialog>
    </div>;
}

export function RoleSettings({roles, disabled, active}: {
    roles: {name: string; key: string}[]; disabled: boolean; active: () => boolean;
}) {
    const [selected, setSelected] = useState('');
    const role = roles.find(item => item.key === selected) ?? roles[0];
    return <div className="flex shrink-0 flex-wrap items-center gap-2 px-4 text-sm">
        <select aria-label="设置角色" className="min-h-11 max-w-[45%] rounded border border-glass-border bg-surface px-2" disabled={disabled} value={role.key} onChange={event => setSelected(event.target.value)}>
            {roles.map(item => <option key={item.key} value={item.key}>{item.name}</option>)}
        </select>
        <Disposition key={role.key} storageKey={role.key} name={role.name} disabled={disabled} active={active} />
    </div>;
}
