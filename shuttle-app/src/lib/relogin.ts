/** Window event asking the page to open "Log in again"; `detail` is the account id. */
export const RELOGIN_EVENT = 'shuttle:relogin';

/** True for a connector error that only a new or confirmed login can fix. */
export function needsLogin(error: string): boolean {
  return /log in again|confirm your login/i.test(error);
}

export function requestRelogin(accountId: string): void {
  window.dispatchEvent(new CustomEvent(RELOGIN_EVENT, { detail: accountId }));
}
