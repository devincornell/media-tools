/* The project being edited: its contents, what is selected, undo, and saving.
 *
 * Events: `doc` (contents changed; detail.live while something is being dragged), `select` (selection or opened video
 * changed), `position` (playhead moved), `save` (state of saving changed).
 */
import { api, newId } from './dom.js';
import { SpeedCurve } from './speed.js';

const UNDO_STEPS = 200;
const SAVE_DELAY = 700;
export const MIN_CLIP = 0.1;

export class Store extends EventTarget {
    constructor(view) {
        super();
        this.videos = new Map();
        this.audio = new Map();
        this.selection = null;  // { type: 'clip' | 'music', id }
        this.source = null;     // { clip, video }: a video opened from the library; `clip` isn't in the project yet
        this.position = 0;      // seconds in the finished video, or in the source video if one is open
        this.undoStack = [];
        this.redoStack = [];
        this.before = null;     // contents before the change in progress
        this.saving = { state: 'saved' };
        this.load(view);
    }

    load(view) {
        this.id = view.id;
        this.name = view.name;
        this.revision = view.revision;
        this.doc = view.doc;
        for (const [hash, video] of Object.entries(view.videos)) this.videos.set(hash, video);
        for (const [id, file] of Object.entries(view.audio)) this.audio.set(id, file);
        this.dirty = false;
        this.relayout();
    }

    emit(type, detail = {}) {
        this.dispatchEvent(new CustomEvent(type, { detail }));
    }

    // ------------------------------------------------------------ Layout

    relayout() {
        let at = 0;
        this.items = this.doc.clips.map((clip, index) => {
            const map = new SpeedCurve(clip.speed).map(clip.start, clip.end);
            const item = { clip, index, map, t0: at, t1: at + map.duration };
            at = item.t1;
            return item;
        });
        this.total = at;
    }

    itemAt(t) {
        return this.items.find(i => t < i.t1) || this.items[this.items.length - 1] || null;
    }

    item(id) {
        return this.items.find(i => i.clip.id === id) || null;
    }

    // ------------------------------------------------------------ Selection

    // The clip that the clip strip and the settings show: the opened video's, or the selected one.
    get current() {
        if (this.source) return this.source.clip;
        return this.selection?.type === 'clip' ? this.item(this.selection.id)?.clip || null : null;
    }

    get currentMusic() {
        return !this.source && this.selection?.type === 'music' ? this.doc.music.find(m => m.id === this.selection.id) || null : null;
    }

    videoOf(clip) {
        return this.source?.clip === clip ? this.source.video : this.videos.get(clip.hash) || null;
    }

    select(type, id) {
        const next = type ? { type, id } : null;
        if (!this.source && this.selection?.type === next?.type && this.selection?.id === next?.id) return;
        const leaving = this.source;
        this.source = null;
        this.selection = next;
        if (leaving) this.position = leaving.returnTo;
        this.emit('select');
    }

    openSource(video, at = 0) {
        const returnTo = this.source ? this.source.returnTo : this.position;
        this.source = {
            video, returnTo,
            clip: {
                id: newId(), hash: video.hash, path: video.vid_path_rel, start: 0, end: video.duration,
                speed: [{ at: 0, speed: 1, shape: 'smooth' }], slow_motion: 'repeat', volume: 1, muted: false,
                fade_in: 0, fade_out: 0, fit: null, effects: [],
            },
        };
        this.selection = null;
        this.position = at;
        this.emit('select');
    }

    seek(t, detail = {}) {
        this.position = Math.min(Math.max(0, t), this.source ? this.source.video.duration : this.total);
        this.emit('position', detail);
    }

    // ------------------------------------------------------------ Changes

    /* Change the contents with `edit(doc)`, as one step to undo. */
    change(edit) {
        this.begin();
        edit(this.doc);
        this.commit();
    }

    begin() {
        this.before ||= JSON.stringify(this.doc);
    }

    // After each change between begin() and commit().
    touch() {
        this.relayout();
        this.emit('doc', { live: true });
    }

    commit() {
        const before = this.before;
        this.before = null;
        this.relayout();
        if (before !== null && before !== JSON.stringify(this.doc)) {
            this.undoStack.push(before);
            if (this.undoStack.length > UNDO_STEPS) this.undoStack.shift();
            this.redoStack = [];
            this.changed();
        }
        this.emit('doc');
    }

    cancel() {
        if (this.before) this.doc = JSON.parse(this.before);
        this.before = null;
        this.relayout();
        this.emit('doc');
    }

    /* Change the current clip, whether it is in the project or not. */
    edit(clip, change, { live = false } = {}) {
        const inProject = this.source?.clip !== clip;
        if (inProject) this.begin();
        change(clip);
        if (live) this.touch();
        else if (inProject) this.commit();
        else this.emit('doc');
    }

    undo() { this.swap(this.undoStack, this.redoStack); }
    redo() { this.swap(this.redoStack, this.undoStack); }

    swap(from, to) {
        if (this.before || !from.length) return;
        to.push(JSON.stringify(this.doc));
        this.doc = JSON.parse(from.pop());
        this.relayout();
        if (this.selection && !(this.selection.type === 'clip' ? this.item(this.selection.id) : this.currentMusic)) this.selection = null;
        this.changed();
        this.emit('doc');
        this.emit('select');
        if (!this.source) this.seek(this.position);
    }

    rename(name) {
        if (name === this.name) return;
        this.name = name;
        this.changed();
    }

    // ------------------------------------------------------------ Saving

    changed() {
        this.dirty = true;
        if (this.saving.state !== 'conflict') this.setSaving({ state: 'pending' });
        clearTimeout(this.timer);
        this.timer = setTimeout(() => this.save(), SAVE_DELAY);
    }

    setSaving(saving) {
        this.saving = saving;
        this.emit('save');
    }

    /* Save now; resolves to whether everything is stored. Runs one request at a time. */
    async save() {
        clearTimeout(this.timer);
        while (this.request) await this.request;
        if (this.saving.state === 'conflict') return false;
        if (!this.dirty) return true;
        this.request = this.send();
        try {
            await this.request;
        } finally {
            this.request = null;
        }
        return !this.dirty;
    }

    async send() {
        this.dirty = false;
        this.setSaving({ state: 'saving' });
        // While something is being dragged, what it was before is what counts.
        const doc = this.before ? JSON.parse(this.before) : this.doc;
        if (this.before) this.dirty = true;
        try {
            const { revision } = await api('PUT', `/projects/${this.id}`, { name: this.name, doc, revision: this.revision });
            this.revision = revision;
            this.setSaving({ state: this.dirty ? 'pending' : 'saved' });
        } catch (error) {
            this.dirty = true;
            this.setSaving({ state: error.status === 409 ? 'conflict' : 'error', message: error.message });
            // The server may be restarting; a refused document won't be accepted later either.
            if (!error.status || error.status >= 500) this.timer = setTimeout(() => this.save(), 5000);
        }
    }

    /* Take the stored version, dropping changes here (keepMine = false), or replace it with this one. */
    async resolveConflict(keepMine) {
        const view = await api('GET', `/projects/${this.id}`);
        if (keepMine) {
            this.revision = view.revision;
            this.saving = { state: 'pending' };
            this.dirty = true;
            await this.save();
            return;
        }
        this.load(view);
        this.undoStack = [];
        this.redoStack = [];
        this.selection = null;
        this.setSaving({ state: 'saved' });
        this.emit('doc');
        this.emit('select');
        this.seek(this.position);
    }

    // Clips can be added from the gallery while the editor is open in another tab.
    async catchUp() {
        if (this.dirty || this.request || this.before || this.saving.state !== 'saved') return;
        const view = await api('GET', `/projects/${this.id}`).catch(() => null);
        if (!view || view.revision === this.revision || this.dirty || this.request || this.before) return;
        await this.resolveConflict(false);
    }
}
