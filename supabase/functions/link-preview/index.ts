// Corkboard: Supabase Edge Function "link-preview".
//
// POST { url }                -> { url, title, desc, site, img, icon }
// POST { url, mode: "image" } -> { img }
//
// Fetches a web page's title, description and preview picture (or a plain image),
// and saves pictures into the signed-in person's own folder of the private
// "corkboard" storage bucket. img and icon come back as "sb:<path>" references
// that the page turns into signed links.
//
// Deploy: Supabase dashboard > Edge Functions > Deploy a new function > Via Editor,
// name it link-preview, paste this file, Deploy function. (See README.md.)

import { createClient } from "npm:@supabase/supabase-js@2.119.2";

const BUCKET = "corkboard";
const BROWSER_UA =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
// Many sites only hand their preview tags to link-unfurling bots.
const BOT_UA = "facebookexternalhit/1.1 (compatible; Corkboard link preview)";
const EXT: Record<string, string> = {
  "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp",
  "image/svg+xml": "svg", "image/x-icon": "ico", "image/vnd.microsoft.icon": "ico",
  "image/avif": "avif", "image/bmp": "bmp",
};
// Titles of bot checks and error pages some sites send instead of the article.
const BLOCK_PAGE = /^(just a moment|attention required|access denied|are you a robot|verifying you are human|security check|captcha|403 forbidden|404 not found|page not found)\b/i;
const YOUTUBE = /(?:youtube\.com\/(?:watch\?(?:.*&)?v=|shorts\/|embed\/|live\/)|youtu\.be\/)([\w-]{11})/;

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { ...cors, "Content-Type": "application/json" } });

function publicKey(): string {
  const legacy = Deno.env.get("SUPABASE_ANON_KEY");
  if (legacy) return legacy;
  try {
    return JSON.parse(Deno.env.get("SUPABASE_PUBLISHABLE_KEYS") ?? "{}").default ?? "";
  } catch {
    return "";
  }
}

type Store = (bytes: Uint8Array, type: string) => Promise<string>;

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  if (req.method !== "POST") return json({ error: "use POST" }, 405);

  const auth = req.headers.get("Authorization") ?? "";
  const jwt = auth.replace(/^Bearer\s+/i, "");
  const sb = createClient(Deno.env.get("SUPABASE_URL") ?? "", publicKey(), {
    global: { headers: { Authorization: auth } },
    auth: { persistSession: false, autoRefreshToken: false },
  });
  const { data: who } = await sb.auth.getUser(jwt);
  const user = who?.user;
  if (!user) return json({ error: "signin" }, 401);

  let body: { url?: string; mode?: string };
  try {
    body = await req.json();
  } catch {
    return json({ error: "bad request" }, 400);
  }
  let url = String(body?.url ?? "").trim();
  if (url.length > 2000) return json({ error: "That link is too long." }, 400);
  if (!/^https?:\/\//i.test(url)) url = "https://" + url;
  try {
    await assertPublic(url);
  } catch (e) {
    return json({ error: e instanceof TypeError ? "That doesn't look like a link." : String((e as Error).message) }, 400);
  }

  const store: Store = async (bytes, type) => {
    const path = `${user.id}/links/${crypto.randomUUID()}.${EXT[type]}`;
    const { error } = await sb.storage.from(BUCKET).upload(path, bytes, { contentType: type, cacheControl: "31536000" });
    if (error) throw error;
    return "sb:" + path;
  };

  if (body.mode === "image") {
    try {
      return json({ img: await grabImage(url, store) });
    } catch (e) {
      return json({ error: String((e as Error)?.message ?? e).slice(0, 200) }, 400);
    }
  }
  return json(await preview(url, store));
});

// ---------- fetching ----------

// This function fetches whatever address a signed-in person gives it, so keep it pointed at the
// public web: no localhost, no private or link-local networks, no odd ports' worth of internal names.
function privateIp(ip: string): boolean {
  const v4 = ip.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])];
    return a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b <= 127) ||
      (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 198 && (b === 18 || b === 19));
  }
  const v6 = ip.toLowerCase().replace(/^\[|\]$/g, "");
  if (!v6.includes(":")) return false;
  const mapped = v6.match(/^::ffff:(\d+\.\d+\.\d+\.\d+)$/);
  if (mapped) return privateIp(mapped[1]);
  return v6 === "::" || v6 === "::1" || /^f[cd]/.test(v6) || /^fe[89ab]/.test(v6) || v6.startsWith("::ffff:") || v6.startsWith("64:ff9b:");
}
async function assertPublic(raw: string): Promise<URL> {
  const u = new URL(raw);
  if (u.protocol !== "http:" && u.protocol !== "https:") throw new Error("Only http and https links can be fetched.");
  const h = u.hostname.toLowerCase().replace(/\.$/, "");
  const bare = h.replace(/^\[|\]$/g, "");
  const isIp = /^[\d.]+$/.test(bare) || bare.includes(":");
  if (h === "localhost" || /\.(localhost|local|internal|lan|home|corp)$/.test(h) || (!isIp && !h.includes(".")) || (isIp && privateIp(bare))) {
    throw new Error("That address isn't on the public web.");
  }
  if (!isIp) {
    for (const kind of ["A", "AAAA"] as const) {
      let ips: string[] = [];
      try { ips = await Deno.resolveDns(h, kind); } catch { /* no record of this kind, or DNS not available here */ }
      if (ips.some(privateIp)) throw new Error("That address isn't on the public web.");
    }
  }
  return u;
}

// Follows redirects by hand so every hop gets the same check.
async function get(url: string, ua: string, accept: string, referer?: string): Promise<Response> {
  const headers: Record<string, string> = { "User-Agent": ua, Accept: accept, "Accept-Language": "en-US,en;q=0.9" };
  if (referer) headers.Referer = referer;
  const signal = AbortSignal.timeout(10_000);
  let next = url;
  for (let hop = 0; hop < 6; hop++) {
    const u = await assertPublic(next);
    const res = await fetch(u, { headers, redirect: "manual", signal });
    const loc = res.status >= 300 && res.status < 400 ? res.headers.get("location") : null;
    if (!loc) {
      // res.url is empty or the last hop on a manual fetch; callers resolve relative links against it
      Object.defineProperty(res, "url", { value: u.href });
      return res;
    }
    await res.body?.cancel();
    next = new URL(loc, u).href;
  }
  throw new Error("Too many redirects.");
}

async function readUpTo(res: Response, max: number, truncate: boolean): Promise<Uint8Array> {
  const reader = res.body?.getReader();
  if (!reader) return new Uint8Array();
  const chunks: Uint8Array[] = [];
  let n = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    n += value.length;
    chunks.push(value);
    if (n > max) {
      await reader.cancel();
      if (!truncate) throw new Error("That image is too large.");
      break;
    }
  }
  const out = new Uint8Array(Math.min(n, max));
  let o = 0;
  for (const c of chunks) {
    const part = c.subarray(0, Math.min(c.length, out.length - o));
    out.set(part, o);
    o += part.length;
    if (o >= out.length) break;
  }
  return out;
}

function sniff(b: Uint8Array): string | null {
  const s = (i: number, j: number) => String.fromCharCode(...b.subarray(i, j));
  if (b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return "image/jpeg";
  if (s(1, 4) === "PNG") return "image/png";
  if (s(0, 4) === "GIF8") return "image/gif";
  if (s(0, 4) === "RIFF" && s(8, 12) === "WEBP") return "image/webp";
  if (["ftypavif", "ftypavis"].includes(s(4, 12))) return "image/avif";
  if (b[0] === 0 && b[1] === 0 && b[2] === 1 && b[3] === 0) return "image/x-icon";
  if (s(0, 2) === "BM") return "image/bmp";
  const head = new TextDecoder().decode(b.subarray(0, 1024)).trimStart().toLowerCase();
  if (head.startsWith("<svg") || (head.startsWith("<?xml") && head.includes("<svg"))) return "image/svg+xml";
  return null;
}

async function grabImage(url: string, store: Store, referer?: string, max = 15_000_000): Promise<string> {
  const res = await get(url, BROWSER_UA, "image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5", referer);
  if (!res.ok) throw new Error(`The image site answered ${res.status}.`);
  const bytes = await readUpTo(res, max, false);
  const type = sniff(bytes) ?? (res.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
  if (!EXT[type]) throw new Error("That isn't an image.");
  return store(bytes, type);
}

// ---------- page previews ----------

function decodeEntities(s: string) {
  return s.replace(/&(#x[0-9a-f]+|#\d+|amp|lt|gt|quot|apos|nbsp);/gi, (_, e: string) => {
    const l = e.toLowerCase();
    if (l[0] === "#") {
      const cp = l[1] === "x" ? parseInt(l.slice(2), 16) : parseInt(l.slice(1), 10);
      try {
        return String.fromCodePoint(cp);
      } catch {
        return "";
      }
    }
    return ({ amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " } as Record<string, string>)[l] ?? "";
  });
}

function attrs(tag: string) {
  const out: Record<string, string> = {};
  for (const m of tag.matchAll(/([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/g)) {
    const k = m[1].toLowerCase();
    if (!(k in out)) out[k] = decodeEntities(m[2] ?? m[3] ?? m[4] ?? "");
  }
  return out;
}

function parseHead(html: string) {
  const meta: Record<string, string> = {};
  const icons: { rel: string; sizes: string; href: string }[] = [];
  for (const m of html.matchAll(/<(meta|link)\b[^>]*>/gi)) {
    const a = attrs(m[0]);
    if (m[1].toLowerCase() === "meta") {
      const k = (a.property || a.name || a.itemprop || "").trim().toLowerCase();
      if (k && a.content?.trim() && !(k in meta)) meta[k] = a.content.trim();
    } else if ((a.rel ?? "").toLowerCase().includes("icon") && a.href) {
      icons.push({ rel: a.rel.toLowerCase(), sizes: a.sizes ?? "", href: a.href });
    }
  }
  const t = html.match(/<title[^>]*>([\s\S]*?)<\/title>/i);
  const get = (...keys: string[]) => keys.map((k) => meta[k]).find((v) => v) ?? "";
  const size = (s: string) => parseInt(s, 10) || 16;
  const apple = icons.filter((i) => i.rel.includes("apple-touch-icon"));
  const pool = apple.length ? apple : icons;
  const icon = pool.sort((x, y) => size(y.sizes) - size(x.sizes))[0]?.href ?? "";
  return { get, title: t ? decodeEntities(t[1]) : "", icon };
}

function decode(bytes: Uint8Array, ctype: string) {
  let enc = /charset=([\w-]+)/i.exec(ctype)?.[1];
  if (!enc) enc = /<meta[^>]+charset=["']?([\w-]+)/i.exec(new TextDecoder().decode(bytes.subarray(0, 4096)))?.[1];
  try {
    return new TextDecoder(enc || "utf-8").decode(bytes);
  } catch {
    return new TextDecoder().decode(bytes);
  }
}

const clean = (s: string, n: number) => (s ?? "").replace(/\s+/g, " ").trim().slice(0, n);

async function preview(url: string, store: Store) {
  const host = new URL(url).hostname.replace(/^www\./, "");
  const out = { url, title: "", desc: "", site: host, img: "", icon: "" };

  const yt = YOUTUBE.exec(url);
  if (yt) {
    const meta = (async () => {
      try {
        const r = await get(`https://www.youtube.com/oembed?format=json&url=${encodeURIComponent(url)}`, BROWSER_UA, "application/json");
        const j = await r.json();
        out.title = clean(j.title, 300);
        out.desc = clean(j.author_name, 200);
      } catch { /* keep going without a title */ }
    })();
    const thumb = (async () => {
      for (const q of ["maxresdefault", "hqdefault"]) {
        try {
          out.img = await grabImage(`https://i.ytimg.com/vi/${yt[1]}/${q}.jpg`, store);
          break;
        } catch { /* try the next size */ }
      }
    })();
    await Promise.all([meta, thumb]);
    out.site = "YouTube";
    return out;
  }

  let best: { final: string; page: ReturnType<typeof parseHead> } | null = null;
  let bestScore = -1;
  for (const ua of [BROWSER_UA, BOT_UA]) {
    let res: Response;
    try {
      res = await get(url, ua, "text/html,application/xhtml+xml,image/*;q=0.9,*/*;q=0.8");
    } catch {
      continue;
    }
    const ctype = (res.headers.get("content-type") ?? "").toLowerCase();
    if (ctype.startsWith("image/")) {
      try {
        const bytes = await readUpTo(res, 15_000_000, false);
        const type = sniff(bytes) ?? ctype.split(";")[0].trim();
        if (EXT[type]) {
          out.img = await store(bytes, type);
          out.title = decodeURIComponent(new URL(res.url).pathname.split("/").pop() || host);
        }
      } catch { /* fall through with no picture */ }
      return out;
    }
    const page = parseHead(decode(await readUpTo(res, 1_500_000, true), ctype));
    const score = (page.get("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src", "image") ? 2 : 0) +
      (page.get("og:title", "twitter:title") ? 1 : 0);
    if (score > bestScore) {
      best = { final: res.url || url, page };
      bestScore = score;
    }
    if (score === 3) break;
  }
  if (!best) return out;

  const { final, page } = best;
  out.title = clean(page.get("og:title", "twitter:title") || page.title, 300);
  if (BLOCK_PAGE.test(out.title)) return { ...out, title: "" }; // a bot check or error page, not the real page
  out.desc = clean(page.get("og:description", "twitter:description", "description"), 400);
  const site = page.get("og:site_name");
  if (site) out.site = clean(site, 80);
  const img = page.get("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src", "image", "thumbnailurl");
  await Promise.all([
    (async () => {
      if (!img) return;
      try {
        out.img = await grabImage(new URL(img, final).href, store, final);
      } catch { /* no picture */ }
    })(),
    (async () => {
      try {
        out.icon = await grabImage(new URL(page.icon || "/favicon.ico", final).href, store, final, 1_000_000);
      } catch { /* no icon */ }
    })(),
  ]);
  return out;
}
