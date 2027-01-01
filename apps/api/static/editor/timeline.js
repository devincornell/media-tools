/* The finished video from left to right: clips in a row, music below them. */
import { button, clock, drag, drawWave, el, filmstrip, icon, iconButton, reuseImages, rulerMarks, speedText, waveform } from './dom.js';
import { MAX_SPEED, MIN_SPEED, clamp } from './speed.js';
import { MIN_CLIP } from './store.js';

const CLIP_HEIGHT = 62;
const MUSIC_TOP = 94;
const MUSIC_STEP = 38;
const PADDING = 16;
const SNAP = 8;  // pixels
export const DRAG_TYPE = 'application/x-editor-video';

export class Timeline {
    constructor(root, store, player, actions) {
        Object.assign(this, { root, store, player, actions });
        this.scale = 40;  // pixels per second
        this.fitted = true;
        this.nodes = new Map();
        this.build();
        store.addEventListener('doc', (e) => { if (this.fitted && !e.detail.live) this.fit(); else this.render(); });
        store.addEventListener('select', () => this.render());
        store.addEventListener('position', (e) => this.movePlayhead(e.detail.playing));
        new ResizeObserver(() => { if (this.fitted) this.fit(); else this.render(); }).observe(this.scroll);
        this.fit();
    }

    build() {
        const small = { class: 'btn-ghost btn-icon btn-sm' };
        this.info = el('span', {});
        this.zoomer = el('input', { type: 'range', min: '0', max: '100', 'aria-label': 'Zoom of the timeline', title: 'Zoom (Ctrl + mouse wheel)', oninput: () => this.setScale(2 * 200 ** (this.zoomer.value / 100)) });
        this.head = el('div', { class: 'tl-head' },
            button(' Split', () => this.actions.split(), { class: 'btn-ghost btn-sm', title: 'Cut the clip in two at the playhead (S)' }, icon('fa-scissors')),
            button(' Duplicate', () => this.actions.duplicate(), { class: 'btn-ghost btn-sm', title: 'Duplicate the selection (D)' }, icon('fa-copy')),
            button(' Remove', () => this.actions.remove(), { class: 'btn-ghost btn-sm', title: 'Remove the selection (Delete)' }, icon('fa-trash')),
            el('span', { class: 'ed-gap' }), this.info, el('span', { class: 'ed-gap' }),
            iconButton('fa-magnifying-glass-minus', 'Zoom out', () => this.setScale(this.scale / 1.5), small), this.zoomer,
            iconButton('fa-magnifying-glass-plus', 'Zoom in', () => this.setScale(this.scale * 1.5), small),
            button('Fit', () => { this.fitted = true; this.fit(); }, { class: 'btn-ghost btn-sm', title: 'Show the whole timeline' }));
        this.ruler = el('div', { class: 'tl-ruler' });
        this.playhead = el('div', { class: 'ed-playhead' });
        this.insert = el('div', { class: 'tl-insert' });
        this.insert.hidden = true;
        this.after = el('div', { class: 'tl-after', title: 'After the end of the video' });
        this.hint = el('div', { class: 'tl-hint' }, 'Clips you add line up here. Drag a video here to add all of it.');
        this.content = el('div', { class: 'tl-content' }, this.ruler, this.hint, this.insert, this.after, this.playhead);
        this.scroll = el('div', { class: 'tl-scroll' }, this.content);
        this.root.append(this.head, this.scroll);

        this.scroll.addEventListener('scroll', () => { cancelAnimationFrame(this.frame); this.frame = requestAnimationFrame(() => this.render()); });
        this.ruler.addEventListener('pointerdown', (e) => this.scrub(e));
        this.content.addEventListener('pointerdown', (e) => {
            if (e.target === this.content && !e.button) { this.store.select(null); this.scrub(e); }
        });
        this.scroll.addEventListener('wheel', (e) => {
            if (e.ctrlKey || e.metaKey) {
                e.preventDefault();
                this.setScale(this.scale * Math.exp(-clamp(e.deltaY, -100, 100) / 300), this.time(this.local(e)));
            } else if (!e.shiftKey && !e.deltaX && this.scroll.scrollHeight <= this.scroll.clientHeight) {
                e.preventDefault();
                this.scroll.scrollLeft += e.deltaY;
            }
        }, { passive: false });
        this.scroll.addEventListener('dragover', (e) => {
            if (!e.dataTransfer.types.includes(DRAG_TYPE)) return;
            e.preventDefault();
            e.dataTransfer.dropEffect = 'copy';
            this.showInsert(this.gapAt(this.time(this.local(e))));
            this.hint.classList.add('over');
        });
        this.scroll.addEventListener('dragleave', (e) => { if (!this.scroll.contains(e.relatedTarget)) this.hideInsert(); });
        this.scroll.addEventListener('drop', (e) => {
            const data = e.dataTransfer.getData(DRAG_TYPE);
            if (!data) return;
            e.preventDefault();
            this.actions.addWhole(JSON.parse(data), this.gapAt(this.time(this.local(e))));
            this.hideInsert();
        });
    }

    // ------------------------------------------------------------ Coordinates

    x(t) { return PADDING + t * this.scale; }
    time(x) { return Math.max(0, (x - PADDING) / this.scale); }
    local(e) { return e.clientX - this.content.getBoundingClientRect().left; }

    setScale(scale, at = this.store.source ? this.store.source.returnTo : this.store.position) {
        this.fitted = false;
        const offset = this.x(at) - this.scroll.scrollLeft;
        this.scale = clamp(scale, 0.5, 400);
        this.render();
        this.scroll.scrollLeft = this.x(at) - clamp(offset, 0, this.scroll.clientWidth);
        this.render();
    }

    fit() {
        // Room for the next clip, and not so large that a single short one fills everything.
        const width = this.scroll.clientWidth - 2 * PADDING;
        this.scale = clamp(width / (this.end * 1.03 || 1), 0.5, 100);
        this.render();
    }

    get end() {
        return Math.max(this.store.total, ...this.store.doc.music.map(m => m.at + (m.loop ? 1 : 0)), 0);
    }

    // The number of clips before a moment, to insert something there.
    gapAt(t) {
        const n = this.store.items.findIndex(i => t < (i.t0 + i.t1) / 2);
        return n < 0 ? this.store.items.length : n;
    }

    showInsert(n) {
        const { items, total } = this.store;
        this.insert.hidden = !items.length;
        this.insert.style.left = `${this.x(n < items.length ? items[n].t0 : total)}px`;
    }

    hideInsert() {
        this.insert.hidden = true;
        this.hint.classList.remove('over');
    }

    // ------------------------------------------------------------ Drawing

    render() {
        const { store } = this, { items, total, doc } = store;
        const rows = this.musicRows();
        const height = MUSIC_TOP + (Math.max(-1, ...rows.values()) + 1) * MUSIC_STEP + 6;
        this.content.style.width = `${this.x(this.end) + (this.fitted ? 0 : 200)}px`;
        this.content.style.height = `${height}px`;
        this.zoomer.value = String(Math.log(this.scale / 2) / Math.log(200) * 100);
        const from = this.scroll.scrollLeft - 200, to = this.scroll.scrollLeft + this.scroll.clientWidth + 200;
        this.ruler.replaceChildren(...rulerMarks(this.time(from), Math.max(this.time(to), 1), this.scale, (t) => this.x(t)));
        this.after.style.left = `${this.x(total)}px`;
        this.after.hidden = !items.length || !doc.music.length;
        this.hint.hidden = items.length > 0;
        this.info.textContent = items.length ? `${items.length} clip${items.length === 1 ? '' : 's'} \u00b7 ${clock(total, 1)}` : '';

        const used = new Set();
        for (const item of items) {
            used.add(item.clip.id);
            this.renderClip(item, from, to);
        }
        for (const track of doc.music) {
            used.add(track.id);
            this.renderMusic(track, rows.get(track.id));
        }
        for (const [id, node] of this.nodes) if (!used.has(id)) { node.remove(); this.nodes.delete(id); }
        // The Tab key goes through them in the order they are played.
        let before = this.ruler;
        for (const { id } of [...doc.clips, ...doc.music]) {
            const node = this.nodes.get(id);
            if (before.nextSibling !== node) before.after(node);
            before = node;
        }
        this.movePlayhead();
    }

    node(id, make) {
        if (!this.nodes.has(id)) {
            const node = make();
            this.nodes.set(id, node);
            this.content.insertBefore(node, this.insert);
        }
        return this.nodes.get(id);
    }

    renderClip(item, from, to) {
        const { clip, map } = item, video = this.store.videos.get(clip.hash);
        const node = this.node(clip.id, () => {
            const made = el('div', { class: 'tl-clip', tabindex: '0', role: 'button' },
                el('svg', {}), el('div', { class: 'tl-title' }), el('div', { class: 'tl-edge l' }), el('div', { class: 'tl-edge r' }));
            made.addEventListener('pointerdown', (e) => this.pressClip(e, clip.id));
            made.addEventListener('focus', () => { if (made.matches(':focus-visible')) this.actions.selectClip(clip.id); });
            return made;
        });
        const x = this.x(item.t0), width = Math.max(3, map.duration * this.scale - 2);
        node.style.left = `${x}px`;
        node.style.width = `${width}px`;
        node.classList.toggle('on', !this.store.source && this.store.selection?.id === clip.id);
        node.classList.toggle('missing', !video);
        const name = video?.file_name || `${clip.path.split('/').pop()} (not found)`;
        node.setAttribute('aria-label', `Clip ${item.index + 1}: ${name}, ${clock(map.duration, 1)}`);
        node.title = `${name}\n${clock(clip.start)} \u2013 ${clock(clip.end)}, plays ${clock(map.duration)}`;
        const visible = x < to && x + width > from;
        if (video && visible) {
            const w = Math.round(CLIP_HEIGHT * clamp(video.aspect || 1.78, 1.3, 2.4));
            const a = Math.max(0, from - x), b = Math.min(width, to - x);
            reuseImages(node, filmstrip(video.hash, video.duration, a, b, w, 2 * CLIP_HEIGHT, (px) => map.toSource(px / this.scale)));
        }
        const constant = clip.speed.length === 1 ? clip.speed[0].speed : null;
        const varies = constant === null && map.pieces.some(p => Math.abs((p.b - p.a) / p.output - (map.pieces[0].b - map.pieces[0].a) / map.pieces[0].output) > 0.01);
        node.querySelector('.tl-title').replaceChildren(
            ...(width > 34 ? [el('span', {}, width > 60 ? name : '')] : []),
            ...(clip.effects.some(e => e.enabled) && width > 50 ? [icon('fa-wand-magic-sparkles')] : []),
            ...(clip.muted && width > 50 ? [icon('fa-volume-xmark')] : []),
            ...(varies ? [icon('fa-bezier-curve')] : constant !== 1 && constant !== null && width > 44 ? [el('b', {}, speedText(constant))] : []));
        this.renderCurve(node, map, varies && visible);
    }

    renderCurve(node, map, shown) {
        const old = node.querySelector('svg');
        const box = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        box.setAttribute('class', 'tl-curve');
        box.setAttribute('viewBox', '0 0 100 40');
        box.setAttribute('preserveAspectRatio', 'none');
        if (shown) {
            const line = document.createElementNS('http://www.w3.org/2000/svg', 'path');
            let d = '';
            const middle = (Math.log10(MAX_SPEED) + Math.log10(MIN_SPEED)) / 2;
            const span = Math.log10(MAX_SPEED) - Math.log10(MIN_SPEED);
            for (let i = 0; i <= 100; i++) {
                const speed = map.speedAt(map.toSource(map.duration * i / 100));
                d += `${i ? 'L' : 'M'}${i} ${(20 - 40 * (Math.log10(speed) - middle) / span).toFixed(1)}`;
            }
            line.setAttribute('d', d);
            box.append(line);
        }
        old.replaceWith(box);
    }

    // Tracks that overlap go below each other.
    musicRows() {
        const rows = new Map(), ends = [];
        for (const m of [...this.store.doc.music].sort((a, b) => a.at - b.at)) {
            let row = this.dragRow?.id === m.id ? this.dragRow.row : ends.findIndex(end => end <= m.at + 0.001);
            if (row < 0) row = ends.length;
            ends[row] = Math.max(ends[row] || 0, m.at + this.musicLength(m));
            rows.set(m.id, row);
        }
        return rows;
    }

    musicLength(m) {
        return m.loop ? Math.max(1, this.store.total - m.at) : m.end - m.start;
    }

    // A long song is cut off by the end of the content; it doesn't make the timeline longer.
    renderMusic(m, row) {
        const file = this.store.audio.get(m.entry_id);
        const node = this.node(m.id, () => {
            const made = el('div', { class: 'tl-music', tabindex: '0', role: 'button' },
                el('canvas'), el('span', {}), el('div', { class: 'tl-edge l' }), el('div', { class: 'tl-edge r' }));
            made.addEventListener('pointerdown', (e) => this.pressMusic(e, m.id));
            made.addEventListener('focus', () => { if (made.matches(':focus-visible')) this.store.select('music', m.id); });
            return made;
        });
        const length = this.musicLength(m), name = file?.name || `${m.path.split('/').pop()} (not found)`;
        node.style.left = `${this.x(m.at)}px`;
        node.style.top = `${MUSIC_TOP + row * MUSIC_STEP}px`;
        node.style.width = `${Math.max(4, length * this.scale - 2)}px`;
        node.classList.toggle('on', !this.store.source && this.store.selection?.id === m.id);
        node.classList.toggle('missing', !file);
        node.setAttribute('aria-label', `Music: ${name}`);
        node.querySelector('span').textContent = `\u266a ${name}${m.loop ? ' (repeats)' : ''}`;
        const wave = file && waveform('audio', m.entry_id, () => this.render());
        const key = `${!!wave}|${node.style.width}|${m.start}|${m.end}|${m.loop}`;
        if (node.dataset.drawn !== key) {
            node.dataset.drawn = key;
            drawWave(node.querySelector('canvas'), wave, (x) => m.start + (x / this.scale) % (m.end - m.start), 'rgba(255,255,255,0.5)');
        }
    }

    movePlayhead(follow = false) {
        const { store } = this, at = store.source ? store.source.returnTo : store.position;
        this.playhead.style.left = `${this.x(at)}px`;
        this.playhead.style.opacity = store.source ? '0.35' : '';
        if (!follow || store.source) return;
        const x = this.x(at) - this.scroll.scrollLeft;
        if (x > this.scroll.clientWidth - 40 || x < 0) this.scroll.scrollLeft = this.x(at) - 60;
    }

    reveal(id, fresh = false) {
        const node = this.nodes.get(id);
        if (!node) return;
        const left = node.offsetLeft, right = left + node.offsetWidth, { scrollLeft, clientWidth } = this.scroll;
        if (right > scrollLeft + clientWidth || left < scrollLeft) this.scroll.scrollLeft = Math.max(0, right - clientWidth + 60);
        if (fresh) {
            node.classList.add('fresh');
            node.addEventListener('animationend', () => node.classList.remove('fresh'), { once: true });
        }
    }

    // ------------------------------------------------------------ Dragging

    scrub(event) {
        if (event.button) return;
        this.player.stop();
        if (this.store.source) this.store.select(this.store.selection?.type || null, this.store.selection?.id);
        const to = (e) => this.store.seek(this.time(this.local(e)));
        to(event);
        drag(event, { threshold: 0, move: to });
    }

    pressClip(event, id) {
        if (event.button) return;
        event.preventDefault();
        const { store } = this, edge = event.target.closest('.tl-edge');
        const at = this.time(this.local(event));
        if (edge) { this.actions.selectClip(id, null); this.trimClip(event, id, edge.classList.contains('l') ? 'start' : 'end'); return; }
        let target = null;
        const node = this.nodes.get(id), left = this.scroll.scrollLeft;
        drag(event, {
            threshold: 5,
            move: (e, dx) => {
                this.autoScroll(e);
                node.classList.add('moving');
                target = this.gapAt(this.time(this.local(e)));
                this.showInsert(target);
                node.style.transform = `translateX(${dx + this.scroll.scrollLeft - left}px)`;
            },
            end: (_, moved) => {
                node.classList.remove('moving');
                node.style.transform = '';
                this.hideInsert();
                if (!moved) { if (moved === false) this.actions.selectClip(id, at); return; }
                const from = store.item(id).index, to = target > from ? target - 1 : target;
                if (to !== from) store.change((doc) => { doc.clips.splice(to, 0, ...doc.clips.splice(from, 1)); });
                this.actions.selectClip(id);
            },
        });
    }

    trimClip(event, id, edge) {
        const { store, player } = this, { clip, map } = store.item(id), from = clip[edge];
        const speed = map.speedAt(from), limit = store.videos.get(clip.hash)?.duration ?? clip.end;
        const scale = this.scale;
        this.fitted = false;  // the scale has to stay put meanwhile
        store.begin();
        drag(event, {
            move: (_, dx) => {
                const at = from + dx / scale * speed;
                clip[edge] = Number((edge === 'start' ? clamp(at, 0, clip.end - MIN_CLIP) : clamp(at, clip.start + MIN_CLIP, limit)).toFixed(3));
                store.touch();
                player.peek(clip, edge === 'end' ? clip.end - 0.03 : clip.start);
            },
            end: (_, moved) => {
                if (moved === null) store.cancel(); else store.commit();
                const item = store.item(id);
                store.seek(edge === 'start' ? item.t0 : Math.max(item.t0, item.t1 - 0.03));
            },
        });
    }

    // Moments that music likes to start and end at: cuts, the playhead, and the start.
    snap(t, e) {
        if (e.altKey) return t;
        const moments = [0, this.store.position, ...this.store.items.map(i => i.t1)];
        const near = moments.reduce((a, b) => (Math.abs(b - t) < Math.abs(a - t) ? b : a));
        return Math.abs(near - t) * this.scale < SNAP ? near : t;
    }

    pressMusic(event, id) {
        if (event.button) return;
        event.preventDefault();
        const { store } = this, edge = event.target.closest('.tl-edge')?.classList;
        const m = store.doc.music.find(t => t.id === id), from = { ...m };
        const length = from.end - from.start, whole = waveform('audio', m.entry_id)?.duration ?? from.end;
        const round = (v) => Number(v.toFixed(3));
        store.select('music', id);
        this.dragRow = { id, row: this.musicRows().get(id) };
        this.fitted = false;
        store.begin();
        drag(event, {
            move: (e, dx) => {
                const move = dx / this.scale;
                if (!edge) {
                    let at = this.snap(from.at + move, e);
                    if (at === from.at + move && !m.loop) at = this.snap(from.at + move + length, e) - length;
                    m.at = round(Math.max(0, at));
                } else if (edge.contains('l')) {
                    const at = clamp(this.snap(from.at + move, e), Math.max(0, from.at - from.start), from.at + length - MIN_CLIP);
                    m.at = round(at);
                    m.start = round(Math.max(0, from.start + at - from.at));
                } else {
                    m.end = round(clamp(from.start + this.snap(from.at + length + move, e) - from.at, from.start + MIN_CLIP, whole));
                    m.loop = false;
                }
                store.touch();
            },
            end: (_, moved) => { this.dragRow = null; if (moved === null) store.cancel(); else store.commit(); },
        });
    }

    autoScroll(e) {
        const box = this.scroll.getBoundingClientRect();
        if (e.clientX > box.right - 40) this.scroll.scrollLeft += 12;
        else if (e.clientX < box.left + 40) this.scroll.scrollLeft -= 12;
    }
}
