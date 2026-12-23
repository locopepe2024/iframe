import { afterEach, expect, it, vi } from 'vitest';
import { createVoiceCapture } from '../lib/companionVoiceCapture';

const scope = { sessionId: 'demo', epoch: 1 };
const approve = async () => true;

function setup() {
  const track = { stop: vi.fn(), readyState: 'live', addEventListener: vi.fn() };
  const stream = { getTracks: () => [track], getAudioTracks: () => [track] };
  const getUserMedia = vi.fn(async () => stream);
  const close = vi.fn();
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } });
  vi.stubGlobal('RTCPeerConnection', class { close = close; addTransceiver = vi.fn(); });
  return { capture: createVoiceCapture(), getUserMedia, stream, track, close };
}

afterEach(() => vi.unstubAllGlobals());

it('never requests the microphone after refusal or stale permission', async () => {
  const { capture, getUserMedia } = setup();
  await capture.start(scope, async () => false, () => true, vi.fn());
  await capture.start(scope, approve, () => false, vi.fn());
  expect(getUserMedia).not.toHaveBeenCalled();
});

it('disposes a late permission grant without opening a connection', async () => {
  const { capture, getUserMedia, stream, track } = setup();
  const connect = vi.fn();
  getUserMedia.mockImplementationOnce(async () => { capture.stop(); return stream; });
  expect(await capture.start(scope, approve, () => true, connect)).toBe(false);
  expect(track.stop).toHaveBeenCalledOnce();
  expect(connect).not.toHaveBeenCalled();
});

it('stops capture on failed negotiation and makes hangup idempotent', async () => {
  const { capture, track, close } = setup();
  await expect(capture.start(scope, approve, () => true, async () => {
    throw new Error('offline');
  })).rejects.toThrow('offline');
  capture.stop();
  expect(track.stop).toHaveBeenCalledOnce();
  expect(close).toHaveBeenCalledOnce();
});
