/* Login proofs remain in memory and are sent only to this loopback service. */
const token = new URLSearchParams(location.hash.slice(1)).get("token");
history.replaceState(null, "", "/");
const connectButton = document.getElementById("connect");
const syncButton = document.getElementById("sync");
const reconcileButton = document.getElementById("reconcile");
const ordersButton = document.getElementById("orders");
const refreshButton = document.getElementById("refresh");
const stopButton = document.getElementById("stop-refresh");
let refreshTimer = null;
let refreshRemaining = 0;
function stopRefresh() {
  if (refreshTimer !== null) clearTimeout(refreshTimer);
  refreshTimer = null;
  refreshRemaining = 0;
  stopButton.disabled = true;
}
const accountSelect = document.getElementById("account");
const statusText = document.getElementById("status");
const resultText = document.getElementById("result");
const walletText = document.getElementById("wallet");
let wallet = null;
let generation = 0;
let busy = false;
let snapshotArtifact = null;
let canReconcile = false;
let stage = "connect";
class LocalApiError extends Error {}
const errors = {
  LOGIN_REQUIRED: "The login challenge was already used. Click Approve login & sync again.",
  LOGIN_EXPIRED: "The login expired after 60 seconds. Try again and approve the wallet prompt promptly.",
  LOGIN_INVALID: "The wallet returned an unsupported login signature. Use an Ethereum wallet with personal_sign support.",
  VENUE_REJECTED: "Derive rejected the login or account access.",
  VENUE_HTTP_ERROR: "Derive returned an HTTP error.",
  VENUE_UNREACHABLE: "Could not reach Derive. Check the connection and retry.",
  VENUE_RESPONSE_INVALID: "Derive returned an unreadable response.",
  VENUE_SCHEMA_MISMATCH: "Derive responded, but the harness could not parse its account data.",
  LOCAL_ACCESS_DENIED: "Reopen the full wallet link printed in the terminal.",
  SESSION_BUSY: "Another harness task is using this session database. Wait for it to finish, then retry.",
  STORAGE_FAILED: "The account snapshot could not be saved to the local database.",
  ACCOUNT_READ_FAILED: "The account read failed.",
  REQUEST_FAILED: "The local connection request failed. Reconnect your wallet and retry.",
  ACTIVITY_BASELINE_REQUIRED: "Sync the same account twice, within 31 days, before comparing activity.",
};

function reset() {
  stopRefresh();
  generation++;
  wallet = null;
  walletText.textContent = "";
  accountSelect.replaceChildren();
  accountSelect.disabled = true;
  syncButton.disabled = true;
  reconcileButton.disabled = true;
    ordersButton.disabled = true;
    refreshButton.disabled = true;
  snapshotArtifact = null;
  canReconcile = false;
  resultText.textContent = "";
}
async function api(path, body) {
  stage = path.slice(1);
  const response = await fetch(path, {
    method: "POST", headers: {"Content-Type": "application/json", "X-Wallet-Token": token},
    body: JSON.stringify(body), credentials: "omit", redirect: "error",
  });
  const data = await response.json();
  if (!response.ok) {
    const code = Object.hasOwn(errors, data.code) ? data.code : "REQUEST_FAILED";
    const detail = typeof data.detail === "string"
      && /^(venue-code:-?\d{1,6}|http:\d{3}|missing-field:[a-z_]{1,40})$/.test(data.detail)
      ? ` ${data.detail}` : "";
    throw new LocalApiError(`${errors[code]} [${code}${detail}]`);
  }
  return data;
}
async function run(action) {
  if (busy) return;
  busy = true;
  connectButton.disabled = syncButton.disabled = reconcileButton.disabled = ordersButton.disabled = refreshButton.disabled = accountSelect.disabled = true;
  try { await action(); }
  catch (error) {
    stopRefresh();
    // Wallet errors can contain request data; do not display the provider's raw error.
    const walletErrors = {
      4001: "You declined the wallet request. Click again when ready.",
      4100: "Wallet access is not authorized. Reconnect and allow this site.",
      4200: "This wallet does not support timestamp signing (personal_sign).",
      [-32002]: "A wallet request is already pending. Open your wallet extension to complete it.",
    };
    const message = error instanceof LocalApiError ? error.message
      : walletErrors[error?.code] || "Could not complete this step. Open your wallet extension and check for a pending request.";
    statusText.textContent = `${stage}: ${message}`;
  } finally {
    busy = false;
    connectButton.disabled = !token;
    accountSelect.disabled = !wallet || !accountSelect.options.length;
    syncButton.disabled = accountSelect.disabled;
    reconcileButton.disabled = accountSelect.disabled || !canReconcile;
    ordersButton.disabled = reconcileButton.disabled;
    refreshButton.disabled = accountSelect.disabled;
  }
}
connectButton.addEventListener("click", () => run(async () => {
  reset();
  if (!window.ethereum) {
    statusText.textContent = "Open this link in a browser with an Ethereum wallet extension.";
    return;
  }
  const current = generation;
  statusText.textContent = "Choose your wallet account.";
  stage = "wallet connection";
  const addresses = await window.ethereum.request({method: "eth_requestAccounts"});
  const owner = addresses[0];
  const data = await api("/accounts", {wallet: owner});
  const active = await window.ethereum.request({method: "eth_accounts"});
  if (current !== generation || active[0]?.toLowerCase() !== owner?.toLowerCase()) return;
  wallet = owner;
  walletText.textContent = owner;
  for (const id of data.accounts) accountSelect.add(new Option(id, id));
  statusText.textContent = data.accounts.length
    ? "Select a subaccount, then approve a login to sync."
    : "This wallet has no Derive subaccounts.";
}));
async function approveAndRead(purpose) {
  const operations = purpose === "operations";
  const activity = purpose !== "snapshot" && !operations;
  const current = generation;
  const challenge = await api("/challenge", {
    account: accountSelect.value, purpose,
    ...(activity ? {artifact_id: snapshotArtifact} : {}),
  });
  const addresses = await window.ethereum.request({method: "eth_accounts"});
  if (current !== generation || addresses[0]?.toLowerCase() !== challenge.wallet.toLowerCase()) {
    reset();
    statusText.textContent = "Wallet changed. Reconnect before syncing.";
    return;
  }
  statusText.textContent = "Approve the timestamp login in your wallet (valid for 60 seconds).";
  stage = "wallet signature";
  const message = "0x" + Array.from(challenge.timestamp, c => c.charCodeAt(0).toString(16)).join("");
  const signature = await window.ethereum.request({
    method: "personal_sign", params: [message, challenge.wallet],
  });
  if (current !== generation) return;
  const active = await window.ethereum.request({method: "eth_accounts"});
  if (active[0]?.toLowerCase() !== challenge.wallet.toLowerCase()) { reset(); return; }
  statusText.textContent = purpose === "orders" ? "Reading order lifecycle evidence…"
    : activity ? "Reading bounded activity history…" : "Reading your Derive account…";
  const result = await api(operations ? "/refresh" : purpose === "orders" ? "/orders" : activity ? "/reconcile" : "/sync",
    {id: challenge.id, signature});
  if (current !== generation) return;
  resultText.textContent = JSON.stringify(result, null, 2);
  if (operations) {
    snapshotArtifact = result.snapshot.artifact_id;
    canReconcile = Boolean(result.snapshot.previous_artifact);
    const gaps = Object.values(result.coverage).filter(source => !source.complete).length;
    statusText.textContent = `Account refresh saved. ${gaps} source(s) have coverage gaps; inspect accounting residuals and convention checks.`;
    if (Object.values(result.coverage).some(source =>
      ["LOGIN_EXPIRED", "VENUE_REJECTED", "VENUE_UNREACHABLE", "VENUE_HTTP_ERROR"].includes(source.reason))) stopRefresh();
  } else if (activity) {
    const gaps = Object.values(result.coverage).filter(source => !source.complete).length;
    const label = purpose === "orders" ? "Order" : "Activity";
    statusText.textContent = `${label} evidence saved. ${gaps} source(s) have coverage gaps; inspect the report before drawing conclusions.`;
  } else {
    snapshotArtifact = result.artifact_id;
    canReconcile = Boolean(result.previous_artifact);
    statusText.textContent = canReconcile
      ? "Snapshot saved. You can now approve activity history to compare changes."
      : "First snapshot saved. Sync this account again later to compare changes with activity.";
  }
}
syncButton.addEventListener("click", () => run(() => approveAndRead("snapshot")));
reconcileButton.addEventListener("click", () => run(() => approveAndRead("activity")));
ordersButton.addEventListener("click", () => run(() => approveAndRead("orders")));
refreshButton.addEventListener("click", () => {
  stopRefresh();
  const cycles = Number(document.getElementById("cycles").value);
  const interval = Number(document.getElementById("interval").value);
  if (!Number.isInteger(cycles) || cycles < 1 || cycles > 100 ||
      !Number.isInteger(interval) || interval < 60 || interval > 86400) {
    statusText.textContent = "Choose 1–100 cycles and an interval of 60–86400 seconds.";
    return;
  }
  refreshRemaining = cycles;
  stopButton.disabled = false;
  const current = generation;
  async function cycle() {
    if (current !== generation || !refreshRemaining) return;
    if (busy) { stopRefresh(); return; }
    await run(() => approveAndRead("operations"));
    if (current !== generation || !refreshRemaining) return;
    refreshRemaining--;
    if (refreshRemaining) refreshTimer = setTimeout(cycle, interval * 1000);
    else stopRefresh();
  }
  return cycle();
});
stopButton.addEventListener("click", () => {
  stopRefresh();
  statusText.textContent = "Scheduled refresh stopped. An already-approved read may finish.";
});
accountSelect.addEventListener("change", () => {
  stopRefresh();
  canReconcile = false;
  snapshotArtifact = null;
  reconcileButton.disabled = true;
  ordersButton.disabled = true;
});
window.ethereum?.on?.("accountsChanged", () => {
  if (!wallet) return;
  reset();
  statusText.textContent = "Wallet changed. Reconnect to continue.";
});
if (!token) {
  connectButton.disabled = true;
  statusText.textContent = "Open the complete connection link printed in your terminal.";
}
