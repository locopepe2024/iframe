"""Synthetic Chinese speech over Chromium WebRTC and a disposable companion session."""

import asyncio
import base64
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaPlayer
from playwright.async_api import async_playwright

from src.apps.companion_voice_input import receive_voice


async def browser_replay(voice, audio, recognizer):
    from scripts.check_companion_peer import OFFER

    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / 'reply.aiff'
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(args=['--autoplay-policy=no-user-gesture-required'])
            peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            task = None
            player = None
            receipts = []
            try:
                page = await browser.new_page()
                await page.evaluate('window.syntheticSpeech = true')
                offer = await page.evaluate(OFFER)
                await peer.setRemoteDescription(RTCSessionDescription(**offer))
                sender = peer.getSenders()[0]
                peer.getTransceivers()[0].direction = 'sendrecv'
                from aiortc import AudioStreamTrack
                sender.replaceTrack(AudioStreamTrack())
                await peer.setLocalDescription(await peer.createAnswer())
                await page.evaluate('answer => peer.setRemoteDescription(answer)', vars(peer.localDescription))
                await page.wait_for_function("peer.connectionState === 'connected' && window.meter")

                async def deliver(receipt):
                    nonlocal player
                    receipts.append(receipt)
                    await asyncio.to_thread(subprocess.run, ['say', '-v', 'Tingting', '-o', str(output),
                                            receipt['turn']['reply']], check=True, timeout=15)
                    player = MediaPlayer(str(output))
                    sender.replaceTrack(player.audio)

                task = asyncio.create_task(receive_voice(peer.getReceivers()[0].track, voice, deliver))
                await page.evaluate('''data => {
                    const recorder = window.recorder = new MediaRecorder(document.querySelector('audio').srcObject);
                    window.chunks = [];
                    recorder.ondataavailable = event => chunks.push(event.data);
                    recorder.start();
                    const samples = new Int16Array(Uint8Array.from(atob(data), value => value.charCodeAt(0)).buffer);
                    const buffer = context.createBuffer(1, samples.length, 16000);
                    buffer.copyToChannel(Float32Array.from(samples, value => value / 32768), 0);
                    const source = context.createBufferSource();
                    source.buffer = buffer;
                    source.connect(destination);
                    source.start(context.currentTime + 0.3);
                }''', base64.b64encode(audio).decode())
                async with asyncio.timeout(35):
                    while player is None or player.audio.readyState == 'live':
                        if task.done():
                            await task
                            raise RuntimeError('Voice input ended early')
                        await asyncio.sleep(0.1)
                await asyncio.sleep(0.5)
                data = await page.evaluate('''() => new Promise(resolve => {
                    recorder.onstop = () => {
                        const reader = new FileReader();
                        reader.onload = () => resolve(reader.result.split(',')[1]);
                        reader.readAsDataURL(new Blob(chunks));
                    };
                    recorder.stop();
                })''')
                decoded = subprocess.check_output(['ffmpeg', '-loglevel', 'error', '-i', 'pipe:0', '-ar',
                                                   '16000', '-ac', '1', '-f', 's16le', '-'],
                                                  input=base64.b64decode(data), timeout=15)
                stream = recognizer.create_stream()
                stream.accept_waveform(16000, np.frombuffer(decoded, dtype='<i2').astype(np.float32) / 32768)
                recognizer.decode_stream(stream)
                print('Chromium downlink:', stream.result.text)
                assert '微信' in stream.result.text
                receipt, = receipts
                return receipt
            finally:
                voice.close()
                if task:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                if player:
                    player.audio.stop()
                await peer.close()
                await browser.close()
