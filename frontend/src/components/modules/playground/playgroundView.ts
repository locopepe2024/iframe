import { getApiKeyIdentity } from '@/lib/api';

function viewKey(sessionId?: string) {
  return JSON.stringify(['playground.view.v1', getApiKeyIdentity(), sessionId]);
}

export function lastPlaygroundSession() {
  try { return sessionStorage.getItem(viewKey()); } catch { return null; }
}

export function isAgentSession(sessionId: string | null) {
  if (!sessionId) return false;
  try { return sessionStorage.getItem(viewKey(sessionId)) === 'agent'; } catch { return false; }
}

export function rememberPlaygroundView(sessionId: string, agent: boolean) {
  try {
    sessionStorage.setItem(viewKey(sessionId), agent ? 'agent' : 'media');
    sessionStorage.setItem(viewKey(), sessionId);
  } catch {}
}
