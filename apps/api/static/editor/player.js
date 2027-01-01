/* Plays the project (or an opened source video) on a canvas.
 *
 * Each clip plays in a <video> element of its own whose playback rate follows the speed curve. The next clip is loaded and
 * positioned beforehand, so cuts are close to seamless. Music plays in <audio> elements that are kept in step.
 */
import { api, frameUrl, urlPath } from './dom.js';
import { drawClip, fadeAt, needsStill, shade } from './look.js';
import { SpeedCurve, clamp } from './speed.js';

const SLOTS = 3;
const MAX_CANVAS = 1280;
const MUSIC_DRIFT = 0.15;
const MIN_NATIVE_RATE = 0.0625;
const MAX_NATIVE_RATE = 16;
const outsideNativeRate = (speed) => speed < MIN_NATIVE_RATE || speed > MAX_NATIVE_RATE;

export class Player extends EventTarget {
    constructor(store, canvas, pool, effectInfo) {
        super();
        Object.assign(this, { store, canvas, pool, effectInfo });
        this.ctx = canvas.getContext('2d');
        this.playing = false;
        this.waiting = false;
        this.note = '';
        this.slots = Array.from({ length: SLOTS }, () => this.makeSlot());
        this.tracks = new Map();
        this.tick = this.tick.bind(this);
        this.peeking = null;  // { clip, at }: a moment shown while it is dragged to, outside of what is played

        store.addEventListener('position', (e) => { if (!e.detail.playing) { this.peeking = null; this.reposition(); } });
        store.addEventListener('select', () => { this.stop(); this.peeking = null; this.reposition(); });
        store.addEventListener('doc', (e) => {
            this.resize();
            if (!e.detail.live) this.peeking = null;
            if (this.playing && this.active && !store.source) this.active = store.item(this.active.clip.id);
            if (this.playing && !this.active) this.stop();
            this.reposition();
        });
        new ResizeObserver(() => { this.resize(); this.redraw(); }).observe(canvas.parentElement);
    }

    makeSlot() {
        const video = document.createElement('video');
        video.preload = 'auto';
        video.playsInline = true;
        video.disableRemotePlayback = true;
        const slot = { video, key: null, target: null, failed: false, used: 0, gain: null };
        const redraw = () => { if (!this.playing) this.redraw(); };
        video.addEventListener('loadeddata', redraw);
        video.addEventListener('seeked', () => {
            // Only the last of many quick moves of the playhead matters.
            if (slot.target !== null && Math.abs(slot.target - video.currentTime) > 0.01 && !this.isPlaying(slot)) video.currentTime = slot.target;
            else redraw();
        });
        video.addEventListener('error', () => { if (video.src) { slot.failed = true; redraw(); } });
        this.pool.append(video);
        return slot;
    }

    isPlaying(slot) { return this.playing && this.slot === slot; }

    // ------------------------------------------------------------ What is shown

    // The opened source video as if it was a project of one clip that isn't cut.
    sourceItem() {
        const { clip, video } = this.store.source;
        const map = new SpeedCurve([{ at: 0, speed: 1, shape: 'hold' }]).map(0, video.duration), curve = new SpeedCurve(clip.speed);
        // Positions are source times, but the marked part plays at the speed it will have.
        map.speedAt = (at) => (at >= clip.start && at < clip.end ? curve.speedAt(at) : 1);
        return { clip, map, t0: 0, t1: video.duration, isSource: true };
    }

    itemHere() {
        return this.store.source ? this.sourceItem() : this.store.itemAt(this.store.position);
    }

    slotFor(item) {
        const video = this.store.videoOf(item.clip);
        if (!video) return null;
        const key = `${item.clip.id}|${video.hash}`;
        let slot = this.slots.find(s => s.key === key);
        if (!slot) {
            // Prefer one that has the same file open, then the one that wasn't needed for the longest time.
            const free = this.slots.filter(s => !this.isPlaying(s)).sort((a, b) => a.used - b.used);
            const src = `/video/${urlPath(video.vid_path_rel)}?v=${encodeURIComponent(video.hash)}`;
            slot = free.find(s => s.src === src && !this.playing) || free[0];
            slot.key = key;
            slot.target = null;
            slot.video.pause();
            if (slot.src !== src) {
                slot.src = src;
                slot.failed = false;
                slot.video.src = src;
            }
        }
        slot.used = performance.now();
        return slot;
    }

    aim(slot, at) {
        slot.target = at;
        if (slot.video.readyState === 0) {
            slot.video.addEventListener('loadedmetadata', () => { if (slot.target !== null) slot.video.currentTime = slot.target; }, { once: true });
        } else if (!slot.video.seeking && Math.abs(slot.video.currentTime - at) > 0.001) {
            slot.video.currentTime = at;
        }
    }

    // Show the moment at the playhead.
    reposition() {
        const item = this.itemHere();
        if (this.playing && item) {
            const slot = this.slotFor(item);
            const at = item.map.toSource(this.store.position - item.t0);
            if (item.clip.id !== this.active?.clip.id || !slot || Math.abs(slot.video.currentTime - at) > 0.3) this.start(item, at);
            else this.active = item;
            return;
        }
        if (this.peeking || !item) { this.redraw(); return; }
        const slot = this.slotFor(item);
        if (slot) this.aim(slot, Math.min(item.map.toSource(this.store.position - item.t0), item.clip.end - (item.isSource ? 0 : 0.02)));
        this.redraw();
    }

    /* Show any moment of a clip's video, e.g. where its handle is dragged to. */
    peek(clip, at) {
        this.stop();
        this.peeking = { clip, at };
        const slot = this.slotFor({ clip });
        if (slot) this.aim(slot, at);
        this.redraw();
    }

    endPeek() {
        if (!this.peeking) return;
        this.peeking = null;
        this.reposition();
    }

    resize() {
        const { width, height } = this.store.doc.frame;
        const source = this.store.source?.video;
        const box = this.canvas.parentElement.getBoundingClientRect();
        const aspect = source ? this.sourceAspect(source) : width / height;
        const w = Math.max(32, Math.min(box.width - 16, (box.height - 16) * aspect)), h = w / aspect;
        this.canvas.style.width = `${w}px`;
        this.canvas.style.height = `${h}px`;
        const scale = Math.min(devicePixelRatio || 1, MAX_CANVAS / Math.max(w, h));
        const pw = Math.max(2, Math.round(w * scale)), ph = Math.max(2, Math.round(h * scale));
        if (this.canvas.width !== pw || this.canvas.height !== ph) { this.canvas.width = pw; this.canvas.height = ph; }
    }

    // As displayed: the index has the size before a phone video is rotated.
    sourceAspect(video) {
        const known = this.slots.find(s => s.key?.endsWith(`|${video.hash}`) && s.video.videoWidth)?.video;
        return known ? known.videoWidth / known.videoHeight : video.aspect || 16 / 9;
    }

    sizeOf(hash) {
        const known = this.slots.find(s => s.key?.endsWith(`|${hash}`) && s.video.videoWidth)?.video;
        return known ? [known.videoWidth, known.videoHeight] : null;
    }

    redraw() {
        const peek = this.peeking;
        const item = peek ? { clip: peek.clip } : this.itemHere();
        if (!item) {
            this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
            this.setNote('');
            return;
        }
        if (this.store.source) this.resize();
        const inside = peek ? 0 : this.store.position - item.t0;
        const at = peek ? peek.at : item.map.toSource(inside);
        const slot = this.slotFor(item);
        if (!slot) {
            shade(this.ctx, 1);
            this.setNote('This video can\u2019t be found. Its clip has to be removed before exporting.');
            return;
        }
        const raw = item.isSource || peek && this.store.source;
        const darkness = peek || raw ? 0 : fadeAt(item.clip, inside, item.map.duration);
        const clip = raw ? { ...item.clip, fit: 'contain' } : item.clip;
        if (slot.failed) this.drawFallback(clip, at, darkness);
        else if (slot.video.readyState >= 2) this.paint(slot.video, slot.video.videoWidth, slot.video.videoHeight, clip, darkness);
        if (this.playing) {
            this.setNote(slot.failed ? 'This browser can\u2019t play this format, so only pictures are shown. Exporting works.'
                : outsideNativeRate(item.map.speedAt(at)) ? 'This speed is outside browser playback limits, so the preview shows sampled frames without clip sound.'
                : needsStill(clip) ? 'Some effects only show when paused' : '');
        } else {
            this.setNote(slot.failed ? 'This browser can\u2019t play this format, but exporting works.' : '');
            this.showStill(clip, at, darkness);
        }
    }

    paint(source, w, h, clip, darkness) {
        drawClip(this.ctx, source, w, h, clip, this.store.doc.frame, this.effectInfo, darkness);
    }

    // Pictures from the server, for formats that the browser can't play.
    drawFallback(clip, at, darkness) {
        const url = frameUrl(clip.hash, Math.round(at * 2) / 2, 480);
        if (this.fallback?.url !== url) {
            const image = new Image();
            image.onload = () => { if (this.fallback?.next === url) { this.fallback = { url, image }; if (!this.playing) this.redraw(); } };
            this.fallback = { ...this.fallback, next: url };
            image.src = url;
        }
        const image = this.fallback?.image;
        if (image) this.paint(image, image.naturalWidth, image.naturalHeight, clip, darkness);
    }

    // Replace the picture by one with the effects that only ffmpeg can do.
    showStill(clip, at, darkness) {
        clearTimeout(this.stillTimer);
        if (!needsStill(clip)) return;
        // An opened video is shown in its own shape.
        const frame = this.store.source ? { ...this.store.doc.frame, width: Math.round(this.canvas.width / 2) * 2, height: Math.round(this.canvas.height / 2) * 2 } : this.store.doc.frame;
        const request = { clip, frame, at: Math.max(0, at), height: clamp(Math.round(this.canvas.height / 2) * 2, 64, 1080) };
        const key = JSON.stringify(request);
        const show = (bitmap) => {
            this.ctx.drawImage(bitmap, 0, 0, this.canvas.width, this.canvas.height);
            shade(this.ctx, darkness);
        };
        if (this.still?.key === key) { show(this.still.bitmap); return; }
        this.stillKey = key;
        this.stillTimer = setTimeout(async () => {
            try {
                const bitmap = await createImageBitmap(await api('POST', '/still', request));
                if (this.stillKey !== key || this.playing) return;
                this.still = { key, bitmap };
                show(bitmap);
            } catch (error) {
                if (this.stillKey === key && !this.playing) this.setNote(`Effect problem: ${error.message}`);
            }
        }, 250);
    }

    setNote(note) {
        if (note === this.note) return;
        this.note = note;
        this.dispatchEvent(new Event('note'));
    }

    // ------------------------------------------------------------ Playing

    toggle() {
        if (this.playing) this.stop();
        else this.play();
    }

    /* `until`: stop at this position, e.g. to check only the marked part of an opened video. */
    play(until = null) {
        this.peeking = null;
        const end = this.store.source ? this.store.source.video.duration : this.store.total;
        if (!end) return;
        if (this.store.position >= end - 0.03) this.store.seek(0);
        this.until = until;
        const item = this.itemHere();
        this.audio ||= new AudioContext();
        this.audio.resume();
        this.playing = true;
        this.start(item, item.map.toSource(this.store.position - item.t0));
        this.last = performance.now();
        requestAnimationFrame(this.tick);
        this.dispatchEvent(new Event('state'));
    }

    stop() {
        if (!this.playing) return;
        this.playing = false;
        this.waiting = false;
        this.active = null;
        for (const slot of this.slots) slot.video.pause();
        this.pauseMusic();
        this.dispatchEvent(new Event('state'));
        this.redraw();
    }

    start(item, at) {
        this.slot?.video.pause();
        this.active = item;
        this.slot = this.slotFor(item);
        if (this.slot && !this.slot.failed) {
            this.aim(this.slot, at);
            const rate = item.map.speedAt(at);
            this.slot.video.playbackRate = clamp(rate, MIN_NATIVE_RATE, MAX_NATIVE_RATE);
            this.connect(this.slot);
            if (outsideNativeRate(rate)) this.slot.video.pause();
            else this.slot.video.play().catch(() => {});
        }
        const next = this.store.source ? null : this.store.items[item.index + 1];
        if (next) {
            const slot = this.slotFor(next);
            if (slot && slot !== this.slot) this.aim(slot, next.clip.start);
        }
    }

    // Through a gain node, since an element's own volume can't go above 100%.
    connect(owner, element = owner.video) {
        if (owner.gain) return;
        owner.gain = this.audio.createGain();
        this.audio.createMediaElementSource(element).connect(owner.gain).connect(this.audio.destination);
    }

    tick(now) {
        if (!this.playing) return;
        requestAnimationFrame(this.tick);
        const passed = Math.min((now - this.last) / 1000, 0.5);
        this.last = now;
        const item = this.active, slot = this.slot, store = this.store;
        let position;
        const atOnClock = item.map.toSource(Math.min(item.map.duration, store.position - item.t0 + passed));
        const sampled = outsideNativeRate(item.map.speedAt(atOnClock));
        if (!slot || slot.failed) {
            position = store.position + passed;  // nothing to follow, so time just passes
        } else if (sampled) {
            position = Math.min(item.t1, store.position + passed);
            const { video } = slot, at = item.map.toSource(position - item.t0);
            video.pause();
            this.waiting = video.readyState < 2;
            if (!video.seeking && video.readyState >= 2 && Math.abs(video.currentTime - at) >= 1 / 30) this.aim(slot, at);
            slot.gain.gain.value = 0;
        } else {
            const { video } = slot;
            this.waiting = video.seeking || video.readyState < 3 && !video.ended;
            if (this.waiting) { this.pauseMusic(); return; }
            if (video.paused && !video.ended) video.play().catch(() => {});
            const at = video.currentTime;
            position = video.ended || at >= item.map.end - 0.005 ? item.t1 : item.t0 + item.map.toOutput(at);
            const rate = clamp(item.map.speedAt(at), MIN_NATIVE_RATE, MAX_NATIVE_RATE);
            // Every change of the rate can be heard, so tiny ones are skipped.
            if (Math.abs(rate / video.playbackRate - 1) > 0.02) video.playbackRate = rate;
            const { clip } = item;
            const level = item.isSource ? 1 : clip.muted ? 0 : clip.volume * store.doc.clip_volume * (1 - fadeAt(clip, position - item.t0, item.map.duration));
            slot.gain.gain.value = level;
        }
        if (this.until !== null && position >= this.until) {
            this.stop();
            store.seek(this.until);
            return;
        }
        store.seek(position, { playing: true });
        this.redraw();
        this.playMusic(position);
        if (position >= item.t1 - 0.001) {
            const next = item.isSource ? null : store.items[item.index + 1];
            if (next) this.start(next, next.clip.start);
            else { this.stop(); store.seek(item.t1); }
        }
    }

    // ------------------------------------------------------------ Music

    pauseMusic() {
        for (const track of this.tracks.values()) track.audio.pause();
    }

    playMusic(position) {
        if (this.store.source) return;
        const { music } = this.store.doc;
        for (const [id, track] of this.tracks) {
            if (!music.some(m => m.id === id)) { track.audio.pause(); track.audio.removeAttribute('src'); this.tracks.delete(id); }
        }
        for (const m of music) {
            const file = this.store.audio.get(m.entry_id);
            if (!file) continue;
            const length = Math.min(m.loop ? Infinity : m.end - m.start, this.store.total - m.at), local = position - m.at;
            let track = this.tracks.get(m.id);
            if (!track) {
                // Loaded a little before it is needed.
                if (local < -5 || local >= length) continue;
                const audio = new Audio(`/file/${urlPath(file.path)}`);
                audio.preload = 'auto';
                track = { audio, gain: null };
                this.tracks.set(m.id, track);
            }
            if (local < 0 || local >= length) { track.audio.pause(); continue; }
            this.connect(track, track.audio);
            const at = m.start + local % (m.end - m.start);
            if (track.audio.readyState && Math.abs(track.audio.currentTime - at) > MUSIC_DRIFT && !track.audio.seeking) track.audio.currentTime = at;
            track.gain.gain.value = m.volume * (1 - fadeAt(m, local, length));
            if (track.audio.paused) track.audio.play().catch(() => {});
        }
    }
}
