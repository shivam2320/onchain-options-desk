// Exercise the shipped browser script with an injected wallet and local API double.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

function environment({rejectSignature = false, hasWallet = true, backendError = null} = {}) {
  const elements = new Map();
  for (const id of ["connect", "sync", "reconcile", "orders", "refresh", "stop-refresh", "cycles", "interval", "account", "status", "result", "wallet"]) {
    elements.set(id, {
      textContent: "", disabled: false, options: [], handlers: {}, value: "",
      addEventListener(name, fn) { this.handlers[name] = fn; },
      replaceChildren() { this.options = []; this.value = ""; },
      add(option) { this.options.push(option); this.value ||= option.value; },
    });
  }
  elements.get("cycles").value = "1";
  elements.get("interval").value = "60";
  const wallet = "0x" + "1".repeat(40);
  const calls = [], requests = [], listeners = {}, timers = new Map();
  let timerId = 0;
  const ethereum = {
    on(name, fn) { listeners[name] = fn; },
    async request(input) {
      calls.push(input);
      if (input.method === "eth_requestAccounts") {
        listeners.accountsChanged?.([wallet]);
        return [wallet];
      }
      if (input.method === "eth_accounts") return [wallet];
      if (input.method === "personal_sign") {
        if (rejectSignature) throw Object.assign(new Error("SECRET provider details"), {code: 4001});
        return "0x" + "ab".repeat(65);
      }
      throw new Error("unexpected wallet method");
    },
  };
  const context = vm.createContext({
    window: hasWallet ? {ethereum} : {},
    document: {getElementById: id => elements.get(id)},
    location: {hash: "#token=local-test-token"},
    history: {replaceState() {}}, URLSearchParams,
    setTimeout(fn, delay) { const id = ++timerId; timers.set(id, {fn, delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    Option: function (label, value) { this.value = value; },
    fetch: async (url, config) => {
      requests.push({url, config});
      assert.equal(config.headers["X-Wallet-Token"], "local-test-token");
      if (url === "/sync" && backendError) return {ok: false, json: async () => backendError};
      const data = url === "/accounts" ? {wallet, accounts: ["7"]}
        : url === "/challenge" ? {wallet, timestamp: "1797595200000", id: "one-use"}
        : url === "/refresh" ? {snapshot: {artifact_id: "refresh-snapshot", previous_artifact: "older"},
          coverage: {trade: {complete: true}}, artifact_id: "operations"}
        : (url === "/reconcile" || url === "/orders") ? {artifact_id: "activity", coverage: {trade: {complete: true}}}
        : {artifact_id: "saved-evidence", source: "derive-authenticated", previous_artifact: "older"};
      return {ok: true, json: async () => data};
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../options_harness/wallet_ui/app.js"), "utf8"), context);
  return {elements, calls, requests, listeners, wallet, timers};
}

(async () => {
  const e = environment();
  await e.elements.get("connect").handlers.click();
  assert.equal(e.elements.get("account").value, "7");
  assert.equal(e.elements.get("sync").disabled, false);
  await e.elements.get("sync").handlers.click();
  const sign = e.calls.find(c => c.method === "personal_sign");
  assert.equal(sign.params[0], "0x" + Buffer.from("1797595200000").toString("hex"));
  assert.equal(sign.params[1], e.wallet);
  assert.equal(e.requests.filter(r => r.url === "/sync").length, 1);
  assert.match(e.elements.get("result").textContent, /saved-evidence/);
  assert.equal(e.elements.get("reconcile").disabled, false);
  await e.elements.get("reconcile").handlers.click();
  assert.equal(e.requests.filter(r => r.url === "/reconcile").length, 1);
  assert.match(e.elements.get("status").textContent, /Activity evidence saved/);
  await e.elements.get("orders").handlers.click();
  assert.equal(e.requests.filter(r => r.url === "/orders").length, 1);
  assert.match(e.elements.get("status").textContent, /Order evidence saved/);
  await e.elements.get("refresh").handlers.click();
  assert.equal(e.requests.filter(r => r.url === "/refresh").length, 1);
  assert.equal(JSON.parse(e.requests.filter(r => r.url === "/challenge").at(-1).config.body).purpose, "operations");
  assert.match(e.elements.get("status").textContent, /Account refresh saved/);
  assert.equal(e.elements.get("stop-refresh").disabled, true);
  e.elements.get("cycles").value = "2";
  await e.elements.get("refresh").handlers.click();
  assert.equal(e.timers.size, 1);
  assert.equal([...e.timers.values()][0].delay, 60000);
  await e.elements.get("stop-refresh").handlers.click();
  assert.equal(e.timers.size, 0);
  e.listeners.accountsChanged([]);
  assert.equal(e.elements.get("sync").disabled, true);
  assert.equal(e.elements.get("result").textContent, "");

  const declined = environment({rejectSignature: true});
  await declined.elements.get("connect").handlers.click();
  await declined.elements.get("sync").handlers.click();
  assert.equal(declined.requests.filter(r => r.url === "/sync").length, 0);
  assert.equal(declined.elements.get("sync").disabled, false);
  assert.match(declined.elements.get("status").textContent, /declined/);
  assert.doesNotMatch(declined.elements.get("status").textContent, /SECRET/);
  declined.elements.get("cycles").value = "3";
  await declined.elements.get("refresh").handlers.click();
  assert.equal(declined.timers.size, 0);
  assert.equal(declined.requests.filter(r => r.url === "/refresh").length, 0);

  const failed = environment({backendError: {
    code: "VENUE_SCHEMA_MISMATCH", detail: "missing-field:pending_funding", error: "SECRET",
  }});
  await failed.elements.get("connect").handlers.click();
  await failed.elements.get("sync").handlers.click();
  assert.match(failed.elements.get("status").textContent, /VENUE_SCHEMA_MISMATCH missing-field:pending_funding/);
  assert.doesNotMatch(failed.elements.get("status").textContent, /SECRET/);

  const missing = environment({hasWallet: false});
  await missing.elements.get("connect").handlers.click();
  assert.match(missing.elements.get("status").textContent, /wallet extension/);
  assert.equal(missing.elements.get("sync").disabled, true);
  console.log("Wallet UI flow, declined login, account changes, and missing extension passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
