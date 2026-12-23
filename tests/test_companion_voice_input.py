import asyncio
from unittest.mock import AsyncMock, Mock

from src.apps.companion_voice_input import VoiceInput, receive_voice, session_submit


def make_call():
    return VoiceInput(authorized=Mock(return_value=True), speech=lambda pcm, rate: bool(pcm[0]),
                      recognize=Mock(return_value='  昨天我们聊了什么？  '),
                      submit=AsyncMock(return_value='receipt'))


def test_interruption_requires_sustained_voice_and_resets_between_phrases():
    call = make_call()
    signal = Mock()
    for count, expected in [(10, 0), (55, 1), (32, 2)]:
        for sample in [1] * count + [0] * 40:
            result = call.feed(bytes([sample]) * 640, signal)
            if result is not None:
                result.close()
        assert signal.call_count == expected
    call.close()
    for _ in range(40):
        call.feed(bytes([1]) * 640, signal)
    assert signal.call_count == 2


def phrase(call, count=15):
    results = []
    for sample in [1] * count + [0] * 40:
        result = call.feed(bytes([sample]) * 640)
        if result is not None:
            results.append(result)
    return results


def test_one_final_per_phrase_and_no_noise():
    call = make_call()
    assert phrase(call, 0) == phrase(call, 2) == []
    call.recognize.assert_not_called()
    for _ in range(2):
        final, = phrase(call)
        assert asyncio.run(final) == 'receipt'
    assert call.submit.await_count == 2
    assert len({args.kwargs['operation_id'] for args in call.submit.await_args_list}) == 2
    assert call.submit.await_args.kwargs['text'] == '昨天我们聊了什么？'


def test_revoke_during_recognition():
    call = make_call()
    def revoke(audio):
        call.authorized.return_value = False
        return '迟到的识别结果'
    call.recognize.side_effect = revoke
    final, = phrase(call)
    assert asyncio.run(final) is None
    call.submit.assert_not_awaited()


def test_hangup_before_queued_recognition():
    call = make_call()
    final, = phrase(call)
    call.close()
    assert asyncio.run(final) is None
    call.recognize.assert_not_called()


def test_empty_transcript_is_not_a_turn():
    call = make_call()
    call.recognize.return_value = '  '
    final, = phrase(call)
    assert asyncio.run(final) is None
    call.submit.assert_not_awaited()


def test_receipt_without_another_frame():
    import pytest
    pytest.importorskip('aiortc')
    from av import AudioFrame
    from fractions import Fraction

    async def run():
        call = make_call()
        call.speech = lambda pcm, rate: any(pcm)
        track = Mock()
        frames = asyncio.Queue()
        track.recv = frames.get
        for index in range(45):
            frame = AudioFrame(format='s16', layout='stereo', samples=960)
            frame.sample_rate = 48000
            frame.pts = index * 960
            frame.time_base = Fraction(1, 48000)
            frame.planes[0].update(bytes([int(index < 15)]) * 3840)
            frames.put_nowait(frame)
        delivered = []

        async def deliver(receipt):
            delivered.append(receipt)
            call.close()

        await asyncio.wait_for(receive_voice(track, call, deliver), timeout=2)
        assert delivered == ['receipt']
        track.stop.assert_called_once()

    asyncio.run(run())


def test_session_revision_follows_only_matching_receipts():
    import pytest
    execute = AsyncMock(side_effect=[{'submission_id': 'wrong', 'revision': 9},
                                     {'submission_id': 'first', 'revision': 3},
                                     {'submission_id': 'next', 'revision': 4}])
    submit = session_submit(execute, {'revision': 2}, lambda: True)
    with pytest.raises(ValueError):
        asyncio.run(submit(operation_id='first', text='你好'))
    asyncio.run(submit(operation_id='first', text='你好'))
    asyncio.run(submit(operation_id='next', text='继续'))
    assert [call.kwargs['revision'] for call in execute.await_args_list] == [2, 2, 3]
