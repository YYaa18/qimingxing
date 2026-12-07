/**
 * Synchronous SHA-256 implementation so `doc_revision` works identically across
 * Python (`brain/wiki/store.py`), Vitest, and `WKWebView` (`file://` origins
 * where `crypto.subtle` is unavailable).
 */

const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,
  0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
  0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
  0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
  0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
  0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
  0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
  0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
  0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

function rotr(x: number, n: number): number {
  return (x >>> n) | (x << (32 - n));
}

export function sha256Hex(input: string): string {
  const bytes = new TextEncoder().encode(input);
  const bitLen = bytes.length * 8;
  const paddedLen = Math.ceil((bytes.length + 9) / 64) * 64;
  const padded = new Uint8Array(paddedLen);
  padded.set(bytes);
  padded[bytes.length] = 0x80;

  const view = new DataView(padded.buffer);
  const highBits = Math.floor(bitLen / 0x100000000);
  const lowBits = bitLen >>> 0;
  view.setUint32(paddedLen - 8, highBits, false);
  view.setUint32(paddedLen - 4, lowBits, false);

  let h0 = 0x6a09e667;
  let h1 = 0xbb67ae85;
  let h2 = 0x3c6ef372;
  let h3 = 0xa54ff53a;
  let h4 = 0x510e527f;
  let h5 = 0x9b05688c;
  let h6 = 0x1f83d9ab;
  let h7 = 0x5be0cd19;

  const w = new Uint32Array(64);
  for (let offset = 0; offset < paddedLen; offset += 64) {
    for (let i = 0; i < 16; i++) {
      w[i] = view.getUint32(offset + i * 4, false);
    }
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }

    let a = h0;
    let b = h1;
    let c = h2;
    let d = h3;
    let e = h4;
    let f = h5;
    let g = h6;
    let h = h7;

    for (let i = 0; i < 64; i++) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + K[i] + w[i]) >>> 0;
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;

      h = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }

    h0 = (h0 + a) >>> 0;
    h1 = (h1 + b) >>> 0;
    h2 = (h2 + c) >>> 0;
    h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0;
    h5 = (h5 + f) >>> 0;
    h6 = (h6 + g) >>> 0;
    h7 = (h7 + h) >>> 0;
  }

  return [h0, h1, h2, h3, h4, h5, h6, h7]
    .map((n) => n.toString(16).padStart(8, "0"))
    .join("");
}

export function normalizeLineEndings(markdown: string): string {
  return (markdown || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
}

/**
 * Matches Python `brain.wiki.store.compute_body_revision`:
 * `sha256(normalize_lf(body).encode("utf-8")).hexdigest()[:12]`
 */
export function computeBodyRevision(body: string): string {
  return sha256Hex(normalizeLineEndings(body)).slice(0, 12);
}

const UNTITLED_LABELS = new Set(["未命名文档", "无标题文档", "untitled"]);
const AUTO_DOC_STEM_RE = /^doc-\d{8}-\d{6}(?:-[0-9a-f]{4,8})?$/i;

function cleanHeadingOrLine(raw: string): string {
  return (raw || "")
    .trim()
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/\[\[([^\]\n]+)\]\]/g, (_m, inner: string) => {
      const parts = inner.split("|");
      return (parts[parts.length - 1] || "").trim();
    })
    .replace(/^[\s>#*\-+•\d.)]+/, "")
    .replace(/[`*_~]+/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Mirrors Python `brain.wiki.store._title` so the Tab, Topbar, and Drive list
 * update instantaneously as the user types, deletes `# 未命名文档`, or inserts AI text.
 */
export function deriveDocumentTitle(markdown: string, fallbackStem = ""): string {
  const normalized = normalizeLineEndings(markdown || "");
  if (normalized.trim()) {
    const headingMatches = Array.from(
      normalized.matchAll(/^#{1,6}\s+(.+?)\s*$/gm)
    ).map((m) => (m[1] || "").trim());

    const meaningfulHeading = headingMatches.find(
      (h) => h && !UNTITLED_LABELS.has(h.toLowerCase())
    );
    if (meaningfulHeading) {
      return cleanHeadingOrLine(meaningfulHeading).slice(0, 120);
    }

    let inFence = false;
    for (const rawLine of normalized.split("\n")) {
      const stripped = rawLine.trim();
      if (!stripped) continue;
      if (stripped.startsWith("```") || stripped.startsWith("~~~")) {
        inFence = !inFence;
        continue;
      }
      if (inFence) continue;
      if (stripped === "---" || stripped === "***" || stripped === "___" || stripped.startsWith("![")) {
        continue;
      }
      if (stripped.startsWith("#")) {
        const cand = cleanHeadingOrLine(stripped);
        if (cand && !UNTITLED_LABELS.has(cand.toLowerCase())) {
          return cand.slice(0, 120);
        }
        continue;
      }
      const cleaned = cleanHeadingOrLine(stripped);
      if (cleaned && !UNTITLED_LABELS.has(cleaned.toLowerCase())) {
        return cleaned.slice(0, 36);
      }
    }

    if (headingMatches.length > 0 && headingMatches[0]) {
      return headingMatches[0].slice(0, 120);
    }
  }

  const cleanFallback = fallbackStem.replace(/\.md$/i, "").trim();
  if (!cleanFallback || AUTO_DOC_STEM_RE.test(cleanFallback)) {
    return "未命名文档";
  }
  return cleanFallback;
}

export function countDocumentStats(plainText: string): { words: number; minutes: number } {
  const text = (plainText || "").trim();
  if (!text) return { words: 0, minutes: 0 };
  const cjkCount = (text.match(/[\u4e00-\u9fff\u3400-\u4dbf]/g) || []).length;
  const nonCjk = text.replace(/[\u4e00-\u9fff\u3400-\u4dbf]/g, " ");
  const latinWords = nonCjk
    .split(/\s+/)
    .filter((tok) => /[a-zA-Z0-9]/.test(tok)).length;
  const words = cjkCount + latinWords;
  const minutes = words === 0 ? 0 : Math.max(1, Math.ceil(words / 320));
  return { words, minutes };
}
