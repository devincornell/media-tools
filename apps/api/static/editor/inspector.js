/* Settings of what is selected: a clip, a piece of music, or else the whole project. */
import { button, clock, el, icon, iconButton, menu, newId, plural, toast } from './dom.js';
import { SpeedCurve } from './speed.js';
import { withDefaults } from './look.js';

export const FITS = [['contain', 'Black bars'], ['cover', 'Fill (crop)'], ['blur', 'Blurred sides']];

export class Inspector {
    constructor(root, store, catalog, actions) {
        Object.assign(this, { root, store, catalog, actions });
        this.info = new Map(catalog.effects.map(e => [e.kind, e]));
        this.graphs = new Map(catalog.graphs.map(g => [g.graph_id, g]));
        store.addEventListener('select', () => { this.root.scrollTop = 0; this.render(); });
        store.addEventListener('doc', (e) => { if (!e.detail.live) this.render(); });
        this.render();
    }

    render() {
        const focused = this.root.contains(document.activeElement) ? document.activeElement.dataset.key : null;
        const { store } = this, clip = store.current, music = store.currentMusic;
        this.root.replaceChildren(...(clip ? this.clip(clip) : music ? this.music(music) : this.project()));
        if (focused) this.root.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
    }

    // ------------------------------------------------------------ Controls

    head(title, sub) {
        return el('header', { class: 'in-head' }, el('h2', { title }, title), el('p', {}, sub));
    }

    section(title, link, ...content) {
        return el('section', { class: 'in-section' }, el('h3', {}, el('span', {}, title), link), ...content);
    }

    /* A slider that changes the project while it is dragged. `set(value)` changes the contents. Double-click resets it. */
    slider(key, label, value, { min, max, step = 1, initial = min, text }, set, target = null) {
        const out = el('output', {}, text(value));
        const live = (v) => { out.textContent = text(v); this.store.edit(target || this.store.doc, () => set(v), { live: true }); };
        const input = el('input', {
            type: 'range', min, max, step, value, 'aria-label': label, 'data-key': key, title: 'Double-click to reset',
            oninput: () => live(Number(input.value)),
            onchange: () => { if (this.store.before) this.store.commit(); },
            ondblclick: () => { input.value = initial; live(initial); if (this.store.before) this.store.commit(); },
        });
        return el('div', { class: 'in-row' }, el('span', {}, label), input, out);
    }

    select(key, label, value, options, set, target = null) {
        const input = el('select', { 'aria-label': label, 'data-key': key, onchange: () => this.store.edit(target || this.store.doc, () => set(input.value)) },
            ...options.map(([v, text]) => el('option', { value: v, selected: v === value }, text)));
        return el('div', { class: 'in-row wide' }, el('span', {}, label), input);
    }

    check(key, label, value, set, target = null) {
        const input = el('input', { type: 'checkbox', checked: value, 'data-key': key, onchange: () => this.store.edit(target || this.store.doc, () => set(input.checked)) });
        return el('label', { class: 'check' }, input, label);
    }

    volume(key, label, item, field, target) {
        return this.slider(key, label, Math.round(item[field] * 100), { min: 0, max: 200, initial: 100, text: v => `${v}%` }, (v) => { item[field] = v / 100; }, target);
    }

    fade(key, label, item, field, longest, target) {
        return this.slider(key, label, item[field], { min: 0, max: Math.max(1, Math.min(10, Math.round(longest * 5) / 10)), step: 0.1, text: v => (v ? `${v.toFixed(1)} s` : 'Off') }, (v) => { item[field] = v; }, target);
    }

    // Copies settings of a clip to all others.
    toAll(what, copy) {
        if (this.store.source || this.store.doc.clips.length < 2) return null;
        return button('Apply to all', () => {
            const clip = this.store.current;
            this.store.change((doc) => { for (const other of doc.clips) if (other !== clip) copy(clip, other); });
            toast(`${what} applied to all ${this.store.doc.clips.length} clips.`, { label: 'Undo', run: () => this.store.undo() });
        }, { class: 'in-link', title: `Use the same ${what.toLowerCase()} for every clip` });
    }

    // ------------------------------------------------------------ Clip

    clip(clip) {
        const { store } = this, video = store.videoOf(clip), item = store.source ? null : store.item(clip.id);
        const name = video?.file_name || clip.path.split('/').pop();
        const length = new SpeedCurve(clip.speed).map(clip.start, clip.end);
        const slow = length.pieces.some(p => (p.b - p.a) / p.output < 0.99);
        const sub = store.source ? 'Not in the timeline yet' : `Clip ${item.index + 1} of ${store.doc.clips.length} \u00b7 ${clock(length.duration, 1)}`;
        const add = button(' Add', () => this.addEffect(add, clip), { class: 'in-link' }, icon('fa-plus'));
        const effects = clip.effects.map((e, i) => this.effect(clip, e, i));
        return [
            this.head(name, sub),
            this.section('Effects', el('span', { class: 'in-links' }, clip.effects.length ? this.toAll('Effects', (from, to) => { to.effects = structuredClone(from.effects); }) : null, add),
                ...effects, effects.length ? null : el('p', { class: 'in-hint' }, 'Color, zoom, text, blur and your own ffstudio graphs.')),
            this.section('Sound', this.toAll('Sound', (from, to) => { to.volume = from.volume; to.muted = from.muted; }),
                video && !video.audio_codec ? el('p', { class: 'in-hint' }, 'This video has no sound.') : null,
                ...(video && !video.audio_codec ? [] : [
                    this.volume('volume', 'Volume', clip, 'volume', clip),
                    this.check('muted', 'Mute this clip', clip.muted, (v) => { clip.muted = v; }, clip),
                ])),
            this.section('Fade', this.toAll('Fades', (from, to) => { to.fade_in = from.fade_in; to.fade_out = from.fade_out; }),
                this.fade('fade_in', 'Fade in', clip, 'fade_in', length.duration, clip),
                this.fade('fade_out', 'Fade out', clip, 'fade_out', length.duration, clip)),
            this.section('Picture', this.toAll('Picture settings', (from, to) => { to.fit = from.fit; to.slow_motion = from.slow_motion; }),
                this.select('fit', 'Shape', clip.fit || '', [['', `Like the project (${FITS.find(f => f[0] === store.doc.frame.fit)[1].toLowerCase()})`], ...FITS], (v) => { clip.fit = v || null; }, clip),
                slow || clip.slow_motion !== 'repeat' ? this.select('slow_motion', 'Slow motion', clip.slow_motion, [
                    ['repeat', 'Original frames'], ['blend', 'Blend frames'], ['motion', 'Smooth motion (slow export)'],
                ], (v) => { clip.slow_motion = v; }, clip) : null,
                slow && clip.slow_motion !== 'repeat' ? el('p', { class: 'in-hint' }, 'Shown in the exported video, not in this preview.') : null),
        ];
    }

    addEffect(anchor, clip) {
        const add = (effect) => this.store.edit(clip, () => clip.effects.push({ id: newId(), graph_id: null, params: {}, enabled: true, ...effect }));
        const graphs = this.catalog.graphs.map(g => ({
            label: g.name, hint: g.description.slice(0, 90) || null, icon: 'fa-diagram-project', run: () => add({ kind: 'graph', graph_id: g.graph_id }),
        }));
        menu(anchor, [
            ...this.catalog.effects.map(e => ({ label: e.label, hint: e.hint, icon: e.icon, run: () => add({ kind: e.kind }) })),
            { heading: 'Your ffstudio graphs' }, ...graphs,
            ...(graphs.length ? [] : [{ text: 'Graphs with one video input and one output that you save in ffstudio appear here.' }]),
        ]);
    }

    effect(clip, effect, index) {
        const { store } = this, graph = effect.kind === 'graph' ? this.graphs.get(effect.graph_id) : null, info = this.info.get(effect.kind);
        const move = (to) => store.edit(clip, () => { clip.effects.splice(to, 0, ...clip.effects.splice(index, 1)); });
        const body = el('div', { class: 'fx-body' });
        const params = effect.kind === 'graph' ? {} : withDefaults(effect, info);
        for (const p of info?.params || []) {
            const key = `${effect.id}.${p.name}`, set = (v) => { effect.params = { ...effect.params, [p.name]: v }; };
            if (p.type === 'number') body.append(this.slider(key, p.label, params[p.name], { min: p.min, max: p.max, step: p.step, initial: p.default, text: v => `${v}${p.unit}` }, set, clip));
            else if (p.type === 'choice') body.append(this.select(key, p.label, params[p.name], p.options.map(o => [o.value, o.label]), set, clip));
            else body.append(this.textRow(key, p.label, params[p.name], '', (v) => set(v.replace(/[{}]/g, '')), clip));
        }
        for (const p of graph?.params || []) {
            const set = (v) => { const { [p.name]: _, ...rest } = effect.params; effect.params = v === '' ? rest : { ...rest, [p.name]: v }; };
            const row = this.textRow(`${effect.id}.${p.name}`, p.name, String(effect.params[p.name] ?? ''), p.default, set, clip);
            row.title = p.description;
            body.append(row);
        }
        if (effect.kind === 'graph' && !graph) body.append(el('p', { class: 'in-hint warn' }, 'This graph was deleted or changed so that it no longer has one input and one output. Remove it to export.'));
        if (graph?.warning) body.append(el('p', { class: 'in-hint warn' }, graph.warning));
        if (graph) body.append(el('a', { class: 'in-hint', href: `/studio?graph=${encodeURIComponent(graph.graph_id)}`, target: '_blank', rel: 'noopener' }, 'Open in ffstudio'));
        return el('div', { class: `fx${effect.enabled ? '' : ' off'}` },
            el('div', { class: 'fx-head' }, icon(graph || !info ? 'fa-diagram-project' : info.icon), el('span', {}, graph?.name || info?.label || 'Missing graph'),
                index ? iconButton('fa-arrow-up', 'Apply earlier', () => move(index - 1)) : null,
                iconButton(effect.enabled ? 'fa-eye' : 'fa-eye-slash', effect.enabled ? 'Turn off' : 'Turn on', () => store.edit(clip, () => { effect.enabled = !effect.enabled; })),
                iconButton('fa-xmark', 'Remove', () => store.edit(clip, () => { clip.effects.splice(index, 1); }))),
            body);
    }

    textRow(key, label, value, placeholder, set, target) {
        const input = el('input', {
            type: 'text', value, placeholder, maxlength: '500', 'aria-label': label, 'data-key': key,
            oninput: () => this.store.edit(target, () => set(input.value), { live: true }),
            onchange: () => { if (this.store.before) this.store.commit(); },
        });
        return el('div', { class: 'in-row wide' }, el('span', {}, label), input);
    }

    // ------------------------------------------------------------ Music and project

    music(m) {
        const file = this.store.audio.get(m.entry_id);
        return [
            this.head(file?.name || m.path.split('/').pop(), file ? 'Music' : 'Music \u00b7 this file can\u2019t be found'),
            this.section('Sound', null,
                this.volume('music.volume', 'Volume', m, 'volume'),
                this.fade('music.fade_in', 'Fade in', m, 'fade_in', 20),
                this.fade('music.fade_out', 'Fade out', m, 'fade_out', 20),
                this.volume('clip_volume', 'Clips\u2019 sound', this.store.doc, 'clip_volume'),
                el('p', { class: 'in-hint' }, 'Turn down the clips\u2019 sound to hear the music better.')),
            this.section('Position', null,
                this.check('music.loop', 'Repeat until the video ends', m.loop, (v) => { m.loop = v; }),
                el('p', { class: 'in-hint' }, `Uses ${clock(m.start, 1)} \u2013 ${clock(m.end, 1)} of the file, from ${clock(m.at, 1)} on. Drag it in the timeline to move it, or its ends to cut it.`)),
        ];
    }

    project() {
        const { doc, total } = this.store;
        const missing = this.store.items.filter(i => !this.store.videos.get(i.clip.hash)).length;
        return [
            this.head(this.store.name, doc.clips.length ? `${plural(doc.clips.length, 'clip')} \u00b7 ${clock(total, 1)}` : 'Empty project'),
            missing ? this.section('Missing videos', button('Remove them', () => this.store.change((d) => { d.clips = d.clips.filter(c => this.store.videos.has(c.hash)); }), { class: 'in-link' }),
                el('p', { class: 'in-hint warn' }, `${plural(missing, 'clip')} can\u2019t be found. Bring the files back, or remove the clips.`)) : null,
            this.section('Video', button('Change', () => this.actions.format(), { class: 'in-link' }),
                el('p', { class: 'in-hint' }, `${doc.frame.width}\u00d7${doc.frame.height}, ${doc.frame.fps} fps`),
                this.select('project.fit', 'Other shapes', doc.frame.fit, FITS, (v) => { doc.frame.fit = v; })),
            this.section('Sound', null, this.volume('clip_volume', 'Clips\u2019 sound', doc, 'clip_volume'),
                el('p', { class: 'in-hint' }, doc.music.length ? 'Select the music in the timeline to change its volume.' : 'Add music from the Music tab of the library.')),
            doc.clips.length ? el('section', { class: 'in-section' }, el('p', { class: 'in-hint' }, 'Select a clip in the timeline to change its look, sound and speed.')) : null,
        ].filter(Boolean);
    }
}
