// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { RoleSettings, dispositionPrompt } from '../app/tavern/Disposition';

it('keeps the selected NPC mood and personality separate from the lead and resets both', () => {
    const roles = [{name:'沈知晚', key:'lead-test'}, {name:'林雁秋', key:'npc-test'}];
    const view = render(<RoleSettings roles={roles} disabled={false} active={() => true} />);
    fireEvent.change(screen.getByLabelText('设置角色'), {target:{value:'npc-test'}});
    const dialog = view.container.querySelector('dialog')!;
    dialog.showModal = vi.fn();
    dialog.close = vi.fn();
    fireEvent.click(screen.getByText('角色设置'));
    fireEvent.change(screen.getByLabelText(/情绪倾向/), {target:{value:'2'}});
    fireEvent.change(screen.getByLabelText(/^好奇心/, {selector:'input'}), {target:{value:'80'}});
    fireEvent.click(screen.getByText('保存设置'));
    expect(dispositionPrompt('lead-test','沈知晚')).toEqual([]);
    expect(dispositionPrompt('npc-test','林雁秋').join('')).toMatch(/林雁秋.*好奇心 80.*高兴/);
    fireEvent.click(screen.getByText('角色设置'));
    fireEvent.click(screen.getByText('全部恢复原设'));
    fireEvent.click(screen.getByText('保存设置'));
    expect(dispositionPrompt('npc-test','林雁秋')).toEqual([]);
    view.unmount();
});
