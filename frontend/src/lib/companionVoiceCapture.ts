export type VoiceScope = { sessionId: string; epoch: number };

export function createVoiceCapture() {
  let revision = 0;
  let stream: MediaStream | undefined;
  let peer: RTCPeerConnection | undefined;

  function stop() {
    revision++;
    const previous = stream;
    stream = undefined;
    const connection = peer;
    peer = undefined;
    previous?.getTracks().forEach(track => track.stop());
    connection?.close();
  }

  async function start(scope: VoiceScope, confirmUpload: () => Promise<boolean>,
                       authorized: (scope: VoiceScope) => boolean,
                       connect: (peer: RTCPeerConnection) => Promise<void>,
                       stunUrl?: string) {
    stop();
    const current = revision;
    const snapshot = { ...scope };
    const valid = () => current === revision && authorized(snapshot);
    if (!await confirmUpload() || !valid()) return false;
    const input = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 }, video: false,
    });
    if (current !== revision) {
      input.getTracks().forEach(track => track.stop());
      return false;
    }
    stream = input;
    try {
      const [microphone] = input.getAudioTracks();
      if (!valid() || !microphone || microphone.readyState !== 'live') {
        stop();
        return false;
      }
      microphone.addEventListener('ended', () => {
        if (revision === current) stop();
      }, { once: true });
      const connection = new RTCPeerConnection({iceServers: stunUrl ? [{urls:stunUrl}] : []});
      peer = connection;
      connection.addTransceiver(microphone, { direction: 'sendrecv', streams: [input] });
      await connect(connection);
      if (valid()) return true;
      if (revision === current) stop();
      return false;
    } catch (error) {
      if (revision === current) stop();
      throw error;
    }
  }

  return { start, stop };
}
