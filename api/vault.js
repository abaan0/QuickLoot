import { createHash, createHmac, randomUUID, timingSafeEqual } from 'node:crypto';

// V1.1: unchanged Redis slot keys, atomic compare-and-swap, short-lived vault session.
const MAX_CHARS = 800_000;
const MAX_BYTES = 3_500_000;
const MAX_JSON_BYTES = 4_000_000;
const KEY_PREFIX = 'orbit:shared-code-vault:v1:';
const MAX_SLOT = 5;
const IMAGE_PREFIX = 'orbit:shared-screenshot-vault:v1:';
const MAX_IMAGE_BYTES = 2_500_000;
const MAX_IMAGES = 10;
// Position 1 keeps the original V1.2/V1.3 key.
const imageKey = (slot,index) => IMAGE_PREFIX + slot + (index === 1 ? '' : ':' + index);
const COOKIE = '__Secure-orbit_vault';
const SESSION_SECONDS = 8 * 60 * 60;
const LOGIN_WINDOW = 300;
const LOGIN_LIMIT = 15;
const LOGIN_KEY = 'orbit:vault:login-limit:v1';
const MISSING_REVISION = 'empty';

// The server compares the exact original Redis value inside one atomic operation.
// This works for older records too, without a migration or separate revision key.
const CAS_SCRIPT = `
local current = redis.call('GET', KEYS[1])
if ARGV[1] == 'empty' then
  if current then return 0 end
else
  if not current or current ~= ARGV[2] then return 0 end
end
if ARGV[3] == 'delete' then
  redis.call('DEL', KEYS[1])
else
  redis.call('SET', KEYS[1], ARGV[4])
end
return 1`;
const LOGIN_SCRIPT = `
local count = tonumber(redis.call('GET', KEYS[1]) or '0')
if count >= tonumber(ARGV[1]) then return 0 end
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2])) end
return 1`;

function reply(res, status, body) {
  res.setHeader('Cache-Control', 'no-store, no-cache, must-revalidate, private');
  res.setHeader('Pragma', 'no-cache');
  res.setHeader('X-Content-Type-Options', 'nosniff');
  return res.status(status).json(body);
}
const digest = text => createHash('sha256').update(text).digest('hex');
function sameSecret(a, b) {
  return typeof a === 'string' && typeof b === 'string' && !!b &&
    timingSafeEqual(Buffer.from(digest(a), 'hex'), Buffer.from(digest(b), 'hex'));
}
const revisionOf = raw => raw == null ? MISSING_REVISION : digest(raw);
const validRevision = r => typeof r === 'string' && (r === MISSING_REVISION || /^[a-f0-9]{64}$/.test(r));
function credentials() {
  return { url: process.env.UPSTASH_REDIS_REST_URL || process.env.KV_REST_API_URL,
    token: process.env.UPSTASH_REDIS_REST_TOKEN || process.env.KV_REST_API_TOKEN };
}
async function redisCommand(command) {
  const { url, token } = credentials();
  const body = JSON.stringify(command);
  if (Buffer.byteLength(body, 'utf8') > 9_500_000) {
    const error = new Error('Redis request is too large.'); error.httpStatus = 413; throw error;
  }
  const response = await fetch(url, { method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body, signal: AbortSignal.timeout(15000) });
  if (!response.ok) throw new Error('Redis request failed');
  const result = await response.json();
  if (result.error || !Object.hasOwn(result, 'result')) throw new Error('Redis command failed');
  return result.result;
}
function sign(value, password) {
  return createHmac('sha256', process.env.VAULT_SESSION_SECRET || password)
    .update('orbit-vault-v1.1:' + digest(password) + ':' + value).digest('hex');
}
function setCookie(res, value, age) {
  res.setHeader('Set-Cookie', `${COOKIE}=${value}; Path=/api/vault; Max-Age=${age}; HttpOnly; Secure; SameSite=Strict`);
}
function authenticated(req, password) {
  const value = String(req.headers.cookie || '').split(';').map(s => s.trim()).find(s => s.startsWith(COOKIE + '='))?.slice(COOKIE.length + 1);
  if (!value) return false;
  const parts = value.split('.');
  if (parts.length !== 3 || !/^\d{1,12}$/.test(parts[0]) || !/^[a-f0-9-]{36}$/.test(parts[1])) return false;
  const expiry = Number(parts[0]);
  return expiry > Math.floor(Date.now() / 1000) && sameSecret(parts[2], sign(parts[0] + '.' + parts[1], password));
}
function parseBody(req) {
  if (typeof req.body !== 'string') return req.body;
  try { return JSON.parse(req.body); } catch { return null; }
}
function parseDraft(raw) {
  if (raw == null) return { title: '', code: '', updatedAt: null };
  if (typeof raw !== 'string') throw new Error('Invalid saved record');
  const value = JSON.parse(raw);
  if (typeof value?.code !== 'string') throw new Error('Invalid saved record');
  return { title: typeof value.title === 'string' ? value.title : '', code: value.code,
    updatedAt: Number(value.updatedAt) || null };
}

// Image slots use different Redis keys and share the existing authenticated session.
function parseImage(value) {
  if (typeof value?.data !== 'string' || typeof value?.name !== 'string' || !value.name.trim() || value.name.length > 120 || value.data.length > 3_333_400) return null;
  const match = /^data:image\/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})$/.exec(value.data);
  if (!match || match[2].length % 4 !== 0) return null;
  const bytes = Buffer.from(match[2], 'base64');
  if (!bytes.length || bytes.length > MAX_IMAGE_BYTES || bytes.toString('base64') !== match[2]) return null;
  const png = bytes.length >= 24 && bytes.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10])) && bytes.toString('ascii',12,16) === 'IHDR';
  const jpeg = bytes.length >= 4 && bytes[0] === 255 && bytes[1] === 216 && bytes[2] === 255 && bytes[bytes.length-2] === 255 && bytes[bytes.length-1] === 217;
  const webp = bytes.length >= 16 && bytes.toString('ascii',0,4) === 'RIFF' && bytes.toString('ascii',8,12) === 'WEBP';
  if (!(match[1] === 'png' ? png : match[1] === 'jpeg' ? jpeg : webp)) return null;
  const stem = value.name.replace(/[^a-zA-Z0-9._ -]/g,'_').replace(/\.[^.]*$/,'').slice(0,100).trim() || 'screenshot';
  return {name:stem+'.'+(match[1]==='jpeg'?'jpg':match[1]), data:value.data, bytes:bytes.length};
}
async function imageSlot(req, res, slot, body) {
  if (req.query?.index === 'list') {
    if (req.method !== 'GET') return reply(res,405,{error:'List is read-only.'});
    const indices = Array.from({length:MAX_IMAGES},(_,i)=>i+1);
    const exists = await Promise.all(indices.map(i=>redisCommand(['EXISTS',imageKey(slot,i)])));
    if (exists.some(n=>n!==0 && n!==1)) throw new Error('Invalid image list');
    return reply(res,200,{slot,indices:indices.filter((_,i)=>exists[i]===1)});
  }
  const index = req.query?.index === undefined ? 1 : Number(req.query.index);
  if (!Number.isInteger(index) || index < 1 || index > MAX_IMAGES || Array.isArray(req.query?.index)) return reply(res,400,{error:'Choose an image from 1 to 10.'});
  const key = imageKey(slot,index);
  let image = null;
  if (req.method === 'PUT') {
    image = parseImage(body);
    if (!image) return reply(res, 400, {error:'Choose a valid PNG, JPEG or WebP screenshot up to 2.5 MB.'});
  }
  if (req.method !== 'GET' && !validRevision(body?.revision)) return reply(res,428,{error:'Load the screenshot slot before changing it.'});
  const raw = await redisCommand(['GET',key]);
  const revision = revisionOf(raw);
  let current = null;
  if (raw != null) {
    const record = JSON.parse(raw);
    const validated = parseImage(record);
    if (!validated) throw new Error('Invalid saved image');
    current = {...validated, updatedAt:Number(record.updatedAt)||null, uploadId:typeof record.uploadId === 'string' ? record.uploadId : null};
  }
  if (req.method === 'GET') return reply(res,200,{slot,index,image:current,revision});
  if (revision !== body.revision) return reply(res,409,{error:'Screenshot changed on another device. Download your local selection before loading the latest version.'});
  const uploadId = typeof body?.uploadId === 'string' && /^[a-f0-9-]{36}$/.test(body.uploadId) ? body.uploadId : null;
  const record = image ? {...image,updatedAt:Date.now(),writeId:randomUUID(),uploadId} : null;
  const nextRaw = record ? JSON.stringify(record) : '';
  const changed = await redisCommand(['EVAL',CAS_SCRIPT,'1',key,raw == null ? 'empty' : 'present',raw ?? '',req.method === 'DELETE' ? 'delete' : 'save',nextRaw]);
  if (Number(changed) !== 1) return reply(res,409,{error:'Another device changed this screenshot. Your local selection was not cleared.'});
  if (!record) return reply(res,200,{slot,index,deleted:true,revision:MISSING_REVISION});
  return reply(res,200,{slot,index,saved:true,revision:revisionOf(nextRaw),name:record.name,bytes:record.bytes,updatedAt:record.updatedAt});
}

export default async function handler(req, res) {
  if (!['GET', 'POST', 'PUT', 'DELETE'].includes(req.method)) {
    res.setHeader('Allow', 'GET, POST, PUT, DELETE');
    return reply(res, 405, { error: 'Unsupported method.' });
  }
  // Non-simple header prevents cross-origin browser requests from silently changing data.
  if (req.headers['x-vault-request'] !== '1') return reply(res, 403, { error: 'Refresh the Vault to use the latest version.' });
  const requiredPassword = process.env.VAULT_PASSWORD || process.env.APP_PASSWORD;
  if (!requiredPassword) return reply(res, 503, { error: 'Vault password is not configured.' });
  const body = parseBody(req);
  if (req.method === 'POST' && body?.action === 'logout') {
    setCookie(res, '', 0);
    return reply(res, 200, { locked: true });
  }
  const { url, token } = credentials();
  if (!url || !token || !/^https:\/\//i.test(url)) return reply(res, 503, { error: 'Vault storage not connected.' });
  try {
    if (req.method === 'POST') {
      if (body?.action !== 'login' || typeof body.password !== 'string' || body.password.length > 1024) {
        return reply(res, 400, { error: 'Invalid login request.' });
      }
      const allowed = await redisCommand(['EVAL', LOGIN_SCRIPT, '1', LOGIN_KEY, String(LOGIN_LIMIT), String(LOGIN_WINDOW)]);
      if (Number(allowed) !== 1) {
        res.setHeader('Retry-After', String(LOGIN_WINDOW));
        return reply(res, 429, { error: 'Too many Vault login attempts. Try again in a few minutes.' });
      }
      if (!sameSecret(body.password, requiredPassword)) return reply(res, 401, { error: 'Incorrect Vault password.' });
      const value = `${Math.floor(Date.now()/1000) + SESSION_SECONDS}.${randomUUID()}`;
      setCookie(res, `${value}.${sign(value, requiredPassword)}`, SESSION_SECONDS);
      return reply(res, 200, { authenticated: true });
    }
    if (!authenticated(req, requiredPassword)) return reply(res, 401, { error: 'Vault session expired. Unlock again.' });
    const slot = Number(req.query?.slot);
    if (!Number.isInteger(slot) || slot < 1 || slot > MAX_SLOT) return reply(res, 400, { error: `Select a slot from 1 to ${MAX_SLOT}.` });
    if (req.query?.kind === 'image') return await imageSlot(req,res,slot,body);
    if (req.query?.kind != null && req.query.kind !== 'text') return reply(res,400,{error:'Invalid slot type.'});
    const key = KEY_PREFIX + slot;
    if (req.method === 'GET') {
      const raw = await redisCommand(['GET', key]);
      const draft = parseDraft(raw);
      return reply(res, 200, { slot, ...draft, revision: revisionOf(raw) });
    }
    if (!validRevision(body?.revision)) return reply(res, 428, { error: 'Load the slot before changing it.' });
    let draft = null;
    let nextRaw = '';
    if (req.method === 'PUT') {
      if (typeof body.title !== 'string' || typeof body.code !== 'string') return reply(res, 400, { error: 'Title and code must be text.' });
      if (body.title.length > 100 || body.code.length > MAX_CHARS || Buffer.byteLength(body.code, 'utf8') > MAX_BYTES || (!body.title.trim() && !body.code.trim())) {
        return reply(res, 413, { error: 'Invalid or oversized draft. Limit: 800,000 characters and 3.5 MB of UTF-8 text.' });
      }
      draft = { title: body.title.trim() || `Draft ${slot}`, code: body.code, updatedAt: Date.now(), writeId: randomUUID() };
      nextRaw = JSON.stringify(draft);
      if (Buffer.byteLength(nextRaw, 'utf8') > MAX_JSON_BYTES) return reply(res, 413, { error: 'Encoded draft is too large. Split it into two slots.' });
    }
    const current = await redisCommand(['GET', key]);
    // Validate the old record rather than overwriting an unreadable record.
    parseDraft(current);
    if (revisionOf(current) !== body.revision) return reply(res, 409, { error: 'This slot changed on another device. Your text was not overwritten. Copy or download your draft before loading the latest version.' });
    const changed = await redisCommand(['EVAL', CAS_SCRIPT, '1', key, current == null ? 'empty' : 'present', current ?? '', req.method === 'DELETE' ? 'delete' : 'save', nextRaw]);
    if (Number(changed) !== 1) return reply(res, 409, { error: 'Another device changed this slot. Your draft is still in the editor; load the latest version after saving a separate copy.' });
    if (req.method === 'DELETE') return reply(res, 200, { slot, deleted: true, revision: MISSING_REVISION });
    return reply(res, 200, { slot, saved: true, title: draft.title, updatedAt: draft.updatedAt, revision: revisionOf(nextRaw) });
  } catch (error) {
    // Never log code, credentials, Redis replies, or request headers.
    console.error('Vault operation failed', { method: req.method, type: error?.name || 'Error' });
    return reply(res, error.httpStatus === 413 ? 413 : 502, { error: error.httpStatus === 413 ? 'Encoded Redis request is too large. Split the draft into smaller slots.' : 'Vault storage request failed. Your local draft was not cleared. Check the connection and retry; if a save may have completed, verify the latest copy first.' });
  }
}
