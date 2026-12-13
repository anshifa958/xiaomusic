// Disposable LX Music adapter. The parent starts this as an unprivileged process
// with the Node permission model enabled, no credentials and a strict deadline.
const vm = require('node:vm');
const crypto = require('node:crypto');
const zlib = require('node:zlib');

let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', c => input += c);
process.stdin.on('end', async () => {
  try {
    const { script, provider, song, inspect, quality: requestedQuality } = JSON.parse(input);
    let handler, initialized;
    let initResolve;
    const init = new Promise(resolve => { initResolve = resolve; });
    const lx = {
      version: '2.0.0', env: 'desktop', platform: 'web',
      EVENT_NAMES: { request: 'request', inited: 'inited', updateAlert: 'updateAlert' },
      on: (event, fn) => { if (event === 'request') handler = fn; },
      send: (event, data) => { if (event === 'inited') { initialized = data; initResolve(); } },
      utils: {
        buffer: { from: (v, e) => Buffer.from(v, e), bufToString: (v, e) => Buffer.from(v).toString(e) },
        crypto: {
          md5: v => crypto.createHash('md5').update(v).digest('hex'),
          randomBytes: n => crypto.randomBytes(n),
          aesEncrypt: (data, mode, key, iv) => { const c = crypto.createCipheriv(`aes-${key.length * 8}-${mode}`, key, iv); return Buffer.concat([c.update(data), c.final()]); },
          rsaEncrypt: (data, key) => crypto.publicEncrypt(key, data),
        },
        zlib: { inflate: b => new Promise((resolve, reject) => zlib.inflate(b, (e, d) => e ? reject(e) : resolve(d))), deflate: b => new Promise((resolve, reject) => zlib.deflate(b, (e, d) => e ? reject(e) : resolve(d))) },
      },
      request: (url, options = {}, callback) => {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), Math.min(Number(options.timeout) || 8000, 12000));
        const headers = options.headers || {};
        let body = options.body;
        if (options.form) { body = new URLSearchParams(options.form).toString(); headers['content-type'] ||= 'application/x-www-form-urlencoded'; }
        if (body && typeof body === 'object' && !Buffer.isBuffer(body)) body = JSON.stringify(body);
        fetch(String(url), { method: String(options.method || 'GET').toUpperCase(), headers, body, signal: controller.signal })
          .then(async response => {
            let result = options.responseType === 'arraybuffer' ? Buffer.from(await response.arrayBuffer()) : await response.text();
            if (typeof result === 'string') { try { result = JSON.parse(result); } catch {} }
            callback(null, { statusCode: response.status, headers: Object.fromEntries(response.headers), body: result }, result);
          }).catch(error => callback(error, null, null)).finally(() => clearTimeout(timer));
        return () => controller.abort();
      },
    };
    const quiet = { log() {}, info() {}, warn() {}, error() {}, debug() {} };
    const context = vm.createContext({ lx, console: quiet, Buffer, URL, URLSearchParams, setTimeout, clearTimeout, setInterval, clearInterval, atob, btoa, TextEncoder, TextDecoder });
    vm.runInContext(script, context, { timeout: 3000 });
    await Promise.race([init, new Promise((_, reject) => setTimeout(() => reject(Error('initialization timeout')), 4000))]);
    if (!handler || !initialized?.sources || initialized.status === false) throw Error('source failed to initialize');
    if (inspect) { process.stdout.write(JSON.stringify({ ok: true, sources: Object.keys(initialized.sources) })); process.exit(0); }
    const platform = provider === 'qq' ? 'tx' : 'wy';
    if (!initialized.sources[platform]) throw Error('platform unsupported');
    const qualitys = initialized.sources[platform].qualitys || [];
    const quality = requestedQuality || (qualitys.includes('320k') ? '320k' : '128k');
    if (requestedQuality && !qualitys.includes(requestedQuality)) throw Error('quality unsupported');
    const duration = Number(song.duration || 0);
    const musicInfo = { id: String(song.id), songmid: String(song.id), name: song.title || '', singer: song.artist || '', interval: provider === 'netease' || duration > 1000 ? duration / 1000 : duration };
    const url = await Promise.race([Promise.resolve(handler({ action: 'musicUrl', source: platform, info: { type: quality, musicInfo } })), new Promise((_, reject) => setTimeout(() => reject(Error('source request timed out')), 15000))]);
    const parsed = new URL(url);
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) throw Error('invalid audio URL');
    process.stdout.write(JSON.stringify({ ok: true, url: parsed.href }));
    process.exit(0);
  } catch (error) {
    process.stdout.write(JSON.stringify({ ok: false, error: String(error.message || error) }));
    process.exit(1);
  }
});
