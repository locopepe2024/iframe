"""Local Chromium duplex probe with synthetic audio; no microphone or cloud access."""

import json

from playwright.sync_api import sync_playwright


PROBE = """async () => {
    const context = new AudioContext();
    const peers = [new RTCPeerConnection(), new RTCPeerConnection()];
    const tracks = [];
    const tones = [];
    let diagnostic = {};
    const deadline = performance.now() + 12000;
    async function until(check) {
        while (!await check()) {
            if (performance.now() > deadline) throw Error(JSON.stringify({states: peers.map(peer => peer.iceConnectionState), diagnostic}));
            await new Promise(resolve => setTimeout(resolve, 100));
        }
    }
    async function exchange(sender, receiver, description) {
        await sender.setLocalDescription(description);
        await until(() => sender.iceGatheringState === 'complete');
        await receiver.setRemoteDescription(sender.localDescription);
    }
    try {
        await context.resume();
        for (const [index, peer] of peers.entries()) {
            const tone = context.createOscillator();
            tone.frequency.value = index ? 880 : 440;
            const output = context.createMediaStreamDestination();
            tone.connect(output);
            tone.start();
            tones.push(tone);
            const [track] = output.stream.getAudioTracks();
            tracks.push(track);
            peer.addTrack(track, output.stream);
        }
        const [client, remote] = peers;
        await exchange(client, remote, await client.createOffer());
        await exchange(remote, client, await remote.createAnswer());
        async function monitor(peer, index) {
            const player = document.createElement('audio');
            player.srcObject = new MediaStream([peer.getReceivers()[0].track]);
            player.muted = true;
            document.body.append(player);
            await player.play();
            const source = context.createMediaStreamSource(player.srcObject);
            const analyser = context.createAnalyser();
            source.connect(analyser);
            const silent = context.createGain();
            silent.gain.value = 0;
            analyser.connect(silent).connect(context.destination);
            const bins = new Float32Array(analyser.frequencyBinCount);
            return async expected => {
              await until(async () => {
                const stats = await peer.getStats();
                const audio = [...stats.values()].find(entry =>
                    entry.type === 'inbound-rtp' && entry.kind === 'audio');
                analyser.getFloatFrequencyData(bins);
                const peak = Math.max(...bins);
                const frequency = bins.indexOf(peak) * context.sampleRate / analyser.fftSize;
                diagnostic = {index, frequency, peak, packets: audio?.packetsReceived, time: context.currentTime};
                diagnostic.codec = stats.get(audio?.codecId)?.mimeType;
                return audio?.packetsReceived >= 20 && (expected === 0
                    ? peak < -65 : peak > -55 && Math.abs(frequency - expected) < 30);
              });
              return diagnostic;
            };
        }
        const down = await monitor(client, 0);
        const up = await monitor(remote, 1);
        const downlink = await down(880);
        const uplink = await up(440);
        const cycles = [];
        for (const next of [660, 990]) {
            tracks[1].enabled = false;
            await down(0);
            tones[0].frequency.value = next / 2;
            const duringMute = await up(next / 2);
            tones[1].frequency.value = next;
            tracks[1].enabled = true;
            const resumed = await down(next);
            cycles.push({duringMute, resumed});
        }
        return {downlink, uplink, cycles};
    } finally {
        tracks.forEach(track => track.stop());
        peers.forEach(peer => peer.close());
        await context.close();
    }
}"""


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=[
            '--autoplay-policy=no-user-gesture-required',
            '--use-fake-device-for-media-stream',
            '--allow-loopback-in-peer-connection',
        ])
        try:
            print(json.dumps(browser.new_page().evaluate(PROBE), indent=2))
        finally:
            browser.close()


if __name__ == '__main__':
    main()
