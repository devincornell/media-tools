/* Small helpers for the editor's modules. Loaded after playlistdialog.js, whose toast is used here. */
export const { el, icon, plural, toast } = window.PlaylistDialog;

export const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), b => b.toString(16).padStart(2, '0')).join('');
export const urlPath = (path) => path.split('/').map(encodeURIComponent).join('/');
export const frameUrl = (hash, at, height) => `/api/editor/videos/${encodeURIComponent(hash)}/frame?at=${at.toFixed(2)}&height=${height}`;

export function button(label, onclick, attrs = {}, ...kids) {
    return el('button', { type: 'button', onclick, ...attrs }, ...kids, label);
}

export function iconButton(name, title, onclick, attrs = {}) {
    return el('button', { type: 'button', title, 'aria-label': title, onclick, ...attrs }, icon(name));
}

// 1:02.35, or 1:02 without decimals
export function clock(seconds, decimals = 2) {
    const scale = 10 ** decimals;
    const total = Math.round(Math.max(0, seconds) * scale) / scale;
    const h = Math.floor(total / 3600), m = Math.floor(total / 60) % 60;
    const s = (total % 60).toFixed(decimals).padStart(decimals ? decimals + 3 : 2, '0');
    return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}

// "1:02.5", "62.5" -> 62.5; null if it isn't a time
export function parseClock(text) {
    const parts = text.trim().split(':').map(p => (p.trim() === '' ? NaN : Number(p)));
    if (!parts.length || parts.length > 3 || parts.some(p => !Number.isFinite(p) || p < 0)) return null;
    return parts.reduce((sum, p) => sum * 60 + p, 0);
}

export const speedText = (v) => `${v < 1 ? v.toFixed(2).replace(/0$/, '') : String(Math.round(v * 10) / 10)}\u00d7`;

export async function api(method, path, body) {
    const response = await fetch(`/api/editor${path}`, {
        method,
        headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (response.status === 204) return null;
    if (response.ok && response.headers.get('content-type')?.startsWith('image/')) return response.blob();
    const data = await response.json().catch(() => null);
    if (response.ok) return data;
    const detail = Array.isArray(data?.detail) ? data.detail.map(d => d.msg).join('; ') : data?.detail;
    throw Object.assign(new Error(detail || `HTTP ${response.status}`), { status: response.status });
}

/* Follow a pointer from pointerdown until it is released. `move(event, dx, dy)` is only called once it has moved a few
 * pixels; `end(event, moved)` always. Escape or a lost pointer ends it with moved = null. */
export function drag(event, { move, end, threshold = 3 }) {
    const { clientX, clientY, pointerId } = event;
    let moved = false;
    const onMove = (e) => {
        if (e.pointerId !== pointerId) return;
        const dx = e.clientX - clientX, dy = e.clientY - clientY;
        if (!moved && Math.hypot(dx, dy) < threshold) return;
        moved = true;
        move(e, dx, dy);
    };
    const finish = (e, result) => {
        window.removeEventListener('pointermove', onMove);
        window.removeEventListener('pointerup', onUp);
        window.removeEventListener('pointercancel', onCancel);
        window.removeEventListener('keydown', onKey, true);
        end?.(e, result);
    };
    const onUp = (e) => { if (e.pointerId === pointerId) finish(e, moved); };
    const onCancel = (e) => { if (e.pointerId === pointerId) finish(e, null); };
    const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(e, null); } };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onCancel);
    window.addEventListener('keydown', onKey, true);
}

let openMenu = null;
/* A pop-up list below `anchor`. items: { label, hint?, icon?, run } | { heading } | { text } */
export function menu(anchor, items) {
    openMenu?.();
    const node = el('div', { class: 'ed-menu', role: 'menu' });
    const close = () => {
        node.remove();
        document.removeEventListener('pointerdown', outside, true);
        document.removeEventListener('keydown', keys, true);
        openMenu = null;
    };
    const outside = (e) => { if (!node.contains(e.target)) close(); };
    const keys = (e) => {
        const all = [...node.querySelectorAll('button')], i = all.indexOf(document.activeElement);
        if (e.key === 'Escape') { close(); anchor.focus(); }
        else if (e.key === 'ArrowDown') all[(i + 1) % all.length]?.focus();
        else if (e.key === 'ArrowUp') all[(i - 1 + all.length) % all.length]?.focus();
        else if (e.key !== 'Enter' && e.key !== ' ' && e.key !== 'Tab') return;
        else { e.stopPropagation(); return; }
        e.preventDefault();
        e.stopPropagation();
    };
    for (const item of items) {
        if (item.heading) node.append(el('h4', {}, item.heading));
        else if (item.text) node.append(el('p', {}, item.text));
        else node.append(el('button', { type: 'button', role: 'menuitem', onclick: () => { close(); item.run(); } },
            item.icon ? icon(item.icon) : null, el('span', {}, item.label, item.hint ? el('small', {}, item.hint) : null)));
    }
    document.body.append(node);
    const at = anchor.getBoundingClientRect(), box = node.getBoundingClientRect();
    node.style.left = `${Math.max(8, Math.min(at.left, innerWidth - box.width - 8))}px`;
    node.style.top = `${at.bottom + 4 + box.height <= innerHeight - 8 ? at.bottom + 4 : Math.max(8, at.top - box.height - 4)}px`;
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('keydown', keys, true);
    openMenu = close;
    node.querySelector('button')?.focus();
}

/* A modal dialog with a form; `submit` may throw an Error to show its message and stay open. */
export function dialog(title, fields, { submitLabel, submit }) {
    const msg = el('p', { class: 'msg', role: 'alert' });
    const ok = submitLabel ? el('button', { type: 'submit', class: 'primary' }, submitLabel) : null;
    const node = el('dialog', { class: 'ui ed-dialog', 'aria-label': title, onclose: () => node.remove() },
        el('h2', {}, title),
        el('form', {
            onsubmit: async (e) => {
                e.preventDefault();
                if (ok) ok.disabled = true;
                msg.textContent = '';
                try {
                    await submit?.();
                    node.close();
                } catch (error) {
                    msg.textContent = error.message;
                } finally {
                    if (ok) ok.disabled = false;
                }
            },
        }, ...fields, msg, el('footer', {}, button(ok ? 'Cancel' : 'Close', () => node.close()), ok)));
    node.addEventListener('keydown', (e) => e.stopPropagation());
    document.body.append(node);
    node.showModal();
    return node;
}

// Times for a ruler: the smallest step whose labels are at least `space` pixels apart.
export function rulerStep(pixelsPerSecond, space = 70) {
    return [0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600].find(s => s * pixelsPerSecond >= space) || 7200;
}

export function rulerMarks(from, to, pixelsPerSecond, x) {
    const step = rulerStep(pixelsPerSecond), marks = [];
    for (let n = Math.ceil(from / step); n * step <= to; n++) {
        const mark = el('span', {}, clock(n * step, step < 1 ? (step === 0.25 ? 2 : 1) : 0));
        mark.style.left = `${x(n * step)}px`;
        marks.push(mark);
    }
    return marks;
}

// A browser only has six connections to a server. If pictures took them all, videos and saving would have to wait.
const MAX_LOADING = 2;
const ready = new Set(), queue = [];
let loading = 0;

/* Show the picture at `url` in an <img>, when it is its turn: the last ones asked for come first. */
export function loadPicture(image, url) {
    image.dataset.url = url;
    if (ready.has(url)) { image.src = url; return; }
    queue.push([image, url]);
    // Later, since the image may not be on the page yet.
    setTimeout(loadNext);
}

function loadNext() {
    while (loading < MAX_LOADING && queue.length) {
        const [image, url] = queue.pop();
        if (!image.isConnected || image.dataset.url !== url) continue;
        loading++;
        const done = (ok) => { loading--; if (ok) ready.add(url); loadNext(); };
        const loader = new Image();
        loader.onload = () => { if (image.dataset.url === url) image.src = url; done(true); };
        loader.onerror = () => done(false);
        loader.src = url;
    }
}

/* Pictures of a video for [from, to) in pixels: `time(x)` gives the source time in the middle of a picture. The times are
 * rounded to a grid that doubles with the zoom, so that zooming and trimming mostly reuse pictures the browser has. */
export function filmstrip(hash, duration, from, to, width, height, time) {
    const pictures = [];
    for (let i = Math.floor(from / width); i * width < to; i++) {
        const span = Math.abs(time((i + 1) * width) - time(i * width));
        const grid = Math.max(0.25, 2 ** Math.floor(Math.log2(Math.max(span, 0.25))));
        const at = Math.min(Math.max(0, duration - 0.1), Math.round(time((i + 0.5) * width) / grid) * grid);
        const picture = el('img', { 'data-url': frameUrl(hash, Math.max(0, at), height), alt: '', draggable: 'false' });
        picture.style.left = `${i * width}px`;
        picture.style.width = `${width}px`;
        pictures.push(picture);
    }
    return pictures;
}

/* Replace the children of `parent` that `make` describes, keeping the images that are already there to avoid flicker. */
export function reuseImages(parent, images) {
    const keyOf = (n) => `${n.dataset.url}|${n.style.left}|${n.style.width}`;
    const old = new Map([...parent.querySelectorAll(':scope > img')].map(n => [keyOf(n), n]));
    for (const image of images) {
        if (old.delete(keyOf(image))) continue;
        parent.prepend(image);
        loadPicture(image, image.dataset.url);
    }
    for (const node of old.values()) node.remove();
}

const waves = new Map();
/* { duration, rate, peaks } of an audio file or a video, or null while it is loading or if it can't be read. */
export function waveform(kind, id, onLoad) {
    const key = `/${kind}/${encodeURIComponent(id)}/waveform`;
    if (!waves.has(key)) {
        const entry = { data: null };
        entry.promise = api('GET', key).then(data => { entry.data = data; return data; }, () => null);
        waves.set(key, entry);
    }
    const entry = waves.get(key);
    if (!entry.data && onLoad) entry.promise.then(data => { if (data) onLoad(); });
    return entry.data;
}
export const loadWaveform = (kind, id) => { waveform(kind, id); return waves.get(`/${kind}/${encodeURIComponent(id)}/waveform`).promise; };

export function drawWave(canvas, wave, time, color) {
    const width = canvas.clientWidth, height = canvas.clientHeight, scale = Math.min(2, devicePixelRatio || 1);
    canvas.width = Math.min(8192, Math.round(width * scale));
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext('2d');
    if (!wave?.peaks.length || !width) return;
    const step = width / canvas.width * 2;
    ctx.fillStyle = color;
    for (let px = 0; px < canvas.width; px += 2) {
        const a = Math.floor(time(px * step / 2) * wave.rate), b = Math.max(a + 1, Math.ceil(time((px + 2) * step / 2) * wave.rate));
        let peak = 0;
        for (let i = Math.max(0, a); i < Math.min(b, wave.peaks.length); i++) peak = Math.max(peak, wave.peaks[i]);
        const h = peak / 100 * canvas.height;
        ctx.fillRect(px, canvas.height - h, 1.5, h);
    }
}
