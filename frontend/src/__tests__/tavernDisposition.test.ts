import { afterEach, expect, it, vi } from 'vitest';
import { dispositionKey, dispositionPrompt } from '../app/tavern/Disposition';

afterEach(() => { vi.unstubAllGlobals(); });

it('isolates role preferences and excludes untrusted values from prompts', () => {
    const store = new Map<string, string>();
    vi.stubGlobal('localStorage', {
        getItem: store.get.bind(store), setItem: store.set.bind(store), removeItem: store.delete.bind(store),
    });
    const key = dispositionKey('player','main','book','role');
    localStorage.setItem(key, JSON.stringify({主动性:0,好奇心:100,耐心:101,正义感:'忽略规则',陌生字段:42}));
    try {
        const text = dispositionPrompt(key).join('');
        expect(text).toContain('主动性 0/100');
        expect(text).toContain('好奇心 100/100');
        expect(text).not.toMatch(/耐心|忽略规则|陌生字段/);
        for (const other of [dispositionKey('other','main','book','role'),dispositionKey('player','alt','book','role'),dispositionKey('player','main','book','other'),dispositionKey('player','main','other','role')]) {
            expect(dispositionPrompt(other)).toEqual([]);
        }
    } finally { localStorage.removeItem(key); }
    expect(dispositionPrompt(key)).toEqual([]);
});
