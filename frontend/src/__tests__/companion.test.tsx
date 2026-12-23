// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import Companion from "../app/companion/page";
import { authenticatedFetch } from "@/lib/api";

vi.mock("@/lib/api", () => ({API_URL:"",getApiKeyIdentity:()=>"test",api:{getVoices:async()=>[]},authenticatedFetch:vi.fn(async(url:string,options?:RequestInit)=>({ok:true,json:async()=>url.endsWith('/instances')?(options?.method==='POST'?{id:'writer',name:'小星',enabled:true}:[]):url.endsWith('/recall')?['学校对面的面馆']:url.endsWith('/companion')?{revision:1}:({reply:'{"line":"今晚看星星吧。","emotion":"高兴"}'})}))}));

it('runs casual companions through Core without interview instructions', async()=>{
    render(<Companion/>);
    fireEvent.change(await screen.findByLabelText('名字'),{target:{value:'小星'}});
    fireEvent.click(screen.getByText('保存并对话'));
    const input = await screen.findByLabelText('消息');
    const fetch = vi.mocked(authenticatedFetch).mockClear();
    fetch.mockImplementationOnce(async(_,options)=>receipt(options,'晚上看星星吧。'));
    fireEvent.change(input,{target:{value:'晚上做什么？'}});
    fireEvent.click(screen.getByText('发送'));
    await screen.findByText('晚上看星星吧。');
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toMatchObject({casual:true,expression_context:''});
});

async function writerRoom() {
    sessionStorage.clear();
    render(<Companion/>);
    fireEvent.click(await screen.findByText('使用作家预设 · 林笺'));
    fireEvent.change(screen.getByLabelText('名字'),{target:{value:'小笺'}});
    fireEvent.click(screen.getByText('保存并对话'));
    const input = await screen.findByLabelText('消息') as HTMLTextAreaElement;
    const fetch = vi.mocked(authenticatedFetch).mockClear();
    function send(value:string) {
        fireEvent.change(input,{target:{value}});
        fireEvent.click(screen.getByText('发送'));
    }
    return {fetch,input,send};
}

function receipt(options?:RequestInit, reply='她给了我微信。') {
    const sent = JSON.parse(String(options?.body));
    return Response.json({submission_id:sent.submission_id,revision:sent.revision+1,
        turn:{question:sent.question,reply,emotion:'平静'},narrative:{}});
}

it('renders only the committed writer turn without a second generation or save', async()=>{
    const {fetch,send} = await writerRoom();
    fetch.mockImplementationOnce(async(_,options)=>receipt(options));
    send('整理成日记吧');
    await screen.findByText('她给了我微信。');
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(String(fetch.mock.calls[0][0])).toMatch(/companion\/turn$/);
    expect(String(fetch.mock.calls[0][1]?.body)).toContain('明确拒绝就立刻停问');
});

it('preserves input after evidence rejection', async()=>{
    const {fetch,input,send} = await writerRoom();
    fetch.mockResolvedValueOnce(new Response(null,{status:412}));
    send('还记得吗？');
    await waitFor(()=>expect(input.value).toBe('还记得吗？'));
    expect(fetch).toHaveBeenCalledTimes(1);
});

it('restores both drafts after confirmed cancellation and ignores late replies', async()=>{
    const {fetch,input,send} = await writerRoom();
    let finish!: (response:Response)=>void;
    fetch.mockImplementationOnce(()=>new Promise<Response>(resolve=>{finish=resolve;}));
    fetch.mockResolvedValueOnce(Response.json({cancelled:true}));
    send('第一次见面');
    fireEvent.change(input,{target:{value:'在学校'}});
    fireEvent.click(screen.getByText('停止等待并取回输入'));
    await waitFor(()=>expect(input.value).toBe('第一次见面\n在学校'));
    expect(fetch.mock.calls[1][1]?.body).toBe(fetch.mock.calls[0][1]?.body);
    await act(async()=>finish(receipt(fetch.mock.calls[0][1])));
    expect(screen.queryByText('她给了我微信。')).toBeNull();
});

it('recovers an already committed reply when the response was lost', async()=>{
    const {fetch,input,send} = await writerRoom();
    fetch.mockRejectedValueOnce(new Error('断线')).mockResolvedValueOnce(Response.json({cancelled:false}))
        .mockImplementationOnce(async(_,options)=>receipt(options));
    send('写日记');
    await screen.findByText('她给了我微信。');
    expect(fetch.mock.calls[2][1]?.body).toBe(fetch.mock.calls[0][1]?.body);
    expect(input.value).toBe('');
});

it('cancels the previous turn before submitting a combined story', async()=>{
    const {fetch,send} = await writerRoom();
    fetch.mockImplementationOnce(()=>new Promise<Response>(()=>{})).mockResolvedValueOnce(Response.json({cancelled:true}))
        .mockImplementationOnce(async(_,options)=>receipt(options,'听到了。'));
    send('我去了学校');
    send('见到了她');
    await screen.findByText('听到了。');
    expect(JSON.parse(String(fetch.mock.calls[2][1]?.body)).question).toBe('我去了学校\n见到了她');
});


it('keeps both drafts while offline and retries only the cancellation check', async()=>{
    const {fetch,input,send} = await writerRoom();
    fetch.mockRejectedValueOnce(new Error('断线')).mockRejectedValueOnce(new Error('仍然离线'))
        .mockResolvedValueOnce(Response.json({cancelled:true}));
    send('我问她要微信');
    const retry = await screen.findByText('再次核对保存结果');
    fireEvent.change(input,{target:{value:'她给了'}});
    expect((screen.getByText('发送') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(retry);
    await waitFor(()=>expect(input.value).toBe('我问她要微信\n她给了'));
    expect(fetch.mock.calls.map(([url])=>String(url).split('/').pop())).toEqual(['turn','cancel','cancel']);
    expect(fetch.mock.calls[2][1]?.body).toBe(fetch.mock.calls[0][1]?.body);
});

it('shows pending time and reconciles once on reconnect without resending', async()=>{
    const {fetch,input,send} = await writerRoom();
    fetch.mockRejectedValueOnce(new Error('断线')).mockRejectedValueOnce(new Error('离线'))
        .mockResolvedValueOnce(Response.json({cancelled:true}));
    send('你在干嘛');
    await screen.findByText('再次核对保存结果');
    expect(screen.getByText(/^发送于 /).tagName).toBe('TIME');
    fireEvent(window,new Event('online'));
    await waitFor(()=>expect(input.value).toBe('你在干嘛'));
    expect(fetch.mock.calls.map(([url])=>String(url).split('/').pop())).toEqual(['turn','cancel','cancel']);
});

it.each([410,422,409])('restores rejected input without another request for HTTP %s', async status=>{
    const {fetch,input,send} = await writerRoom();
    fetch.mockResolvedValueOnce(new Response(null,{status}));
    send('请写一篇日记');
    await waitFor(()=>expect(input.value).toBe('请写一篇日记'));
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('再次核对保存结果')).toBeNull();
});


it('keeps a conflicted draft through failed sync and uses the latest revision only on explicit resend', async()=>{
    const {fetch,input,send} = await writerRoom();
    fetch.mockResolvedValueOnce(new Response(null,{status:409}));
    send('刚才的消息');
    const sync = await screen.findByText('同步对话');
    expect((screen.getByText('发送') as HTMLButtonElement).disabled).toBe(true);
    fetch.mockResolvedValueOnce(new Response(null,{status:503}));
    fireEvent.click(sync);
    await screen.findByText('同步对话');
    expect(input.value).toBe('刚才的消息');
    fetch.mockResolvedValueOnce(Response.json({revision:7,profile:{name:'小星',background:'',voice:'',mood:'平静',knowledge:'',personality:''},turns:[{question:'另一条消息',reply:'已经收到',emotion:'平静'}]}));
    fireEvent.click(await screen.findByText('同步对话'));
    await screen.findByText('已经收到');
    expect(input.value).toBe('刚才的消息');
    const submissions = ()=>fetch.mock.calls.filter(([url])=>String(url).endsWith('/companion/turn'));
    expect(submissions()).toHaveLength(1);
    fetch.mockImplementationOnce(async(_,options)=>receipt(options,'重发成功'));
    fireEvent.click(screen.getByText('发送'));
    await screen.findByText('重发成功');
    expect(submissions()).toHaveLength(2);
    expect(JSON.parse(String(submissions()[1][1]?.body)).revision).toBe(7);
});

it('submits only explicitly selected diary material after preview', async()=>{
    const {fetch,send} = await writerRoom();
    fetch.mockImplementationOnce(async(_,options)=>{
        const saved = await receipt(options,'她给了微信吗？').json();
        saved.turn.created_at = '2026-12-20T12:00:00';
        return Response.json(saved);
    });
    send('我问她要微信');
    await screen.findByText('她给了微信吗？');
    fetch.mockImplementationOnce(async(_,options)=>{
        const saved = await receipt(options,'后来聊天了吗？').json();
        saved.turn.created_at = '2026-12-21T12:00:00';
        return Response.json(saved);
    });
    send('给了');
    await screen.findByText('后来聊天了吗？');
    expect(Array.from(screen.getByRole('log').querySelectorAll('time'),node=>node.dateTime)).toEqual(['2026-12-20T12:00:00','2026-12-21T12:00:00']);
    fireEvent.click(screen.getByText('整理成日记'));
    fireEvent.change(screen.getByLabelText('开始日期'),{target:{value:'2026-12-21'}});
    expect(screen.queryByLabelText('我：我问她要微信')).toBeNull();
    fireEvent.click(screen.getByText('全选当前原话'));
    fireEvent.click(screen.getByText('全部日期'));
    expect((screen.getByLabelText('我：给了') as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByLabelText(/关联上一问/));
    fireEvent.click(screen.getByText('梳理素材'));
    expect(screen.queryByText('我：我问她要微信')).toBeNull();
    fireEvent.change(screen.getByLabelText('补充说明'),{target:{value:'日期记不清'}});
    fetch.mockResolvedValueOnce(Response.json({draft:'她给了我微信。'}));
    fireEvent.click(screen.getByText('生成日记'));
    await screen.findByDisplayValue('她给了我微信。');
    expect(JSON.parse(String(fetch.mock.calls.at(-1)?.[1]?.body))).toMatchObject({messages:[2,1],note:'日期记不清'});
});

it('restores text after a confirmed model failure without cancelling or resending', async()=>{
    const {fetch,input,send} = await writerRoom();
    fetch.mockResolvedValueOnce(Response.json({detail:'本轮回复格式无效'},{status:502}));
    send('今天过得怎么样？');
    await waitFor(()=>expect(input.value).toBe('今天过得怎么样？'));
    expect(fetch).toHaveBeenCalledTimes(1);
});
