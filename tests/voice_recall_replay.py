"""Optional macOS integration replay using a synthetic question and a disposable session."""

import asyncio
import subprocess

from src.apps.companion_voice_input import sensevoice_input, session_submit


def replay(client, path, models):
    import sherpa_onnx
    import numpy as np

    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(models / 'model.int8.onnx'), tokens=str(models / 'tokens.txt'),
        language='zh', num_threads=2, use_itn=True, provider='cpu',
    )
    before = client.get(path).json()

    async def execute(**body):
        assert '昨天' in body['question'] and '什么' in body['question']
        response = client.post(path + '/turn', json=body)
        assert response.is_success, response.text
        assert client.post(path + '/turn', json=body).json() == response.json()
        return response.json()

    def authorized():
        return True

    async def run():
        submit = session_submit(execute, {'revision': before['revision'], 'local_timezone': 'UTC'}, authorized)
        voice = sensevoice_input(recognizer=recognizer, authorized=authorized, submit=submit)
        audio = (models / 'recall.pcm').read_bytes() + bytes(32000)
        import os
        if os.getenv('IFRAME_VOICE_BROWSER_REPLAY') == '1':
            from tests.voice_browser_replay import browser_replay
            return await browser_replay(voice, audio, recognizer)
        receipts = []
        try:
            for offset in range(0, len(audio) - 639, 640):
                final = voice.feed(audio[offset:offset + 640])
                if final is not None:
                    receipts.append(await final)
        finally:
            voice.close()
        receipt, = receipts
        return receipt

    receipt = asyncio.run(run())
    saved = client.get(path).json()
    assert saved['revision'] == before['revision'] + 1 == receipt['revision']
    assert len(saved['turns']) == len(before['turns']) + 1
    assert saved['last_submission_id'] == receipt['submission_id']
    reply = saved['turns'][-1]['reply']
    assert reply == receipt['turn']['reply'] and '我问她要微信' in reply
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        output = directory + '/reply.aiff'
        subprocess.run(['say', '-v', 'Tingting', '-o', output, reply], check=True, timeout=20)
        pcm = subprocess.check_output(['ffmpeg', '-loglevel', 'error', '-i', output, '-ar', '16000',
                                       '-ac', '1', '-f', 's16le', '-'], timeout=20)
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768)
    recognizer.decode_stream(stream)
    assert '微信' in stream.result.text, stream.result.text
    print('Voice recall replay verified:', stream.result.text)
