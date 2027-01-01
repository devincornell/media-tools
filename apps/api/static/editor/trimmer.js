/* The strip below the preview: the whole video of the current clip, with the part that is used and its speed line. */
import { button, clock, drag, drawWave, el, filmstrip, icon, iconButton, menu, parseClock, reuseImages, rulerMarks, speedText, waveform } from './dom.js';
import { MAX_SPEED, MIN_SPEED, SpeedCurve, clamp } from './speed.js';
import { MIN_CLIP } from './store.js';

const SVG = 'http://www.w3.org/2000/svg';
const NICE_SPEEDS = [0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4, 5, 8, 10, 20, 25, 50];
const CHIPS = [0.1, 0.5, 1, 2, 10];
const SPEED_SCALE = Math.log10(MAX_SPEED / MIN_SPEED) * 1.08;
const FILM_HEIGHT = 44;
const SHAPES = [['smooth', 'Smooth'], ['linear', 'Straight'], ['hold', 'Jump']];
const WAVE_LIMIT = 20 * 60;  // reading the sound of longer videos takes too long

const svg = (tag, attrs) => {
    const node = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
};
const round = (v, digits = 3) => Number(v.toFixed(digits));

export class Trimmer {
    constructor(root, store, player, actions) {
        Object.assign(this, { root, store, player, actions });
        this.view = [0, 1];
        this.point = null;  // index of the selected point of the speed line
        this.shown = null;
        store.addEventListener('select', () => this.show());
        store.addEventListener('doc', () => this.show());
        store.addEventListener('position', () => this.movePlayhead());
        this.build();
        new ResizeObserver(() => this.render()).observe(root);
        this.show();
    }

    get clip() { return this.store.current; }
    get video() { return this.clip && this.store.videoOf(this.clip); }
    get duration() { return this.video?.duration || this.clip?.end || 1; }

    // ------------------------------------------------------------ Structure

    build() {
        this.head = el('div', { class: 'tr-head' });
        this.ruler = el('div', { class: 'tr-ruler' });
        this.film = el('div', { class: 'tr-film' });
        this.wave = el('canvas', { class: 'tr-wave' });
        this.speed = svg('svg', { class: 'tr-speed', role: 'group', 'aria-label': 'Speed line' });
        this.scale = el('div', {});
        this.before = el('div', { class: 'tr-shade' });
        this.after = el('div', { class: 'tr-shade' });
        this.range = el('div', { class: 'tr-range' });
        this.handleIn = el('div', { class: 'tr-handle in', title: 'Start of the clip: drag, or press I at the playhead' });
        this.handleOut = el('div', { class: 'tr-handle out', title: 'End of the clip: drag, or press O at the playhead' });
        this.playhead = el('div', { class: 'ed-playhead' });
        this.tip = el('div', { class: 'tr-tip' });
        this.tip.hidden = true;
        this.body = el('div', { class: 'tr-body' }, this.ruler, this.film, this.speed, this.wave, this.before, this.after, this.scale,
            this.range, this.handleIn, this.handleOut, this.playhead, this.tip);
        this.none = el('div', { class: 'tr-none' }, 'Open a video from the library, or select a clip in the timeline, to trim it and change its speed.');
        this.root.append(this.head, this.body, this.none);

        for (const node of [this.ruler, this.film]) node.addEventListener('pointerdown', (e) => this.scrub(e));
        this.handleIn.addEventListener('pointerdown', (e) => this.dragEdge(e, 'start'));
        this.handleOut.addEventListener('pointerdown', (e) => this.dragEdge(e, 'end'));
        this.speed.addEventListener('pointerdown', (e) => this.pressSpeed(e));
        this.speed.addEventListener('dblclick', (e) => { const i = this.pointOf(e.target); if (i !== null) this.removePoint(i); });
        this.speed.addEventListener('contextmenu', (e) => { const i = this.pointOf(e.target); if (i !== null) { e.preventDefault(); this.removePoint(i); } });
        this.speed.addEventListener('pointermove', (e) => this.hover(e));
        this.speed.addEventListener('pointerleave', () => { if (!this.dragging) this.tip.hidden = true; });
        this.body.addEventListener('wheel', (e) => this.wheel(e), { passive: false });
    }

    // ------------------------------------------------------------ Coordinates

    get width() { return this.body.clientWidth || 1; }
    get speedHeight() { return this.speed.clientHeight || 80; }
    x(at) { return (at - this.view[0]) / (this.view[1] - this.view[0]) * this.width; }
    time(x) { return this.view[0] + x / this.width * (this.view[1] - this.view[0]); }
    y(speed) { return this.speedHeight * (0.5 - Math.log10(speed) / SPEED_SCALE); }
    speedAtY(y) { return clamp(10 ** ((0.5 - y / this.speedHeight) * SPEED_SCALE), MIN_SPEED, MAX_SPEED); }
    local(e) { return e.clientX - this.body.getBoundingClientRect().left; }

    setView(from, to) {
        const span = clamp(to - from, Math.min(0.5, this.duration), this.duration);
        const start = clamp(from + (to - from - span) / 2, 0, this.duration - span);
        this.view = [start, start + span];
        this.render();
    }

    zoom(factor, at = (this.view[0] + this.view[1]) / 2) {
        this.setView(at - (at - this.view[0]) * factor, at + (this.view[1] - at) * factor);
    }

    fitClip() {
        const { start, end } = this.clip, room = Math.max(0.5, (end - start) * 0.3);
        this.setView(start - room, end + room);
    }

    wheel(e) {
        if (!this.clip) return;
        e.preventDefault();
        if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
            const move = (e.deltaX || e.deltaY) / this.width * (this.view[1] - this.view[0]);
            this.setView(this.view[0] + move, this.view[1] + move);
        } else {
            this.zoom(Math.exp(clamp(e.deltaY, -100, 100) / 300), this.time(this.local(e)));
        }
    }

    // ------------------------------------------------------------ Showing a clip

    show() {
        const clip = this.clip;
        this.body.hidden = !clip;
        this.head.hidden = !clip;
        this.none.hidden = !!clip;
        const key = clip && `${clip.id}`;
        if (key !== this.shown) {
            this.shown = key;
            this.point = null;
            if (clip) {
                // Short parts of long videos start zoomed in.
                if (!this.store.source && (clip.end - clip.start) < this.duration * 0.35) this.fitClip();
                else this.view = [0, this.duration];
            }
        }
        if (clip) this.render();
    }

    render() {
        const clip = this.clip;
        if (!clip || !this.body.clientWidth) return;
        if (this.point !== null && this.point >= clip.speed.length) this.point = null;
        this.curve = new SpeedCurve(clip.speed);
        this.renderHead();
        this.ruler.replaceChildren(...rulerMarks(this.view[0], this.view[1], this.width / (this.view[1] - this.view[0]), (t) => this.x(t)));
        const video = this.video;
        const w = Math.round(FILM_HEIGHT * clamp(video?.aspect || 1.78, 1.3, 2.4));
        reuseImages(this.film, video ? filmstrip(video.hash, video.duration, 0, this.width, w, 2 * FILM_HEIGHT, (x) => this.time(x)) : []);
        if (video && video.duration < WAVE_LIMIT) {
            const wave = waveform('videos', video.hash, () => { if (this.video === video) this.render(); });
            drawWave(this.wave, wave, (x) => this.time(x), '#64748b');
        } else {
            this.wave.width = 0;
        }
        this.renderSpeed();
        this.renderEdges();
        this.movePlayhead();
    }

    renderEdges() {
        const a = this.x(this.clip.start), b = this.x(this.clip.end), W = this.width;
        this.handleIn.style.left = `${a}px`;
        this.handleOut.style.left = `${b}px`;
        this.handleIn.hidden = a < -2 || a > W + 2;
        this.handleOut.hidden = b < -2 || b > W + 2;
        this.before.style.left = '0';
        this.before.style.width = `${clamp(a, 0, W)}px`;
        this.after.style.left = `${clamp(b, 0, W)}px`;
        this.after.style.right = '0';
        this.range.style.left = `${clamp(a, 0, W)}px`;
        this.range.style.width = `${Math.max(0, clamp(b, 0, W) - clamp(a, 0, W))}px`;
    }

    renderSpeed() {
        const W = this.width, H = this.speedHeight, points = this.clip.speed;
        let d = '';
        for (let x = 0; x <= W; x += 3) d += `${x ? 'L' : 'M'}${x} ${this.y(this.curve.speedAt(this.time(x))).toFixed(1)}`;
        // Jumps are vertical, which sampling would miss.
        points.forEach((p, i) => { if (i && points[i - 1].shape === 'hold') d += `M${this.x(p.at)} ${this.y(points[i - 1].speed)}V${this.y(p.speed)}`; });
        const lines = [50, 10, 1, 0.1, 0.02].map(v => svg('line', { class: `grid${v === 1 ? ' one' : ''}`, x1: 0, x2: W, y1: this.y(v), y2: this.y(v) }));
        const dots = points.map((p, i) => {
            const dot = svg('circle', { class: `point${i === this.point ? ' on' : ''}`, cx: this.x(p.at), cy: this.y(p.speed), r: 6, 'data-point': i });
            return dot;
        }).filter((_, i) => this.x(points[i].at) > -8 && this.x(points[i].at) < W + 8);
        this.speed.replaceChildren(...lines, svg('path', { class: 'fill', d: `${d.split('M').slice(0, 2).join('M')}L${W} ${this.y(1)}L0 ${this.y(1)}Z` }),
            svg('path', { class: 'hit', d }), svg('path', { class: 'line', d }), ...dots);
        this.scale.replaceChildren(...[50, 10, 1, 0.1, 0.02].map(v => {
            const label = el('span', { class: 'tr-scale' }, speedText(v));
            label.style.top = `${66 + this.y(v) - 6}px`;
            return label;
        }));
    }

    renderHead() {
        if (this.head.contains(document.activeElement) && document.activeElement.matches('input')) {
            if (!this.dragging) { this.updateLength(); return; }
        }
        const { store } = this, clip = this.clip, isSource = !!store.source;
        const constant = clip.speed.length === 1 ? clip.speed[0].speed : null;
        const time = (value, title, set) => el('input', {
            type: 'text', value: clock(value), title, 'aria-label': title,
            onchange: (e) => { const t = parseClock(e.target.value); e.target.blur(); if (t !== null) set(t); else this.renderHead(); },
            onkeydown: (e) => { if (e.key === 'Enter') e.target.blur(); },
        });
        this.length = el('span', { class: 'length' });
        const parts = [
            el('strong', { title: clip.path }, this.video?.file_name || clip.path.split('/').pop()),
            el('span', { class: 'sep' }),
            button(' Start', () => this.actions.markIn(), { class: 'btn-sm', title: 'Start the clip at the playhead (I)' }, icon('fa-right-to-bracket')),
            time(clip.start, 'Start of the clip', (t) => this.setEdge('start', t)),
            time(clip.end, 'End of the clip', (t) => this.setEdge('end', t)),
            button(' End', () => this.actions.markOut(), { class: 'btn-sm', title: 'End the clip at the playhead (O)' }, icon('fa-right-from-bracket')),
            this.length,
            el('span', { class: 'sep' }),
        ];
        if (this.point !== null) {
            const p = clip.speed[this.point], last = this.point === clip.speed.length - 1;
            parts.push(
                el('span', { class: 'label' }, `Speed at ${clock(p.at)}`),
                el('input', {
                    class: 'speed', type: 'text', value: String(round(p.speed, 2)), 'aria-label': 'Speed at this point',
                    onchange: (e) => { const v = parseFloat(e.target.value); e.target.blur(); if (v > 0) this.edit(() => { p.speed = clamp(v, MIN_SPEED, MAX_SPEED); }); else this.renderHead(); },
                    onkeydown: (e) => { if (e.key === 'Enter') e.target.blur(); },
                }));
            if (!last) {
                const shape = el('select', { 'aria-label': 'How the speed changes to the next point', title: 'How the speed changes to the next point', onchange: () => this.edit(() => { p.shape = shape.value; }) },
                    ...SHAPES.map(([value, label]) => el('option', { value, selected: value === p.shape }, `${label} to next`)));
                parts.push(shape);
            }
            if (clip.speed.length > 1) parts.push(iconButton('fa-trash', 'Remove this point (Delete)', () => this.removePoint(this.point), { class: 'btn-icon btn-sm' }));
        } else {
            parts.push(el('span', { class: 'label' }, 'Speed'), ...CHIPS.map(v => button(speedText(v), () => this.setConstant(v), {
                class: 'ed-chip', title: `Play the whole clip at ${speedText(v)}`, 'aria-pressed': String(constant === v),
            })));
        }
        const ramps = button(' Ramp', () => this.openRamps(ramps), { class: 'btn-sm', title: 'Slow motion and speed ramps' }, icon('fa-bezier-curve'));
        parts.push(ramps, el('span', { class: 'ed-gap' }),
            iconButton('fa-magnifying-glass-minus', 'Zoom out (or use the mouse wheel)', () => this.zoom(1.6), { class: 'btn-ghost btn-icon btn-sm' }),
            iconButton('fa-magnifying-glass-plus', 'Zoom in (or use the mouse wheel)', () => this.zoom(1 / 1.6), { class: 'btn-ghost btn-icon btn-sm' }),
            iconButton('fa-arrows-left-right-to-line', 'Zoom to the clip', () => this.fitClip(), { class: 'btn-ghost btn-icon btn-sm' }),
            iconButton('fa-arrows-left-right', 'Show the whole video', () => this.setView(0, this.duration), { class: 'btn-ghost btn-icon btn-sm' }));
        if (isSource) {
            parts.push(el('span', { class: 'sep' }), button(' Add to timeline', () => this.actions.addMarked(), { class: 'primary btn-sm', title: 'Add the marked part to the timeline (Enter)' }, icon('fa-plus')));
        }
        const scrolled = this.head.scrollLeft;
        this.head.replaceChildren(...parts);
        this.head.scrollLeft = scrolled;
        this.updateLength();
    }

    updateLength() {
        const { start, end } = this.clip, played = this.curve.map(start, end).duration;
        this.length.textContent = Math.abs(played - (end - start)) < 0.005 ? clock(played) : `${clock(end - start)} \u2192 plays ${clock(played)}`;
        this.length.title = 'Length of the clip';
    }

    // Where the playhead is in this clip's video, or null if it is in another clip.
    playheadTime() {
        const { store } = this;
        if (!this.clip) return null;
        if (this.player.peeking?.clip === this.clip) return this.player.peeking.at;
        if (store.source) return store.position;
        const item = store.item(this.clip.id);
        if (!item || store.position < item.t0 - 0.001 || store.position > item.t1 + 0.001) return null;
        return item.map.toSource(store.position - item.t0);
    }

    movePlayhead() {
        const at = this.playheadTime();
        const x = at === null ? -1 : this.x(at);
        this.playhead.hidden = x < 0 || x > this.width;
        this.playhead.style.left = `${x}px`;
        if (this.player.playing && at !== null && (x > this.width || x < 0) && !this.dragging) {
            const span = this.view[1] - this.view[0];
            this.setView(at - span * 0.05, at + span * 0.95);
        }
    }

    // ------------------------------------------------------------ Editing

    edit(change, live = false) {
        this.store.edit(this.clip, change, { live });
    }

    scrub(event) {
        if (event.button) return;
        const to = (e) => {
            const at = clamp(this.time(this.local(e)), 0, this.duration);
            const { store, clip } = this, item = store.source ? null : store.item(clip.id);
            if (store.source) store.seek(at);
            else if (at >= clip.start && at <= clip.end) { this.player.peeking = null; store.seek(item.t0 + Math.min(item.map.toOutput(at), item.map.duration - 0.001)); }
            else { this.player.peek(clip, at); this.movePlayhead(); }
        };
        this.player.stop();
        this.dragging = true;
        to(event);
        drag(event, { threshold: 0, move: to, end: () => { this.dragging = false; } });
    }

    setEdge(edge, at, live = false) {
        const { clip } = this;
        const value = edge === 'start' ? clamp(at, 0, clip.end - MIN_CLIP) : clamp(at, clip.start + MIN_CLIP, this.duration);
        this.edit(() => { clip[edge] = round(value); }, live);
        return value;
    }

    dragEdge(event, edge) {
        if (event.button) return;
        event.preventDefault();
        const { clip, store } = this, original = clip[edge], offset = this.local(event) - this.x(original);
        this.dragging = true;
        drag(event, {
            threshold: 1,
            move: (e) => {
                const at = this.setEdge(edge, this.time(this.local(e) - offset), true);
                this.player.peek(clip, edge === 'end' ? Math.max(clip.start, at - 0.03) : at);
                this.renderEdges();
                this.movePlayhead();
                this.showTip(this.x(at), 14, clock(at));
            },
            end: (_, moved) => {
                this.dragging = false;
                this.tip.hidden = true;
                if (moved === null) { if (store.source) clip[edge] = original; else store.cancel(); }
                else if (!store.source) store.commit();
                if (!store.source && moved) {
                    const item = store.item(clip.id);
                    store.seek(edge === 'start' ? item.t0 : Math.max(item.t0, item.t1 - 0.03));
                } else {
                    if (store.source && moved) store.seek(clip[edge]);
                    this.player.endPeek();
                }
                this.render();
            },
        });
    }

    showTip(x, y, label) {
        this.tip.hidden = false;
        this.tip.textContent = label;
        this.tip.style.left = `${clamp(x, 20, this.width - 20)}px`;
        this.tip.style.top = `${y}px`;
    }

    pointOf(target) {
        const i = target.getAttribute?.('data-point');
        return i == null ? null : Number(i);
    }

    hover(e) {
        if (this.dragging) return;
        const x = this.local(e), v = this.curve.speedAt(this.time(x));
        this.tip.hidden = !e.target.matches('.hit, .point');
        if (!this.tip.hidden) this.showTip(x, 62 + this.y(v) - 6, speedText(v));
    }

    snapped(speed, e) {
        if (e.altKey) return speed;
        return NICE_SPEEDS.find(v => Math.abs(this.y(v) - this.y(speed)) < 5) ?? speed;
    }

    pressSpeed(event) {
        if (event.button) return;
        const i = this.pointOf(event.target);
        if (i !== null) this.dragPoint(event, i);
        else if (event.target.matches('.hit')) this.dragLine(event);
        else {
            this.point = null;
            this.render();
            this.scrub(event);
        }
    }

    dragPoint(event, i) {
        const { clip } = this, p = clip.speed[i], from = { ...p };
        const low = i ? clip.speed[i - 1].at + 0.02 : 0, high = i + 1 < clip.speed.length ? clip.speed[i + 1].at - 0.02 : this.duration;
        this.point = i;
        this.render();
        this.follow(event, (e, dx, dy) => {
            // Shift keeps the point at its time.
            if (!e.shiftKey) p.at = round(clamp(from.at + dx / this.width * (this.view[1] - this.view[0]), low, high));
            p.speed = round(this.snapped(this.speedAtY(this.y(from.speed) + dy), e));
            this.showTip(this.x(p.at), 62 + this.y(p.speed) - 8, speedText(p.speed));
        });
    }

    // Dragging the line moves the part between two points up or down; a click adds a point.
    dragLine(event) {
        const { clip } = this, at = clamp(this.time(this.local(event)), 0, this.duration);
        const next = clip.speed.findIndex(p => p.at > at);
        const moved = next < 0 ? [clip.speed.length - 1] : next === 0 ? [0] : clip.speed[next - 1].shape === 'hold' ? [next - 1] : [next - 1, next];
        const from = moved.map(i => clip.speed[i].speed), here = this.curve.speedAt(at);
        this.follow(event, (e, dx, dy) => {
            const target = this.snapped(this.speedAtY(this.y(here) + dy), e), factor = target / here;
            moved.forEach((i, n) => { clip.speed[i].speed = round(clamp(from[n] * factor, MIN_SPEED, MAX_SPEED)); });
            this.showTip(this.local(e), 62 + this.y(target) - 8, speedText(target));
        }, () => this.addPoint(at));
    }

    follow(event, move, onClick) {
        const { store, clip } = this, original = structuredClone(clip.speed), item = store.source ? null : store.item(clip.id);
        // The same moment of the video stays at the playhead while its place in the finished video changes.
        const at = item && this.playheadTime();
        event.preventDefault();
        this.dragging = true;
        drag(event, {
            move: (e, dx, dy) => { this.edit(() => move(e, dx, dy), true); if (store.source) this.render(); },
            end: (_, moved) => {
                this.dragging = false;
                this.tip.hidden = true;
                if (moved === null) { if (store.source) clip.speed = original; else store.cancel(); }
                else if (moved && !store.source) store.commit();
                else if (!moved) onClick?.();
                if (moved && at !== null && item) {
                    const now = store.item(clip.id);
                    store.seek(now.t0 + Math.min(now.map.toOutput(at), now.map.duration - 0.001));
                }
                this.render();
            },
        });
    }

    addPoint(at) {
        const { clip } = this, point = (t) => ({ at: round(t), speed: round(this.curve.speedAt(t)), shape: 'smooth' });
        if (clip.speed.some(p => Math.abs(p.at - at) < 0.02)) return;
        // Without points between here and the ends of the clip, dragging this one would change all of it. A constant speed
        // has a single point that can be anywhere, and isn't needed once the ends are fixed.
        const points = clip.speed.length === 1 ? [] : [...clip.speed], added = point(at);
        const { shape } = [...clip.speed].reverse().find(p => p.at < at) || added;
        if (at - clip.start > 0.02 && at < clip.end && !points.some(p => p.at >= clip.start && p.at < at)) points.push({ ...point(clip.start), shape });
        if (clip.end - at > 0.02 && at > clip.start && !points.some(p => p.at > at && p.at <= clip.end)) points.push(point(clip.end));
        points.push({ ...added, shape });
        points.sort((a, b) => a.at - b.at);
        this.point = points.findIndex(p => p.at === added.at);
        this.edit(() => { clip.speed = points; });
        this.render();
    }

    removePoint(i) {
        const { clip } = this;
        if (clip.speed.length < 2) return;
        this.point = null;
        this.edit(() => clip.speed.splice(i, 1));
        this.render();
    }

    /* Delete pressed: true if there was a selected point to remove. */
    deletePoint() {
        if (this.point === null || !this.clip || this.clip.speed.length < 2) return false;
        this.removePoint(this.point);
        return true;
    }

    setConstant(speed) {
        this.point = null;
        this.setCurve([{ at: this.clip.start, speed, shape: 'smooth' }]);
    }

    setCurve(points) {
        const at = this.playheadTime();
        this.edit((clip) => {
            clip.speed = points.map(p => ({ shape: 'smooth', ...p, at: round(Math.max(0, p.at)), speed: round(p.speed) }));
        });
        const item = this.store.source ? null : this.store.item(this.clip.id);
        if (item && at !== null) this.store.seek(item.t0 + Math.min(item.map.toOutput(at), item.map.duration - 0.001));
        this.render();
    }

    openRamps(anchor) {
        const { start, end } = this.clip, length = end - start, at = (part) => start + length * part;
        const ramp = Math.min(0.6, length * 0.15);
        const middle = (outside, inside) => [
            { at: at(0.3) - ramp / 2, speed: outside }, { at: at(0.3) + ramp / 2, speed: inside },
            { at: at(0.7) - ramp / 2, speed: inside }, { at: at(0.7) + ramp / 2, speed: outside },
        ];
        const here = this.playheadTime(), inside = here !== null && here >= start && here < end - 0.1;
        const items = [];
        if (inside) {
            items.push({ heading: 'At the playhead' },
                { label: 'Slow motion here', hint: 'Eases into 0.3\u00d7 for a moment, then back', icon: 'fa-hourglass-half', run: () => this.insertHere(here, 0.3, 0.8) },
                { label: 'Rush through here', hint: 'Eases up to 4\u00d7 for a moment, then back', icon: 'fa-forward', run: () => this.insertHere(here, 4, 2) });
        }
        items.push({ heading: 'Whole clip' },
            { label: 'Slow motion in the middle', icon: 'fa-water', run: () => this.setCurve(middle(1, 0.35)) },
            { label: 'Fast, slow, fast', hint: 'For action: rush in, linger, rush out', icon: 'fa-bolt', run: () => this.setCurve(middle(3, 0.4)) },
            { label: 'Speed up', icon: 'fa-arrow-trend-up', run: () => this.setCurve([{ at: start, speed: 1 }, { at: end, speed: 4 }]) },
            { label: 'Slow down', icon: 'fa-arrow-trend-down', run: () => this.setCurve([{ at: start, speed: 1 }, { at: end, speed: 0.3 }]) },
            { label: 'Normal speed', icon: 'fa-rotate-left', run: () => this.setConstant(1) },
            { text: 'Or shape the yellow line: click it to add a point, drag points and lines, double-click a point to remove it.' });
        menu(anchor, items);
    }

    // A stretch of `length` source seconds around the playhead at another speed, with smooth ways in and out.
    insertHere(at, speed, length) {
        const { clip, curve } = this, ramp = 0.4;
        const from = Math.max(clip.start, at - ramp), to = Math.min(clip.end, at + length + ramp);
        const before = curve.speedAt(from), after = curve.speedAt(to);
        const points = [
            ...clip.speed.filter(p => p.at < from - 0.02),
            { at: from, speed: before }, { at: Math.max(from + 0.05, at), speed }, { at: Math.min(at + length, to - 0.05), speed }, { at: to, speed: after },
            ...clip.speed.filter(p => p.at > to + 0.02),
        ].filter((p, i, all) => !i || p.at > all[i - 1].at + 0.01);
        this.setCurve(points);
    }
}
