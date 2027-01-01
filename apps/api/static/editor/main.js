/* The video editor page: connects its parts, and defines what buttons and keys do. */
import { api, clock, dialog, el, icon, iconButton, loadWaveform, newId, toast, urlPath } from './dom.js';
import { Inspector, FITS } from './inspector.js';
import { Library } from './library.js';
import { Player } from './player.js';
import { Store, MIN_CLIP } from './store.js';
import { Timeline } from './timeline.js';
import { Trimmer } from './trimmer.js';

const $ = (id) => document.getElementById(id);
const FORMATS = [
    ['1920x1080', 'Landscape \u00b7 1080p'], ['3840x2160', 'Landscape \u00b7 4K'], ['1280x720', 'Landscape \u00b7 720p'],
    ['1080x1920', 'Portrait \u00b7 1080p'], ['1080x1080', 'Square'], ['1080x1350', 'Portrait 4:5'],
];
const RATES = [24, 25, 30, 50, 60];
const KEYS = [
    ['Space', 'Play or pause'], ['I / O', 'Start or end the clip at the playhead'], ['Enter', 'Add the marked part of the opened video'],
    ['S', 'Split the clip at the playhead'], ['Delete', 'Remove the selected clip, music or speed point'], ['D', 'Duplicate the selected clip or music'],
    ['\u2190 / \u2192', 'One frame back or forward (with Shift: one second)'], ['\u2191 / \u2193', 'Previous or next clip'], ['Home / End', 'Start or end'],
    ['[ / ]', 'Move the selected clip earlier or later'], ['Esc', 'Back to the timeline, or clear the selection'],
    ['Ctrl+Z', 'Undo (with Shift: redo)'], ['Ctrl+wheel', 'Zoom the timeline'], ['Alt', 'Hold while dragging to turn off snapping'],
];

async function start() {
    const id = decodeURIComponent(location.pathname.split('/')[2]);
    let view, catalog;
    try {
        [view, catalog] = await Promise.all([api('GET', `/projects/${encodeURIComponent(id)}`), api('GET', '/effects')]);
    } catch (error) {
        $('main').hidden = true;
        $('problem').hidden = false;
        $('problem').append(el('h2', {}, error.status === 404 ? 'This project doesn\u2019t exist' : 'The project could not be opened'), el('p', {}, error.message), el('p', {}, el('a', { class: 'btn', href: '/editor' }, 'All projects')));
        return;
    }

    const store = new Store(view);
    const effectInfo = new Map(catalog.effects.map(e => [e.kind, e]));
    const player = new Player(store, $('screen'), $('pool'), effectInfo);
    const actions = makeActions(store, player);
    const timeline = new Timeline($('timeline'), store, player, actions);
    const trimmer = new Trimmer($('trimmer'), store, player, actions);
    actions.timeline = timeline;
    actions.trimmer = trimmer;
    new Inspector($('inspector'), store, catalog, actions);
    new Library($('library'), store, actions);
    buildTransport(store, player, actions);
    buildBar(store, actions);
    bindKeys(store, player, actions);
    JobsPanel.mount({ onFinished: exported });

    if (store.doc.clips.length) actions.selectClip(store.doc.clips[0].id);
    player.resize();
    player.reposition();
    window.addEventListener('focus', () => store.catchUp());
    document.addEventListener('visibilitychange', () => { if (document.hidden) store.save(); });
    window.addEventListener('beforeunload', (e) => { if (store.dirty || store.request) { store.save(); e.preventDefault(); } });
}

function exported(item) {
    if (item.kind !== 'project') return;
    if (item.job.status === 'succeeded') toast(`${item.result.output.split('/').pop()} is ready.`, { label: 'Show in gallery', href: `/gallery-for/${urlPath(item.result.output)}` });
    else if (item.job.status === 'failed') toast(`The export failed: ${item.job.error_message}`, null, true);
}

// ---------------------------------------------------------------- What can be done

function makeActions(store, player) {
    const round = (v) => Number(v.toFixed(3));
    const actions = {
        open(video, at) {
            player.stop();
            if (store.source?.video.hash === video.hash) { store.seek(at); return; }
            store.openSource(video, at);
        },

        close() {
            player.stop();
            if (store.source) store.select(null);
        },

        /* Select a clip and put the playhead in it: at `at` (seconds in the finished video), or leave it if it already is. */
        selectClip(id, at) {
            store.select('clip', id);
            const item = store.item(id);
            if (at === null) return;
            if (at !== undefined) store.seek(Math.min(Math.max(at, item.t0), item.t1 - 0.001));
            else if (store.position < item.t0 || store.position >= item.t1) store.seek(item.t0);
        },

        addClips(clips, index = store.doc.clips.length) {
            const first = !store.doc.clips.length;
            store.change((doc) => {
                if (first) adoptFormat(doc, clips[0]);
                doc.clips.splice(index, 0, ...clips);
            });
            actions.timeline.reveal(clips[clips.length - 1].id, true);
        },

        addWhole(video, index) {
            store.videos.set(video.hash, video);
            actions.addClips([{
                id: newId(), hash: video.hash, path: video.vid_path_rel, start: 0, end: round(video.duration),
                speed: [{ at: 0, speed: 1, shape: 'smooth' }], slow_motion: 'repeat', volume: 1, muted: false, fade_in: 0, fade_out: 0, fit: null, effects: [],
            }], index);
        },

        // Adds the marked part, and marks the rest of the video so that the next part can be cut right away.
        addMarked() {
            const { source } = store;
            if (!source) return;
            const { clip, video } = source;
            store.videos.set(video.hash, video);
            actions.addClips([{ ...structuredClone(clip), id: newId(), start: round(clip.start), end: round(clip.end) }]);
            const rest = video.duration - clip.end > 0.5;
            Object.assign(clip, { start: rest ? clip.end : 0, end: video.duration, speed: [{ at: 0, speed: 1, shape: 'smooth' }] });
            store.emit('doc');
            if (!player.playing) store.seek(clip.start);
        },

        markIn() { actions.mark('start'); },
        markOut() { actions.mark('end'); },
        mark(edge) {
            const at = actions.trimmer.playheadTime(), { current: clip } = store;
            if (at === null || !clip) return;
            const end = store.videoOf(clip)?.duration ?? clip.end;
            // Marking a new start behind the old end begins a new part.
            const range = edge === 'start' ? [at, at > clip.end - MIN_CLIP ? end : clip.end] : [at < clip.start + MIN_CLIP ? 0 : clip.start, at];
            if (range[1] - range[0] < MIN_CLIP) return;
            store.edit(clip, () => { [clip.start, clip.end] = range.map(round); });
            if (!store.source) {
                const item = store.item(clip.id);
                store.seek(edge === 'start' ? item.t0 : Math.max(item.t0, item.t1 - 0.03));
            }
        },

        split() {
            if (store.source) return;
            const item = store.itemAt(store.position), at = item && round(item.map.toSource(store.position - item.t0));
            if (!item || at - item.clip.start < MIN_CLIP || item.clip.end - at < MIN_CLIP) { toast('Move the playhead to where the clip should be split.'); return; }
            const second = { ...structuredClone(item.clip), id: newId(), start: at, fade_in: 0 };
            store.change((doc) => {
                Object.assign(item.clip, { end: at, fade_out: 0 });
                doc.clips.splice(item.index + 1, 0, second);
            });
            actions.selectClip(second.id);
        },

        duplicate() {
            const { currentMusic: music } = store, item = store.source ? null : store.item(store.selection?.id);
            if (item) {
                const copy = { ...structuredClone(item.clip), id: newId() };
                store.change((doc) => { doc.clips.splice(item.index + 1, 0, copy); });
                actions.selectClip(copy.id);
            } else if (music) {
                const copy = { ...music, id: newId(), at: round(music.at + music.end - music.start) };
                store.change((doc) => { doc.music.push(copy); });
                store.select('music', copy.id);
            }
        },

        remove() {
            if (store.source || !store.selection) return;
            const { type, id } = store.selection;
            if (type === 'clip') {
                const { index } = store.item(id);
                store.change((doc) => { doc.clips.splice(index, 1); });
                const next = store.items[Math.min(index, store.items.length - 1)];
                if (next) { store.select('clip', next.clip.id); store.seek(next.t0); } else { store.select(null); store.seek(0); }
            } else {
                store.change((doc) => { doc.music = doc.music.filter(m => m.id !== id); });
                store.select(null);
            }
        },

        shift(by) {
            const item = store.source ? null : store.item(store.selection?.id), to = item ? item.index + by : -1;
            if (!item || to < 0 || to >= store.items.length) return;
            store.change((doc) => { doc.clips.splice(to, 0, ...doc.clips.splice(item.index, 1)); });
            store.seek(store.item(item.clip.id).t0);
            actions.timeline.reveal(item.clip.id);
        },

        step(by) {
            const item = store.source ? null : store.itemAt(store.position);
            const next = item && store.items[item.index + by];
            // Back goes to the start of this clip first.
            if (by < 0 && item && store.position - item.t0 > 0.3) store.seek(item.t0);
            else if (next) store.seek(next.t0);
            else if (item && by > 0) store.seek(store.total);
            const at = store.itemAt(store.position);
            if (at && store.selection) store.select('clip', at.clip.id);
        },

        async addMusic(file) {
            const wave = await loadWaveform('audio', file.entry_id);
            if (!wave?.peaks.length) { toast(`${file.name} can\u2019t be read.`, null, true); return; }
            store.audio.set(file.entry_id, file);
            const after = Math.max(0, ...store.doc.music.map(m => (m.loop ? 0 : m.at + m.end - m.start)));
            const track = {
                id: newId(), entry_id: file.entry_id, path: file.path, at: round(after < store.total ? after : 0),
                start: 0, end: round(wave.duration), loop: false, volume: 1, fade_in: 0, fade_out: 2,
            };
            store.change((doc) => { doc.music.push(track); });
            store.select('music', track.id);
        },

        format: () => formatDialog(store),
        export: () => exportDialog(store),
    };

    // A project takes the shape of its first video, unless the format was chosen before.
    function adoptFormat(doc, clip) {
        const video = store.videoOf(clip), { frame } = doc;
        if (!video || frame.width !== 1920 || frame.height !== 1080 || frame.fps !== 30) return;
        const size = player.sizeOf(video.hash) || (video.res_str.match(/^(\d+)x(\d+)$/) || []).slice(1).map(Number);
        const fps = parseFloat(video.frame_rate_str);
        if (size.length === 2) [frame.width, frame.height] = size.map(v => Math.min(7680, Math.max(64, Math.round(v / 2) * 2)));
        if (fps) frame.fps = RATES.find(r => fps <= r + 0.05) || 60;
    }
    return actions;
}

// ---------------------------------------------------------------- Top bar, transport, keys

function buildBar(store, actions) {
    const name = $('name');
    const show = () => {
        if (document.activeElement !== name) name.value = store.name;
        document.title = `${store.name} \u00b7 Video editor`;
        const { width, height, fps } = store.doc.frame;
        $('format').replaceChildren(icon('fa-display'), `${width}\u00d7${height} \u00b7 ${fps} fps`);
        $('undo').disabled = !store.undoStack.length;
        $('redo').disabled = !store.redoStack.length;
        $('export').disabled = !store.doc.clips.length;
        $('stageEmpty').hidden = !!store.source || store.doc.clips.length > 0;
        $('screen').hidden = !$('stageEmpty').hidden;
    };
    const saved = () => {
        const { state, message } = store.saving, node = $('saved');
        node.classList.toggle('error', state === 'error' || state === 'conflict');
        node.textContent = { saved: 'Saved', pending: 'Saving\u2026', saving: 'Saving\u2026', error: `Not saved: ${message}`, conflict: 'Changed in another window.' }[state];
        if (state === 'conflict') {
            node.append(el('button', { type: 'button', onclick: () => store.resolveConflict(false) }, 'Load that version'),
                el('button', { type: 'button', onclick: () => store.resolveConflict(true) }, 'Keep mine'));
        }
    };
    name.addEventListener('change', () => { store.rename(name.value.trim() || store.name); name.blur(); show(); });
    name.addEventListener('keydown', (e) => { if (e.key === 'Enter') name.blur(); if (e.key === 'Escape') { name.value = store.name; name.blur(); } });
    $('undo').addEventListener('click', () => store.undo());
    $('redo').addEventListener('click', () => store.redo());
    $('format').addEventListener('click', () => actions.format());
    $('export').addEventListener('click', () => actions.export());
    $('help').addEventListener('click', helpDialog);
    store.addEventListener('doc', (e) => { if (!e.detail.live) show(); });
    store.addEventListener('select', show);
    store.addEventListener('save', saved);
    show();
    saved();
}

function buildTransport(store, player, actions) {
    const ghost = { class: 'btn-ghost btn-icon btn-sm' };
    const time = el('span', { class: 'time' }), what = el('span', { class: 'what' });
    const play = iconButton('fa-play', 'Play (Space)', () => player.toggle(), { class: 'primary btn-icon play' });
    const part = iconButton('fa-repeat', 'Play only the marked part', () => { const { clip } = store.source; player.stop(); store.seek(clip.start); player.play(clip.end); }, ghost);
    const back = el('button', { type: 'button', class: 'btn-sm', onclick: () => actions.close() }, icon('fa-arrow-left'), 'Timeline');
    $('transport').append(time,
        iconButton('fa-backward-step', 'Previous clip (\u2191)', () => actions.step(-1), ghost),
        iconButton('fa-chevron-left', 'One frame back (\u2190)', () => nudge(store, player, -1), ghost), play,
        iconButton('fa-chevron-right', 'One frame forward (\u2192)', () => nudge(store, player, 1), ghost),
        iconButton('fa-forward-step', 'Next clip (\u2193)', () => actions.step(1), ghost), part, back, what);
    const show = () => {
        time.replaceChildren(el('b', {}, clock(store.position)), ` / ${clock(store.source ? store.source.video.duration : store.total)}`);
    };
    const mode = () => {
        const { source } = store;
        part.hidden = back.hidden = !source;
        what.textContent = source ? source.video.file_name : '';
        show();
    };
    const state = () => {
        play.firstChild.className = `fas ${player.playing ? 'fa-pause' : 'fa-play'}`;
        play.title = player.playing ? 'Pause (Space)' : 'Play (Space)';
    };
    player.addEventListener('state', state);
    player.addEventListener('note', () => { $('stageNote').textContent = player.note; $('stageNote').hidden = !player.note; });
    store.addEventListener('position', show);
    store.addEventListener('select', mode);
    store.addEventListener('doc', show);
    $('screen').addEventListener('click', () => player.toggle());
    mode();
}

function nudge(store, player, frames) {
    player.stop();
    store.seek(store.position + frames / store.doc.frame.fps);
}

function bindKeys(store, player, actions) {
    // Something used with the mouse gives the keyboard back, or Space would press it again instead of playing.
    const release = (e) => {
        const control = e.target.closest?.('button, input[type=range], input[type=checkbox], select');
        if (control && !control.closest('dialog, .fp-modal, .ed-menu')) control.blur();
    };
    document.addEventListener('click', (e) => { if (e.detail && !e.target.matches('select')) release(e); });
    document.addEventListener('change', (e) => { if (e.target.matches('select')) release(e); });
    document.addEventListener('keydown', (e) => {
        if (e.defaultPrevented || e.target.closest('dialog, .fp-modal') || document.querySelector('.fp-modal:not(.fp-hidden)')) return;
        const typing = e.target.matches('input:not([type=range], [type=checkbox]), textarea, select');
        const command = e.ctrlKey || e.metaKey, key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
        if (typing) return;
        if (command) {
            if (key === 'z') { e.preventDefault(); if (e.shiftKey) store.redo(); else store.undo(); }
            else if (key === 'y') { e.preventDefault(); store.redo(); }
            else if (key === 's') { e.preventDefault(); store.save(); }
            return;
        }
        if (e.altKey) return;
        // Sliders keep the arrow keys, and buttons that were reached with the keyboard Space and Enter.
        if (e.target.matches('[type=range]') && /^(Arrow|Home|End)/.test(key)) return;
        if ((key === ' ' || key === 'Enter') && e.target.matches('button:focus-visible, a, [type=checkbox]')) return;
        const run = {
            ' ': () => player.toggle(), i: actions.markIn, o: actions.markOut, Enter: actions.addMarked, s: actions.split, d: actions.duplicate,
            Delete: () => actions.trimmer.deletePoint() || actions.remove(), Backspace: () => actions.trimmer.deletePoint() || actions.remove(),
            ArrowLeft: () => nudge(store, player, e.shiftKey ? -store.doc.frame.fps : -1), ArrowRight: () => nudge(store, player, e.shiftKey ? store.doc.frame.fps : 1),
            ArrowUp: () => actions.step(-1), ArrowDown: () => actions.step(1), Home: () => store.seek(0), End: () => store.seek(Infinity),
            '[': () => actions.shift(-1), ']': () => actions.shift(1), '?': helpDialog,
            Escape: () => { if (store.source) actions.close(); else store.select(null); },
        }[key];
        if (!run) return;
        e.preventDefault();
        run();
    });
}

// ---------------------------------------------------------------- Dialogs

function helpDialog() {
    dialog('Keyboard shortcuts', [el('dl', { class: 'ed-keys' }, ...KEYS.flatMap(([keys, what]) => [
        el('dt', {}, ...keys.split(' / ').flatMap((k, i) => [i ? ' ' : '', el('kbd', {}, k)])), el('dd', {}, what),
    ]))], {});
}

function formatDialog(store) {
    const { frame } = store.doc, current = `${frame.width}x${frame.height}`;
    const known = FORMATS.some(([v]) => v === current), rates = [...new Set([...RATES, frame.fps])].sort((a, b) => a - b);
    const size = el('select', {}, ...(known ? [] : [[current, `Current \u00b7 ${frame.width}\u00d7${frame.height}`]]).concat(FORMATS).map(([v, label]) => el('option', { value: v, selected: v === current }, known || v !== current ? `${label} (${v.replace('x', '\u00d7')})` : label)));
    const fps = el('select', {}, ...rates.map(r => el('option', { value: r, selected: r === frame.fps }, `${r} frames per second`)));
    const fit = el('select', {}, ...FITS.map(([v, label]) => el('option', { value: v, selected: v === frame.fit }, label)));
    dialog('Video format', [el('label', {}, 'Size', size), el('label', {}, 'Frame rate', fps), el('label', {}, 'Videos of another shape', fit)], {
        submitLabel: 'Apply',
        submit: () => store.change((doc) => {
            const [width, height] = size.value.split('x').map(Number);
            doc.frame = { width, height, fps: Number(fps.value), fit: fit.value };
        }),
    });
}

function exportDialog(store) {
    const key = `editor.export.${store.id}`, last = JSON.parse(localStorage.getItem(key) || '{}');
    const firstVideo = store.videos.get(store.doc.clips.find(c => store.videos.has(c.hash))?.hash);
    const safe = store.name.replace(/[^\p{L}\p{N} ._()-]+/gu, '-').replace(/^[. ]+/, '').trim() || 'compilation';
    const name = el('input', { type: 'text', value: last.name || `${safe}.mp4`, required: true, autocomplete: 'off' });
    const folder = el('input', { type: 'text', value: last.folder || firstVideo?.disk_path.split('/').slice(0, -1).join('/') || '', required: true, autocomplete: 'off' });
    const browse = el('button', { type: 'button', onclick: () => {
        node.close();  // the picker would be behind the dialog
        window.FolderPicker.open({ title: 'Where should the video be saved?', scope: 'gallery', startRel: folder.value, allowNewFolder: true, onChoose: (chosen) => {
            localStorage.setItem(key, JSON.stringify({ ...last, name: name.value, folder: chosen.rel, quality: quality.value, cuda: cuda.checked }));
            exportDialog(store);
        } });
    } }, 'Browse\u2026');
    const quality = el('select', {}, ...[['good', 'Good'], ['best', 'Best (larger, slower)'], ['draft', 'Quick draft (small, to check the edit)']].map(([v, label]) => el('option', { value: v, selected: v === (last.quality || 'good') }, label)));
    const cuda = el('input', { type: 'checkbox', checked: !!last.cuda });
    const overwrite = el('input', { type: 'checkbox', checked: last.done === `${last.folder}/${last.name}` && !!last.done });
    const { width, height, fps } = store.doc.frame;
    const node = dialog('Export video', [
        el('p', { class: 'muted' }, `${clock(store.total, 1)} \u00b7 ${width}\u00d7${height} \u00b7 ${fps} fps. You can keep editing while it renders.`),
        el('label', {}, 'File name', name),
        el('label', {}, 'Folder', el('span', { class: 'ed-pair' }, folder, browse)),
        el('label', {}, 'Quality', quality),
        el('label', { class: 'check' }, cuda, 'Use the graphics card (NVIDIA)'),
        el('label', { class: 'check' }, overwrite, 'Replace the file if it exists'),
    ], {
        submitLabel: 'Export',
        submit: async () => {
            const file = /\.mp4$/i.test(name.value.trim()) ? name.value.trim() : `${name.value.trim()}.mp4`;
            const output = `${folder.value.trim().replace(/\/+$/, '')}/${file}`;
            if (!await store.save()) throw new Error('The latest changes could not be saved, so nothing was exported.');
            const job = await api('POST', `/projects/${store.id}/render`, { output, overwrite: overwrite.checked, quality: quality.value, use_cuda: cuda.checked, revision: store.revision });
            localStorage.setItem(key, JSON.stringify({ name: file, folder: folder.value.trim(), quality: quality.value, cuda: cuda.checked, done: output }));
            JobsPanel.watch([job.job_id]);
        },
    });
}

start();
