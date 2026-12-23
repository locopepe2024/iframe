import asyncio
import os
import re
from importlib.util import find_spec
from pathlib import Path
from threading import Lock

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .companion_voice_input import receive_voice, sensevoice_input


class Offer(BaseModel):
    epoch: int = Field(gt=0)
    sdp: str = Field(min_length=1, max_length=65536)


def enabled(owner):
    root = os.getenv('IFRAME_SENSEVOICE_DIR')
    if os.getenv('IFRAME_VOICE_TURN_URL') and not all(os.getenv(name) for name in (
            'IFRAME_VOICE_TURN_USER', 'IFRAME_VOICE_TURN_PASSWORD')):
        return False
    return bool(root and owner and owner in os.getenv('IFRAME_VOICE_OWNERS', '').split(',')
                and all((Path(root) / name).is_file() for name in ('model.int8.onnx', 'tokens.txt'))
                and all(find_spec(name) for name in ('aiortc', 'sherpa_onnx', 'webrtcvad', 'numpy')))


class Decoder:
    def __init__(self):
        self.lock = Lock()
        self.model = None

    def load(self):
        with self.lock:
            if self.model is None:
                import sherpa_onnx
                root = Path(os.environ['IFRAME_SENSEVOICE_DIR'])
                self.model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=str(root / 'model.int8.onnx'), tokens=str(root / 'tokens.txt'),
                    language='zh', num_threads=2, use_itn=True, provider='cpu')

    def create_stream(self):
        return self.model.create_stream()

    def decode_stream(self, stream):
        with self.lock:
            self.model.decode_stream(stream)


def register_voice(router, account, connection, voice_state):
    calls = {}
    decoder = Decoder()

    @router.get('/{agent}/companion/voice-capability')
    def capability(agent: str, owner=Depends(account)):
        with connection(owner, agent) as db:
            allowed = enabled(owner)
            status = {'cloud': allowed, **voice_state(db, owner, agent)}
            stun = os.getenv('IFRAME_VOICE_STUN_URL', '')
            if allowed and re.fullmatch(r'stun:[A-Za-z0-9.-]+:[0-9]{1,5}', stun):
                status['stun_url'] = stun
            return status

    @router.post('/{agent}/companion/voice-offer')
    async def offer(agent: str, body: Offer, owner=Depends(account)):
        def permitted():
            with connection(owner, agent) as db:
                return voice_state(db, owner, agent) == {'mode': 'cloud', 'mode_epoch': body.epoch}

        if not enabled(owner) or not await asyncio.to_thread(permitted):
            raise HTTPException(403, '语音授权不可用')
        if body.sdp.count('m=audio ') != 1 or body.sdp.count('m=application ') != 1 or body.sdp.count('m=') != 2:
            raise HTTPException(422, '仅支持一对一语音')
        from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
        key = owner, agent
        previous = calls.get(key)
        if previous and previous.voice_epoch < body.epoch:
            await previous.close()
            if calls.get(key) is previous:
                calls.pop(key)
            if not await asyncio.to_thread(permitted):
                raise HTTPException(403, '语音授权已变化')
        if key in calls or len(calls) >= 4:
            raise HTTPException(409, '请先结束原通话')
        servers = []
        relay = os.getenv('IFRAME_VOICE_TURN_URL')
        if relay:
            servers.append(RTCIceServer(urls=relay, username=os.environ['IFRAME_VOICE_TURN_USER'],
                                        credential=os.environ['IFRAME_VOICE_TURN_PASSWORD']))
        peer = RTCPeerConnection(RTCConfiguration(iceServers=servers))
        peer.voice_epoch = body.epoch
        calls[key] = peer
        channel = asyncio.get_running_loop().create_future()

        @peer.on('datachannel')
        def opened(port):
            if port.label == 'transcript' and not channel.done():
                channel.set_result(port)
            else:
                port.close()

        async def close():
            if calls.get(key) is peer:
                calls.pop(key)
                await peer.close()

        @peer.on('connectionstatechange')
        async def changed():
            if peer.connectionState in ('closed', 'failed'):
                if not channel.done():
                    channel.cancel()
                await close()

        async def run(track):
            async def transcript(*, operation_id, text):
                if await asyncio.to_thread(permitted) and live():
                    return text

            try:
                port = await asyncio.wait_for(channel, 20)
                live = lambda: port.readyState == 'open' and calls.get(key) is peer
                voice = sensevoice_input(recognizer=decoder, authorized=live, submit=transcript)

                async def deliver(text):
                    if live():
                        port.send(text)

                def interrupt():
                    if live() and port.readyState == 'open':
                        port.send(b'\x01')

                task = asyncio.create_task(receive_voice(track, voice, deliver, interrupt))
                try:
                    for tick in range(1800):
                        if not live() or not await asyncio.to_thread(permitted):
                            break
                        if (await asyncio.wait([task], timeout=1))[0]:
                            await task
                            break
                finally:
                    voice.close()
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            except (TimeoutError, HTTPException):
                pass
            finally:
                await close()

        try:
            await asyncio.to_thread(decoder.load)
            try:
                await peer.setRemoteDescription(RTCSessionDescription(sdp=body.sdp, type='offer'))
                transceiver, = peer.getTransceivers()
                if transceiver.kind != 'audio' or transceiver.receiver.track is None:
                    raise ValueError
            except (ValueError, AssertionError, IndexError, KeyError) as error:
                raise HTTPException(422, '语音协商参数无效') from error
            transceiver.direction = 'recvonly'
            await peer.setLocalDescription(await peer.createAnswer())
            if not await asyncio.to_thread(permitted) or calls.get(key) is not peer:
                raise HTTPException(403, '语音授权已变化')
            peer.voice_task = asyncio.create_task(run(transceiver.receiver.track))
            return {'type': 'answer', 'sdp': peer.localDescription.sdp}
        except BaseException:
            await close()
            raise
