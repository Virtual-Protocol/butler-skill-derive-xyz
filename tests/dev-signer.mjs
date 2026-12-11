// A developer's stand-in for the container's BEVO_SIGNER module, for running the skill with no
// Butler: the vault half only (session.mjs uses nothing else). Never published (the hub ships
// SKILL.md, references/, scripts/) and never for more than a test amount.
//
//   export BEVO_SIGNER="$PWD/tests/dev-signer.mjs"
//   export DEV_SIGNER_VAULT=/some/where/vault.json   # default: .vault.json beside this file (git-ignored)
//   export DEV_VAULT_PENDING=1                       # optional: a vault not yet restored from the phone
//
// Same rules as the vault socket (virtuals-agent docs/skills-contract.md, "The vault"): names
// `<label>.<wallet>`, values of at most 4096 bytes, an etag per item and compare-and-swap saves.

import { createHash, createHmac, randomBytes } from "node:crypto";
import { existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

export const isDev = true;
export const AGENT_KEY_STORE = "vault";
export const VAULT_SIGNS = true;
export const VENUE_KIND = "venue_credentials";

const VALUE_MAX_BYTES = 4096;
const MESSAGE_MAX_BYTES = 1024;
const KEYS_MAX = 4;
const SIGNS_PER_MINUTE = 30;
const LEGACY_KEY_PATHS = ["agent_key.secret", "session.key", "session.pending.key"];
const file = () => process.env.DEV_SIGNER_VAULT || fileURLToPath(new URL("./.vault.json", import.meta.url));

export class VaultError extends Error {
  constructor(code, message) {
    super(message ?? code);
    this.name = "VaultError";
    this.code = code;
  }
}

export function venueCredentialName(label, wallet) {
  if (typeof label !== "string" || !/^[a-z0-9_-]{1,40}$/.test(label) || typeof wallet !== "string") return null;
  const part = /^0x[0-9a-fA-F]{40}$/.test(wallet) ? wallet.toLowerCase() : wallet;
  return /^[A-Za-z0-9]{1,64}$/.test(part) ? `${label}.${part}` : null;
}

const M64 = (1n << 64n) - 1n;
const RC = [
  0x0000000000000001n, 0x0000000000008082n, 0x800000000000808an, 0x8000000080008000n, 0x000000000000808bn,
  0x0000000080000001n, 0x8000000080008081n, 0x8000000000008009n, 0x000000000000008an, 0x0000000000000088n,
  0x0000000080008009n, 0x000000008000000an, 0x000000008000808bn, 0x800000000000008bn, 0x8000000000008089n,
  0x8000000000008003n, 0x8000000000008002n, 0x8000000000000080n, 0x000000000000800an, 0x800000008000000an,
  0x8000000080008081n, 0x8000000000008080n, 0x0000000080000001n, 0x8000000080008008n,
];
const ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]];
const rol = (v, n) => (n ? ((v << BigInt(n)) | (v >> BigInt(64 - n))) & M64 : v);

function keccakF(a) {
  for (const rc of RC) {
    const c = [0, 1, 2, 3, 4].map((x) => a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4]);
    const d = [0, 1, 2, 3, 4].map((x) => c[(x + 4) % 5] ^ rol(c[(x + 1) % 5], 1));
    a = a.map((col, x) => col.map((v) => v ^ d[x]));
    const b = [0, 1, 2, 3, 4].map(() => [0n, 0n, 0n, 0n, 0n]);
    for (let x = 0; x < 5; x += 1) for (let y = 0; y < 5; y += 1) b[y][(2 * x + 3 * y) % 5] = rol(a[x][y], ROT[x][y]);
    a = [0, 1, 2, 3, 4].map((x) => [0, 1, 2, 3, 4].map((y) => b[x][y] ^ (~b[(x + 1) % 5][y] & M64 & b[(x + 2) % 5][y])));
    a[0][0] ^= rc;
  }
  return a;
}

function keccak256(data) {
  const rate = 136;
  const msg = Buffer.alloc(Math.ceil((data.length + 1) / rate) * rate);
  Buffer.from(data).copy(msg);
  msg[data.length] = 1;
  msg[msg.length - 1] |= 0x80;
  let a = [0, 1, 2, 3, 4].map(() => [0n, 0n, 0n, 0n, 0n]);
  for (let off = 0; off < msg.length; off += rate) {
    for (let i = 0; i < rate / 8; i += 1) a[i % 5][Math.floor(i / 5)] ^= msg.readBigUInt64LE(off + 8 * i);
    a = keccakF(a);
  }
  const out = Buffer.alloc(32);
  for (let i = 0; i < 4; i += 1) out.writeBigUInt64LE(a[i % 5][Math.floor(i / 5)], 8 * i);
  return out;
}

const P = 2n ** 256n - 2n ** 32n - 977n;
const N = 0xfffffffffffffffffffffffffffffffebaaedce6af48a03bbfd25e8cd0364141n;
const G = [0x79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798n,
  0x483ada7726a3c4655da4fbfc0e1108a8fd17b448a68554199c47d08ffb10d4b8n];
const mod = (a, m = P) => ((a % m) + m) % m;

function inv(a, m = P) {
  let [r0, r1, s0, s1] = [mod(a, m), m, 1n, 0n];
  while (r1) {
    const q = r0 / r1;
    [r0, r1, s0, s1] = [r1, r0 - q * r1, s1, s0 - q * s1];
  }
  return mod(s0, m);
}

function add(p, q) {
  if (!p) return q;
  if (!q) return p;
  if (p[0] === q[0] && mod(p[1] + q[1]) === 0n) return null;
  const lam = p[0] === q[0] && p[1] === q[1]
    ? mod(3n * p[0] * p[0] * inv(2n * p[1]))
    : mod((q[1] - p[1]) * inv(q[0] - p[0]));
  const x = mod(lam * lam - p[0] - q[0]);
  return [x, mod(lam * (p[0] - x) - p[1])];
}

function mul(k, point = G) {
  let out = null;
  let addend = point;
  while (k > 0n) {
    if (k & 1n) out = add(out, addend);
    addend = add(addend, addend);
    k >>= 1n;
  }
  return out;
}

const word = (n) => Buffer.from(mod(BigInt(n), 2n ** 256n).toString(16).padStart(64, "0"), "hex");

function addressOf(secret) {
  const [x, y] = mul(secret);
  return `0x${keccak256(Buffer.concat([word(x), word(y)])).subarray(12).toString("hex")}`;
}

function nonce(secret, digest) {
  const x = word(secret);
  const h = word(mod(BigInt(`0x${digest.toString("hex")}`), N));
  const mac = (key, ...parts) => createHmac("sha256", key).update(Buffer.concat(parts)).digest();
  let k = Buffer.alloc(32, 0);
  let v = Buffer.alloc(32, 1);
  k = mac(k, v, Buffer.from([0]), x, h);
  v = mac(k, v);
  k = mac(k, v, Buffer.from([1]), x, h);
  v = mac(k, v);
  for (;;) {
    v = mac(k, v);
    const n = BigInt(`0x${v.toString("hex")}`);
    if (n >= 1n && n < N) return n;
    k = mac(k, v, Buffer.from([0]));
    v = mac(k, v);
  }
}

function signDigest(secret, digest) {
  const k = nonce(secret, digest);
  const [rx, ry] = mul(k);
  const r = mod(rx, N);
  let s = mod(inv(k, N) * (BigInt(`0x${digest.toString("hex")}`) + r * secret), N);
  let recid = Number(ry & 1n) | (rx >= N ? 2 : 0);
  if (s > N / 2n) {
    s = N - s;
    recid ^= 1;
  }
  return `0x${word(r).toString("hex")}${word(s).toString("hex")}${(27 + recid).toString(16)}`;
}

function encodeType(primary, types) {
  const deps = new Set();
  const visit = (type) => {
    const base = type.replace(/\[\d*\]$/, "");
    if (!types[base] || deps.has(base)) return;
    deps.add(base);
    for (const field of types[base]) visit(field.type);
  };
  visit(primary);
  deps.delete(primary);
  return [primary, ...[...deps].sort()].map((t) => `${t}(${types[t].map((f) => `${f.type} ${f.name}`).join(",")})`).join("");
}

function hexBytes(value) {
  if (typeof value !== "string" || !/^0x([0-9a-fA-F]{2})*$/.test(value)) throw new VaultError("invalid", "the typed data is not valid");
  return Buffer.from(value.slice(2), "hex");
}

function encodeValue(type, value, types) {
  if (types[type]) return hashStruct(type, value, types);
  const array = type.match(/^(.*)\[(\d*)\]$/);
  if (array) {
    if (!Array.isArray(value)) throw new VaultError("invalid", "the typed data is not valid");
    return keccak256(Buffer.concat(value.map((v) => encodeValue(array[1], v, types))));
  }
  if (type === "string") return keccak256(Buffer.from(String(value), "utf8"));
  if (type === "bytes") return keccak256(hexBytes(value));
  if (type === "bool") return word(value === true || value === "true" ? 1n : 0n);
  if (type === "address") return word(BigInt(hexBytes(value).length === 20 ? value : "x"));
  if (/^u?int\d*$/.test(type)) return word(BigInt(value));
  if (/^bytes\d+$/.test(type)) return Buffer.concat([hexBytes(value), Buffer.alloc(32)]).subarray(0, 32);
  throw new VaultError("invalid", "the typed data is not valid");
}

function hashStruct(type, data, types) {
  if (data === null || typeof data !== "object") throw new VaultError("invalid", "the typed data is not valid");
  const head = keccak256(Buffer.from(encodeType(type, types), "utf8"));
  return keccak256(Buffer.concat([head, ...types[type].map((f) => encodeValue(f.type, data[f.name], types))]));
}

const DOMAIN_FIELDS = [["name", "string"], ["version", "string"], ["chainId", "uint256"],
  ["verifyingContract", "address"], ["salt", "bytes32"]];

function typedDigest(td) {
  const { domain, types, primaryType, message } = td ?? {};
  if (!domain || !types || typeof primaryType !== "string" || !types[primaryType] || !message) {
    throw new VaultError("invalid", "the typed data is not valid");
  }
  const all = { ...types };
  all.EIP712Domain ??= DOMAIN_FIELDS.filter(([n]) => domain[n] !== undefined).map(([name, type]) => ({ name, type }));
  try {
    return keccak256(Buffer.concat([Buffer.from([0x19, 0x01]), hashStruct("EIP712Domain", domain, all),
      hashStruct(primaryType, message, all)]));
  } catch (err) {
    if (err instanceof VaultError) throw err;
    throw new VaultError("invalid", "the typed data is not valid");
  }
}

function messageDigest(text) {
  const data = Buffer.from(text, "utf8");
  return keccak256(Buffer.concat([Buffer.from(`\x19Ethereum Signed Message:\n${data.length}`, "utf8"), data]));
}

const etagOf = (item) => createHash("sha256").update(JSON.stringify([item.label, item.kind, item.value])).digest("hex");

function parseDoc(value) {
  try {
    const doc = JSON.parse(value);
    return doc !== null && typeof doc === "object" && !Array.isArray(doc) ? doc : null;
  } catch {
    return null;
  }
}

function pathOf(doc, path) {
  const parts = path.split(".");
  let at = doc;
  for (const part of parts.slice(0, -1)) {
    if (at === null || typeof at !== "object") return [null, null];
    at = at[part];
  }
  return at !== null && typeof at === "object" ? [at, parts.at(-1)] : [null, null];
}

const hasLegacy = (doc) => LEGACY_KEY_PATHS.some((path) => {
  const [at, leaf] = pathOf(doc, path);
  return at !== null && at[leaf] !== undefined;
});

function liftVenueKeys(item) {
  const doc = parseDoc(item.value);
  if (!doc) return false;
  let changed = false;
  for (const path of LEGACY_KEY_PATHS) {
    const [at, leaf] = pathOf(doc, path);
    if (at === null || typeof at[leaf] !== "string") continue;
    const hex = at[leaf].replace(/^0x/i, "");
    const secret = /^[0-9a-fA-F]{1,64}$/.test(hex) ? BigInt(`0x${hex}`) : 0n;
    if (secret > 0n && secret < N) {
      doc.keys ??= {};
      const address = addressOf(secret);
      doc.keys[address] ??= { scheme: "secp256k1", secret: `0x${word(secret).toString("hex")}`,
        createdAt: new Date().toISOString(), legacy: true };
    }
    delete at[leaf];
    changed = true;
  }
  if (changed) {
    item.value = JSON.stringify(doc);
    item.version = (item.version ?? 0) + 1;
  }
  return changed;
}

function load() {
  const items = existsSync(file()) ? JSON.parse(readFileSync(file(), "utf8")) : {};
  let changed = false;
  for (const item of Object.values(items)) changed = liftVenueKeys(item) || changed;
  if (changed) store(items);
  return items;
}

function store(items) {
  const temp = `${file()}.${process.pid}.tmp`;
  writeFileSync(temp, JSON.stringify(items), { mode: 0o600 });
  renameSync(temp, file());
}

function keysOf(item) {
  const keys = parseDoc(item.value)?.keys;
  return keys !== null && typeof keys === "object" ? keys : {};
}

function project(value) {
  const doc = parseDoc(value);
  if (!doc) return value;
  delete doc.keys;
  for (const path of LEGACY_KEY_PATHS) {
    const [at, leaf] = pathOf(doc, path);
    if (at !== null) delete at[leaf];
  }
  return JSON.stringify(doc);
}

function written(items, name, item) {
  if (Buffer.byteLength(item.value, "utf8") > VALUE_MAX_BYTES) throw new VaultError("invalid", "the value is over 4 KB");
  item.updatedAt = new Date().toISOString();
  item.version = (item.version ?? 0) + 1;
  items[name] = item;
  store(items);
  return item;
}

const missing = () => new VaultError(process.env.DEV_VAULT_PENDING ? "pending" : "not_found", "no such item");

function checkMatch(held, ifMatch) {
  if (ifMatch === null && held) throw new VaultError("conflict", "the item already exists");
  if (typeof ifMatch === "string" && (!held || etagOf(held) !== ifMatch)) throw new VaultError("conflict", "the item changed");
}

export async function getSecret(name) {
  const item = load()[name];
  if (!item) return { status: process.env.DEV_VAULT_PENDING ? "pending" : "not_found" };
  return { status: "ok", value: project(item.value), label: item.label, kind: item.kind, updatedAt: item.updatedAt,
    etag: etagOf(item), keys: Object.keys(keysOf(item)) };
}

export async function saveSecret(name, value, { label = "", kind = "secret", ifMatch } = {}) {
  if (typeof value !== "string" || value === "") throw new VaultError("invalid", "the value is empty");
  const doc = parseDoc(value);
  if (doc && (doc.keys !== undefined || hasLegacy(doc))) throw new VaultError("forbidden", "a value never carries a key");
  const items = load();
  const held = items[name];
  checkMatch(held, ifMatch);
  const keys = held ? keysOf(held) : {};
  let next = value;
  if (Object.keys(keys).length) {
    if (!doc) throw new VaultError("invalid", "this item holds keys, so its value is a JSON object");
    next = JSON.stringify({ ...doc, keys });
  }
  const item = written(items, name, { ...held, label, kind, value: next });
  return { version: item.version, state: "ok", etag: etagOf(item) };
}

export async function deleteSecret(name) {
  const items = load();
  if (!items[name]) throw new VaultError("not_found", "no such item");
  delete items[name];
  store(items);
  return {};
}

export async function keygen(name, { label, kind, ifMatch } = {}) {
  const items = load();
  const held = items[name];
  checkMatch(held, ifMatch);
  const doc = held ? parseDoc(held.value) : {};
  if (!doc) throw new VaultError("invalid", "this item's value is not a JSON object");
  const keys = keysOf(held ?? { value: "{}" });
  if (Object.keys(keys).length >= KEYS_MAX) throw new VaultError("full", "this item holds as many keys as it may");
  const secret = mod(BigInt(`0x${randomBytes(32).toString("hex")}`), N - 1n) + 1n;
  const address = addressOf(secret);
  keys[address] = { scheme: "secp256k1", secret: `0x${word(secret).toString("hex")}`, createdAt: new Date().toISOString() };
  const item = written(items, name, {
    ...held,
    label: label ?? held?.label ?? "",
    kind: kind ?? held?.kind ?? "secret",
    value: JSON.stringify({ ...doc, keys }),
  });
  return { address, version: item.version, state: "ok", etag: etagOf(item) };
}

export async function signWith(name, address, { typedData, message } = {}) {
  const items = load();
  const item = items[name];
  if (!item) throw missing();
  const key = typeof address === "string" ? keysOf(item)[address.toLowerCase()] : undefined;
  if (!key) throw new VaultError("not_found", "no such key");
  if ((typedData === undefined) === (message === undefined)) throw new VaultError("invalid", "sign takes typed data or a message");
  if (message !== undefined && (typeof message !== "string" || Buffer.byteLength(message, "utf8") > MESSAGE_MAX_BYTES)) {
    throw new VaultError("invalid", "a message is text of at most 1 KB");
  }
  const now = Date.now();
  const recent = (item.signs ?? []).filter((at) => now - at < 60_000);
  if (recent.length >= SIGNS_PER_MINUTE) throw new VaultError("rate_limited", "this item signed too often; try again in a minute");
  const digest = typedData !== undefined ? typedDigest(typedData) : messageDigest(message);
  const signature = signDigest(BigInt(key.secret), digest);
  item.signs = [...recent, now];
  store(items);
  return { signature, address: address.toLowerCase() };
}

export async function dropKey(name, address, { ifMatch } = {}) {
  const items = load();
  const held = items[name];
  if (!held) throw missing();
  checkMatch(held, ifMatch);
  const doc = parseDoc(held.value);
  const keys = keysOf(held);
  const at = typeof address === "string" ? address.toLowerCase() : "";
  if (!doc || !keys[at]) throw new VaultError("not_found", "no such key");
  delete keys[at];
  const item = written(items, name, { ...held, value: JSON.stringify({ ...doc, keys }) });
  return { version: item.version, etag: etagOf(item) };
}

export function venueKey(name, address) {
  return {
    address,
    signTypedData: async (typedData) => (await signWith(name, address, { typedData })).signature,
    signMessage: async (message) => (await signWith(name, address, { message })).signature,
  };
}

export async function updateSecret(name, fn, { label, kind, tries = 3 } = {}) {
  for (let attempt = 1; ; attempt += 1) {
    const got = await getSecret(name);
    const prev = got.status === "ok" ? got : null;
    const next = await fn(prev?.value ?? null);
    if (next === undefined) return { status: "unchanged", value: prev?.value ?? null };
    if (next === null) {
      if (prev) await deleteSecret(name);
      return { status: "deleted" };
    }
    try {
      const saved = await saveSecret(name, next, {
        label: label ?? prev?.label ?? "",
        kind: kind ?? prev?.kind ?? "secret",
        ifMatch: prev?.etag ?? null,
      });
      return { status: "saved", ...saved };
    } catch (err) {
      if (!(err instanceof VaultError && err.code === "conflict") || attempt >= tries) throw err;
    }
  }
}
