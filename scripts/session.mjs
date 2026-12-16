#!/usr/bin/env node
// Derive's trading session key for one wallet, made and kept inside the Butler's private vault
// under the venue credential `derive.<wallet>`: the key Butler signs that wallet's option orders
// with, which the wallet registered once with Derive's option-trading and own-subaccount-transfer
// scopes only (it cannot withdraw). The vault signs with it; no key ever reaches this process or
// derive.py, only its address and its signatures. Run by derive.py only: every answer goes to the
// descriptor derive.py opens for it (--fd), never to stdout, so nothing is printed.
//
//   read    --owner 0x... --fd N                 the session, {} when there is none, the vault's
//                                                `state` (ok, not_found, pending) and `keys`
//   set     --owner 0x... [--duty] --fd N        a JSON patch on stdin; null removes a field
//   keygen  --owner 0x... [--duty] --fd N        a new key in the vault: its `address`
//   sign    --owner 0x... --address 0x... (--typed | --message) --fd N
//                                                typed data or a message on stdin: its `signature`
//   dropkey --owner 0x... --address 0x... --fd N removes that key from the vault
//
// No dependencies: the vault is reached through the container's own module (BEVO_SIGNER).

import { realpathSync, writeSync } from "node:fs";
import { isAbsolute } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const LABEL = "derive";
const DISPLAY = "Derive";
const SESSION_FIELD = "session";
const SESSION_KEYS = new Set(["address", "expirySec", "header", "pending"]);
const ADDRESS_RE = /^0x[0-9a-fA-F]{40}$/;

class Fail extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

function parseItem(value) {
  try {
    const doc = JSON.parse(value);
    return isObject(doc) ? doc : {};
  } catch {
    return {};
  }
}

// A label is shown in lists, so it names the kind of wallet and never an address.
const displayLabel = (duty) => `${DISPLAY} trading key (${duty ? "duty" : "trading"} wallet)`;

async function loadVault() {
  // DERIVE_XYZ_SIGNER is a developer's stand-in (tests/); a Butler sets only BEVO_SIGNER.
  const path = process.env.DERIVE_XYZ_SIGNER || process.env.BEVO_SIGNER;
  if (!path || !isAbsolute(path)) throw new Fail("signer_missing", "this Butler sets no BEVO_SIGNER, so its vault cannot be reached");
  let mod;
  try {
    mod = await import(pathToFileURL(path).href);
  } catch (err) {
    throw new Fail("signer_missing", `BEVO_SIGNER could not be loaded (${err?.code ?? "import failed"})`);
  }
  const usable = mod.VAULT_SIGNS === true && typeof mod.getSecret === "function" &&
    typeof mod.updateSecret === "function" && typeof mod.venueCredentialName === "function" &&
    typeof mod.keygen === "function" && typeof mod.signWith === "function" && typeof mod.dropKey === "function";
  if (!usable) throw new Fail("signer_outdated", "this Butler's image cannot sign with a key kept in its vault; it must be redeployed");
  return mod;
}

// A vault still waiting for the owner's phone answers `pending`: no key here now. A save works in
// that state, and setup then registers a new key.
async function read(vault, name) {
  const got = await vault.getSecret(name);
  const doc = got.status === "ok" ? parseItem(got.value) : {};
  const keys = got.status === "ok" && Array.isArray(got.keys) ? got.keys.filter((k) => ADDRESS_RE.test(k)) : [];
  return { session: isObject(doc[SESSION_FIELD]) ? doc[SESSION_FIELD] : {}, state: got.status, keys };
}

async function set(vault, name, duty, patch) {
  if (!isObject(patch) || Object.keys(patch).some((k) => !SESSION_KEYS.has(k))) {
    throw new Fail("bad_args", "the session patch is an object of known session fields");
  }
  await vault.updateSecret(
    name,
    (prev) => {
      const doc = prev === null ? {} : parseItem(prev);
      const session = { ...(isObject(doc[SESSION_FIELD]) ? doc[SESSION_FIELD] : {}) };
      for (const [k, v] of Object.entries(patch)) {
        if (v === null) delete session[k];
        else session[k] = v;
      }
      return JSON.stringify({ ...doc, [SESSION_FIELD]: session });
    },
    { label: displayLabel(duty), kind: vault.VENUE_KIND ?? "venue_credentials" },
  );
  return {};
}

async function keygen(vault, name, duty) {
  const made = await vault.keygen(name, { label: displayLabel(duty), kind: vault.VENUE_KIND ?? "venue_credentials" });
  if (typeof made?.address !== "string" || !ADDRESS_RE.test(made.address)) throw new Fail("unexpected", "the vault made no key");
  return { address: made.address };
}

async function sign(vault, name, address, form, text) {
  let request;
  if (form === "typed") {
    try {
      request = { typedData: JSON.parse(text) };
    } catch {
      throw new Fail("bad_args", "the typed data is not JSON");
    }
    if (!isObject(request.typedData)) throw new Fail("bad_args", "the typed data is an object");
  } else if (form === "message") {
    request = { message: text };
  } else {
    throw new Fail("bad_args", "sign takes --typed or --message");
  }
  const signed = await vault.signWith(name, address, request);
  if (typeof signed?.signature !== "string") throw new Fail("unexpected", "the vault signed nothing");
  return { signature: signed.signature, address: signed.address ?? address };
}

async function dropkey(vault, name, address) {
  await vault.dropKey(name, address);
  return {};
}

async function stdinText() {
  let text = "";
  process.stdin.setEncoding("utf8");
  for await (const chunk of process.stdin) text += chunk;
  return text;
}

function parseArgs(argv) {
  const args = { cmd: argv[0], owner: null, duty: false, address: null, form: null };
  for (let i = 1; i < argv.length; i += 1) {
    const flag = argv[i];
    if (flag === "--owner") args.owner = argv[++i] ?? null;
    else if (flag === "--address") args.address = argv[++i] ?? null;
    else if (flag === "--duty") args.duty = true;
    else if (flag === "--typed" || flag === "--message") args.form = flag.slice(2);
    else if (flag === "--fd") i += 1;
    else throw new Fail("bad_args", `unknown argument ${flag}`);
  }
  return args;
}

async function run(argv) {
  const args = parseArgs(argv);
  if (typeof args.owner !== "string" || !ADDRESS_RE.test(args.owner)) throw new Fail("bad_args", "--owner is the wallet's 0x address");
  const owner = args.owner.toLowerCase();
  const vault = await loadVault();
  const name = vault.venueCredentialName(LABEL, owner);
  if (!name) throw new Fail("bad_args", "--owner is not a wallet the vault can name");
  if (args.cmd === "read") return read(vault, name);
  if (args.cmd === "keygen") return keygen(vault, name, args.duty);
  if (args.cmd === "sign" || args.cmd === "dropkey") {
    if (typeof args.address !== "string" || !ADDRESS_RE.test(args.address)) throw new Fail("bad_args", "--address is the key's 0x address");
    const address = args.address.toLowerCase();
    if (args.cmd === "dropkey") return dropkey(vault, name, address);
    return sign(vault, name, address, args.form, await stdinText());
  }
  if (args.cmd === "set") {
    let patch;
    try {
      patch = JSON.parse(await stdinText());
    } catch {
      throw new Fail("bad_args", "the session patch is not JSON");
    }
    return set(vault, name, args.duty, patch);
  }
  throw new Fail("bad_args", `unknown command ${args.cmd ?? ""}`.trim());
}

function failure(err) {
  if (err instanceof Fail) return { ok: false, code: err.code, error: err.message };
  // A VaultError carries a code and a message that never holds a value.
  if (err?.name === "VaultError" && typeof err.code === "string") return { ok: false, code: `vault_${err.code}`, error: err.message };
  return { ok: false, code: "unexpected", error: String(err?.message ?? err).slice(0, 200) };
}

function invokedDirectly() {
  try {
    return realpathSync(process.argv[1] ?? "") === realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (invokedDirectly()) {
  const byHand = () => {
    console.error("error: session.mjs is run by derive.py, never by hand; it prints nothing");
    process.exit(2);
  };
  const at = process.argv.indexOf("--fd");
  const fd = at > 0 ? Number(process.argv[at + 1]) : NaN;
  if (!Number.isInteger(fd) || fd < 3) byHand();
  let reply;
  try {
    reply = { ok: true, ...(await run(process.argv.slice(2))) };
  } catch (err) {
    reply = failure(err);
  }
  try {
    writeSync(fd, JSON.stringify(reply));
  } catch {
    byHand();
  }
  process.exit(reply.ok ? 0 : 1);
}
