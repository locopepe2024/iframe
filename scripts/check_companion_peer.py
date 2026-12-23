"""Local Chromium to Python WebRTC probe. Requires aiortc, numpy and Playwright Chromium."""

import asyncio
import json
from fractions import Fraction

import numpy as np
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import AudioStreamTrack
from av import AudioFrame
from playwright.async_api import async_playwright


class ReplyTrack(AudioStreamTrack):
    def __init__(self):
        super().__init__()
        self.generation = 0
        self.frequency = 0

    def interrupt(self):
        self.generation += 1
        self.frequency = 0

    def play(self, generation, frequency):
        if generation != self.generation:
            return False
        self.frequency = frequency
        return True

    async def recv(self):
        clock = await super().recv()
        offset = int(clock.pts * clock.time_base * 48000)
        phase = (offset + np.arange(960)) * (2 * np.pi * self.frequency / 48000)
        frame = AudioFrame.from_ndarray((np.sin(phase) * 8000).astype('int16')[None, :], layout='mono')
        frame.sample_rate = 48000
        frame.time_base = Fraction(1, 48000)
        frame.pts = offset
        return frame


async def receive_tone(track, expected):
    consecutive = 0
    while consecutive < 3:
        frame = await track.recv()
        samples = frame.to_ndarray().reshape(-1)[::len(frame.layout.channels)].astype(float)
        peak = np.argmax(abs(np.fft.rfft(samples))) * frame.sample_rate / len(samples)
        valid = abs(peak - expected) < 30 and np.std(samples) > 100
        consecutive = consecutive + 1 if valid else 0
    return float(peak)


OFFER = '''async () => {
    const peer = window.peer = new RTCPeerConnection({iceServers: []});
    const context = window.context = new AudioContext();
    await context.resume();
    const tone = window.tone = context.createOscillator();
    tone.frequency.value = window.syntheticSpeech ? 0 : 450;
    const output = context.createMediaStreamDestination();
    window.destination = output;
    tone.connect(output);
    tone.start();
    peer.addTrack(output.stream.getAudioTracks()[0], output.stream);
    peer.ontrack = ({track}) => {
        const player = document.createElement('audio');
        player.srcObject = new MediaStream([track]);
        player.muted = true;
        document.body.append(player);
        player.play();
        const meter = window.meter = context.createAnalyser();
        meter.smoothingTimeConstant = 0;
        const sink = context.createGain();
        sink.gain.value = 0;
        context.createMediaStreamSource(player.srcObject).connect(meter).connect(sink).connect(context.destination);
    };
    await peer.setLocalDescription(await peer.createOffer());
    while (peer.iceGatheringState !== 'complete') await new Promise(resolve => setTimeout(resolve, 20));
    return peer.localDescription.toJSON();
}'''

LISTEN = '''async expected => {
    let matching = 0;
    const bins = new Float32Array(meter.frequencyBinCount);
    const start = performance.now();
    while (performance.now() - start < 5000) {
        meter.getFloatFrequencyData(bins);
        const peak = Math.max(...bins);
        const hz = bins.indexOf(peak) * context.sampleRate / meter.fftSize;
        const valid = expected ? peak > -55 && Math.abs(hz - expected) < 30 : peak < -60;
        matching = valid ? matching + 1 : 0;
        if (matching >= 4) return expected ? hz : 'silent';
        await new Promise(resolve => setTimeout(resolve, 25));
    }
    throw Error(`No stable downlink for ${expected} Hz`);
}'''


async def probe(page, peer):
    reply = ReplyTrack()
    peer.addTrack(reply)
    offer = await page.evaluate(OFFER)
    await peer.setRemoteDescription(RTCSessionDescription(**offer))
    await peer.setLocalDescription(await peer.createAnswer())
    await page.evaluate('answer => peer.setRemoteDescription(answer)', vars(peer.localDescription))
    incoming = peer.getReceivers()[0].track
    results = []
    for index, frequency in enumerate((450, 350, 550)):
        if index:
            reply.interrupt()
            if reply.play(index - 1, 900):
                raise RuntimeError('Stale reply accepted')
            await page.evaluate(LISTEN, 0)
            await page.evaluate('hz => { tone.frequency.value = hz; }', frequency)
        uplink = await asyncio.wait_for(receive_tone(incoming, frequency), timeout=6)
        reply.play(index, frequency * 2)
        downlink = await page.evaluate(LISTEN, frequency * 2)
        results.append(dict(generation=index, uplink_hz=uplink, downlink_hz=downlink))
    return results


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(args=['--autoplay-policy=no-user-gesture-required'])
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            page = await browser.new_page()
            print(json.dumps(await asyncio.wait_for(probe(page, peer), timeout=32)))
        finally:
            await peer.close()
            await browser.close()


if __name__ == '__main__':
    asyncio.run(main())
