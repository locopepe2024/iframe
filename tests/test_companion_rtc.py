import asyncio
import base64
import os
from contextlib import nullcontext
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.apps.companion_rtc import register_voice


@pytest.mark.skipif(not os.getenv('IFRAME_VOICE_REPLAY_DIR'), reason='requires local SenseVoice and Chromium')
def test_cloud_offer(monkeypatch):
    from playwright.async_api import async_playwright
    from scripts.check_companion_peer import OFFER

    root = Path(os.environ['IFRAME_VOICE_REPLAY_DIR'])
    monkeypatch.setenv('IFRAME_VOICE_OWNERS', 'demo')
    monkeypatch.setenv('IFRAME_VOICE_STUN_URL', 'stun:relay.example.org:3478')
    monkeypatch.setenv('IFRAME_SENSEVOICE_DIR', str(root))
    app = FastAPI()
    state = {'mode': 'cloud', 'mode_epoch': 1}
    register_voice(app, lambda: 'demo', lambda *_: nullcontext(), lambda *_: state)

    async def replay(client):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(args=['--autoplay-policy=no-user-gesture-required'])
            try:
                page = await browser.new_page()
                await page.evaluate('window.syntheticSpeech = true')
                offer = await page.evaluate(OFFER.replace('await peer.setLocalDescription', '''
                    window.port = peer.createDataChannel('transcript');
                    port.binaryType = 'arraybuffer';
                    port.onmessage = event => {
                        if (typeof event.data === 'string') {
                            window.interruptedBeforeText = window.interrupted === true;
                            window.result = event.data;
                        } else if (event.data.byteLength === 1 && new Uint8Array(event.data)[0] === 1) {
                            window.interrupted = true;
                        }
                    };
                    await peer.setLocalDescription'''))
                url = '/demo/companion/voice-offer'
                body = {'sdp': offer['sdp'], 'epoch': 1}
                assert client.post(url, json={**body, 'epoch': 2}).status_code == 403
                answer = client.post(url, json=body)
                assert answer.status_code == 200, answer.status_code
                await page.evaluate('answer => peer.setRemoteDescription(answer)', answer.json())
                await page.wait_for_function("port.readyState === 'open'", timeout=12000)
                await page.evaluate('''data => {
                    const samples = new Int16Array(Uint8Array.from(atob(data), value => value.charCodeAt(0)).buffer);
                    const buffer = context.createBuffer(1, samples.length, 16000);
                    buffer.copyToChannel(Float32Array.from(samples, value => value / 32768), 0);
                    const source = context.createBufferSource();
                    source.buffer = buffer;
                    source.connect(destination);
                    source.start(context.currentTime + 0.3);
                }''', base64.b64encode((root / 'recall.pcm').read_bytes()).decode())
                await page.wait_for_function('window.result', timeout=15000)
                assert '昨天' in await page.evaluate('result')
                assert await page.evaluate('window.interruptedBeforeText')
                assert client.post(url, json=body).status_code == 409
                state.update(mode_epoch=2)
                assert client.post(url, json={**body, 'epoch': 2}).status_code == 200
                await page.wait_for_function("port.readyState === 'closed'", timeout=5000)
                state.update(mode='text', mode_epoch=3)
                assert client.post(url, json={**body, 'epoch': 2}).status_code == 403
            finally:
                await browser.close()

    with TestClient(app) as client:
        capability = client.get('/demo/companion/voice-capability').json()
        assert capability == {'cloud': True, 'stun_url': 'stun:relay.example.org:3478', **state}
        asyncio.run(replay(client))
