/* Shared form for compiling whole videos, in a chosen order, into one (the `compilation` job).
 *
 *   const form = ClipForm.create();       // form.node goes inside a class="ui" page or element
 *   form.setClips([{ path, title, duration, resolution, created, hash }], 'folder/for/output', takenNames);
 *   form.setRequest(params);              // refill from an earlier job's parameters
 *   form.problem()                        // why it can't be submitted yet, or null
 *   form.request()                        // body for POST /api/jobs/compilation
 *
 *   ClipForm.openDialog({ clips, folder, taken, onQueued: (jobId) => {} });   // the form in its own dialog
 *
 * Only `path` (a gallery path, `Library/folder/clip.mp4`) is needed for a clip. Needs picker.js; openDialog also needs itemops.js.
 */
(function () {
    const CSS = `
    .cp-overlay { position: fixed; inset: 0; z-index: 900; display: flex; align-items: flex-start; justify-content: center; padding: 4vh var(--s-4); overflow-y: auto; background: rgba(0, 0, 0, 0.6); }
    .cp-box { width: min(860px, 100%); margin: auto 0; padding: var(--s-5); background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-lg); box-shadow: var(--shadow-lg); }
    .cp-head { display: flex; align-items: center; justify-content: space-between; gap: var(--s-3); margin-bottom: var(--s-4); }
    .cp-head h2 { font-size: 18px; }
    .cp-foot { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-3); margin-top: var(--s-4); }
    .cp-msg { flex: 1; font-size: 13px; color: var(--danger); overflow-wrap: anywhere; }
    .cp-form { display: grid; gap: var(--s-4); }
    .cp-bar { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-2); }
    .cp-total { flex: 1; min-width: 9rem; font-weight: 600; }
    .cp-list { max-height: 44vh; margin: 0; padding: 0; overflow-y: auto; list-style: none; background: var(--bg); border: 1px solid var(--border); border-radius: var(--r-md); }
    .cp-empty { padding: var(--s-5); text-align: center; color: var(--text-2); }
    .cp-row { display: flex; align-items: center; gap: var(--s-3); padding: var(--s-2) var(--s-3); background: var(--surface); border-bottom: 1px solid var(--border); }
    .cp-row:last-child { border-bottom: none; }
    .cp-row.cp-dragging { background: var(--accent-soft); }
    .cp-list.cp-active { user-select: none; cursor: grabbing; }
    .ui .cp-grip { min-height: 44px; padding: 0 var(--s-2); color: var(--text-3); background: none; border-color: transparent; cursor: grab; touch-action: none; }
    .cp-num { width: 1.8rem; text-align: right; font-variant-numeric: tabular-nums; color: var(--text-2); }
    .cp-thumb { position: relative; display: grid; place-items: center; flex: none; width: 80px; height: 45px; overflow: hidden; color: var(--text-3); background: var(--surface-3); border-radius: var(--r-sm); }
    .cp-thumb img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
    .cp-info { flex: 1; min-width: 0; }
    .cp-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .cp-meta { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; color: var(--text-3); }
    .cp-tools { display: flex; gap: 2px; }
    .cp-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(13rem, 1fr)); gap: var(--s-3) var(--s-4); align-items: end; }
    .cp-grid .cp-wide { grid-column: 1 / -1; }
    .cp-grid input:not([type=checkbox]), .cp-grid select { width: 100%; min-width: 0; }
    .cp-field { display: flex; gap: var(--s-2); }
    .cp-form details > summary { margin-bottom: var(--s-3); color: var(--text-2); cursor: pointer; }
    .cp-checks { display: flex; flex-wrap: wrap; gap: var(--s-2) var(--s-5); }
    @media (max-width: 640px) { .cp-thumb, .cp-num { display: none; } .cp-row { gap: var(--s-1); padding: var(--s-1); } .cp-box { padding: var(--s-4); } }
    `;
    const PRESETS = [
        ['3840x2160', '4K landscape (3840 \u00d7 2160)'], ['1920x1080', '1080p landscape (1920 \u00d7 1080)'],
        ['1280x720', '720p landscape (1280 \u00d7 720)'], ['1080x1920', '1080p portrait (1080 \u00d7 1920)'],
    ];
    const QUALITIES = [['14', 'Maximum (very large file)'], ['18', 'High (visually lossless)'], ['23', 'Balanced (smaller file)']];

    let styled = false;
    const parentOf = (path) => path.split('/').slice(0, -1).join('/');
    const baseName = (path) => path.split('/').pop();
    const joinPath = (dir, name) => [dir && dir !== '.' ? dir : '', name].filter(Boolean).join('/');

    function el(tag, attrs = {}, ...kids) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs)) {
            if (v == null || v === false) continue;
            if (k === 'class') node.className = v;
            else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
            else node.setAttribute(k, v === true ? '' : v);
        }
        node.append(...kids.filter(kid => kid != null));
        return node;
    }
    const icon = (name) => el('i', { class: `fas ${name}`, 'aria-hidden': 'true' });
    const option = ([value, label], selected) => el('option', { value, selected: value === selected }, label);

    function clock(seconds) {
        const s = Math.round(seconds), pad = (n) => String(n).padStart(2, '0');
        const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
        return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
    }

    function create() {
        if (!styled) { document.head.append(el('style', {}, CSS)); styled = true; }
        let clips = [];
        const button = (label, ico, onclick, title) => el('button', { type: 'button', class: 'small', onclick, title }, icon(ico), ` ${label}`);

        const total = el('span', { class: 'cp-total', 'aria-live': 'polite' });
        const byName = button('Name', 'fa-arrow-down-a-z', () => sortBy(c => baseName(c.path)), 'Sort by file name');
        const byDate = button('Date', 'fa-calendar', () => sortBy(c => c.created), 'Sort by creation date, oldest first');
        const list = el('ol', { class: 'cp-list', 'aria-label': 'Clips in playback order' });
        const output = el('input', { type: 'text', placeholder: 'compilations/trip.mp4', spellcheck: 'false' });
        const size = el('select', { onchange: () => { custom.forEach(n => { n.hidden = size.value !== 'custom'; }); } },
            option(['first', 'Same as the first video']), option(['largest', 'Same as the largest video']),
            ...PRESETS.map(p => option(p)), option(['custom', 'Custom size\u2026']));
        const width = el('input', { type: 'number', value: '1920', min: '16', max: '7680', step: '2' });
        const height = el('input', { type: 'number', value: '1080', min: '16', max: '4320', step: '2' });
        const custom = [el('label', { hidden: true }, 'Width', width), el('label', { hidden: true }, 'Height', height)];
        const fps = el('input', { type: 'number', min: '1', max: '240', step: 'any', placeholder: 'Highest of the clips' });
        const quality = el('select', {}, ...QUALITIES.map(q => option(q, '18')));
        const check = (label, checked) => {
            const box = el('input', { type: 'checkbox', checked });
            return [box, el('label', { class: 'check' }, box, label)];
        };
        const [allowCopy, allowCopyLabel] = check('Skip re-encoding when all clips have the same format', true);
        const [cuda, cudaLabel] = check('Use CUDA');
        const [overwrite, overwriteLabel] = check('Overwrite existing output');

        const node = el('div', { class: 'cp-form' },
            el('div', { class: 'cp-bar' }, total,
                button('Add video\u2026', 'fa-plus', addVideo), byName, byDate,
                button('Reverse', 'fa-arrow-down-up-across-line', () => { clips.reverse(); render(); })),
            list,
            el('div', { class: 'cp-grid' },
                el('label', { class: 'cp-wide' }, 'Save as (library/folder/name.mp4)',
                    el('span', { class: 'cp-field' }, output, el('button', { type: 'button', onclick: browseOutput }, 'Browse\u2026'))),
                el('label', {}, 'Resolution', size), ...custom,
                el('label', {}, 'Frame rate', fps),
                el('label', {}, 'Quality', quality)),
            el('p', { class: 'hint' }, 'Every clip is used in full. Clips of a different shape get black bars; nothing is cropped.'),
            el('details', {}, el('summary', {}, 'Advanced options'),
                el('div', { class: 'cp-checks' }, allowCopyLabel, cudaLabel, overwriteLabel)));

        function sortBy(key) {
            clips = clips.map(clip => [clip, key(clip)])
                .sort(([, a], [, b]) => (!a || !b ? Number(!a) - Number(!b) : a.localeCompare(b, undefined, { numeric: true })))
                .map(([clip]) => clip);
            render();
        }

        function addVideo() {
            const last = clips[clips.length - 1];
            FolderPicker.open({
                scope: 'gallery', pickVideo: true, title: 'Add a video to the compilation',
                startRel: parentOf(last ? last.path : output.value.trim()),
                onChoose: (listing, video) => {
                    clips.push({ path: video.rel });
                    render();
                    list.lastElementChild.scrollIntoView({ block: 'nearest' });
                },
            });
        }

        function browseOutput() {
            const current = output.value.trim();
            const file = /\.mp4$/i.test(current) ? baseName(current) : 'compilation.mp4';
            FolderPicker.open({
                scope: 'gallery', title: 'Choose where to save the compilation', allowNewFolder: true,
                startRel: /\.mp4$/i.test(current) ? parentOf(current) : current,
                note: (listing) => `will save as ${joinPath(listing.rel, file)}`,
                onChoose: (listing) => { output.value = joinPath(listing.rel, file); },
            });
        }

        // Moves the clip and keeps keyboard focus on the same control of its row.
        function move(clip, by, control) {
            const from = clips.indexOf(clip), to = from + by;
            if (to < 0 || to >= clips.length) return;
            clips.splice(to, 0, ...clips.splice(from, 1));
            render();
            const row = list.children[to];
            const target = row.querySelector(`[data-control="${control}"]`);
            (target.disabled ? row.querySelector('.cp-grip') : target).focus();
            row.scrollIntoView({ block: 'nearest' });
        }

        // Pointer events rather than HTML drag and drop, which doesn't work on touch screens.
        function startDrag(event, row) {
            if (event.button !== 0) return;
            event.preventDefault();
            row.querySelector('.cp-grip').focus();
            row.classList.add('cp-dragging');
            list.classList.add('cp-active');
            let y = event.clientY, frame = 0;
            // The dragged row stays in the document and its neighbors move around it: moving it would end a touch drag.
            const place = () => {
                const middle = (r) => { const b = r.getBoundingClientRect(); return b.top + b.height / 2; };
                while (row.previousElementSibling && y < middle(row.previousElementSibling)) row.after(row.previousElementSibling);
                while (row.nextElementSibling && y > middle(row.nextElementSibling)) row.before(row.nextElementSibling);
            };
            const tick = () => {
                const box = list.getBoundingClientRect(), edge = 36;
                const speed = y < box.top + edge ? -8 : y > box.bottom - edge ? 8 : 0;
                if (speed) { list.scrollTop += speed; place(); }
                frame = requestAnimationFrame(tick);
            };
            const onMove = (e) => { if (e.pointerId === event.pointerId) { y = e.clientY; place(); } };
            const onEnd = (e) => {
                if (e.pointerId !== event.pointerId) return;
                cancelAnimationFrame(frame);
                document.removeEventListener('pointermove', onMove);
                document.removeEventListener('pointerup', onEnd);
                document.removeEventListener('pointercancel', onEnd);
                list.classList.remove('cp-active');
                clips = [...list.children].map(r => r.clip);
                render();
                list.children[clips.indexOf(row.clip)]?.querySelector('.cp-grip').focus();
            };
            document.addEventListener('pointermove', onMove);
            document.addEventListener('pointerup', onEnd);
            document.addEventListener('pointercancel', onEnd);
            frame = requestAnimationFrame(tick);
        }

        function renderRow(clip, i) {
            const name = clip.title || baseName(clip.path);
            const tool = (control, ico, label, onclick, disabled) => el('button', {
                type: 'button', class: 'btn-ghost btn-icon btn-sm', 'data-control': control, title: label, 'aria-label': `${label}: ${name}`, onclick, disabled,
            }, icon(ico));
            const meta = [clip.duration ? clock(clip.duration) : null, clip.resolution, clip.created, parentOf(clip.path) || null];
            const row = el('li', { class: 'cp-row', title: clip.path },
                el('button', {
                    type: 'button', class: 'cp-grip', 'data-control': 'grip', title: 'Drag, or use the arrow keys, to reorder',
                    'aria-label': `Reorder ${name}, position ${i + 1} of ${clips.length}`,
                    onpointerdown: (e) => startDrag(e, row),
                    onkeydown: (e) => {
                        const by = { ArrowUp: -1, ArrowDown: 1 }[e.key];
                        if (by) { e.preventDefault(); move(clip, by, 'grip'); }
                    },
                }, icon('fa-grip-vertical')),
                el('span', { class: 'cp-num' }, String(i + 1)),
                el('span', { class: 'cp-thumb' }, icon('fa-film'),
                    clip.hash ? el('img', { src: `/thumb/${clip.hash}.gif`, alt: '', loading: 'lazy', draggable: 'false', onerror: (e) => e.target.remove() }) : null),
                el('span', { class: 'cp-info' },
                    el('div', { class: 'cp-name' }, name),
                    el('div', { class: 'cp-meta' }, meta.filter(Boolean).join(' \u00b7 '))),
                el('span', { class: 'cp-tools' },
                    tool('up', 'fa-arrow-up', 'Move up', () => move(clip, -1, 'up'), i === 0),
                    tool('down', 'fa-arrow-down', 'Move down', () => move(clip, 1, 'down'), i === clips.length - 1),
                    tool('remove', 'fa-xmark', 'Remove from the compilation', () => { clips.splice(clips.indexOf(clip), 1); render(); })));
            row.clip = clip;
            return row;
        }

        function render() {
            const scroll = list.scrollTop;
            list.replaceChildren(...(clips.length ? clips.map(renderRow) : [el('li', { class: 'cp-empty' }, 'Add the videos to compile.')]));
            list.scrollTop = scroll;
            const known = clips.filter(c => c.duration);
            const length = known.reduce((sum, c) => sum + Number(c.duration), 0);
            total.textContent = `${clips.length} clip${clips.length === 1 ? '' : 's'}`
                + (known.length ? ` \u00b7 ${clock(length)}${known.length < clips.length ? '+' : ''} total` : '');
            byDate.disabled = !clips.some(c => c.created);
        }

        function setClips(items, folder = '', taken = new Set()) {
            clips = items.map(item => ({ ...item }));
            let name = 'compilation.mp4';
            for (let n = 2; taken.has(name); n++) name = `compilation_${n}.mp4`;
            output.value = clips.length ? joinPath(folder, name) : '';
            render();
        }

        function setRequest(p) {
            clips = (p.sources || []).map(path => ({ path }));
            output.value = p.output || '';
            const exact = `${p.width}x${p.height}`;
            size.value = p.resolution !== 'custom' ? (p.resolution || 'first') : PRESETS.some(([v]) => v === exact) ? exact : 'custom';
            if (p.width) width.value = p.width;
            if (p.height) height.value = p.height;
            size.dispatchEvent(new Event('change'));
            fps.value = p.fps ?? '';
            const crf = String(p.crf ?? 18);
            if (![...quality.options].some(o => o.value === crf)) quality.append(option([crf, `CRF ${crf}`]));
            quality.value = crf;
            allowCopy.checked = p.allow_copy ?? true;
            cuda.checked = Boolean(p.use_cuda);
            overwrite.checked = Boolean(p.overwrite);
            render();
        }

        function request() {
            const fixed = /^\d+x\d+$/.test(size.value) ? size.value.split('x').map(Number)
                : size.value === 'custom' ? [Number(width.value), Number(height.value)] : null;
            const path = output.value.trim();
            return {
                sources: clips.map(c => c.path),
                output: path && !/\.mp4$/i.test(path) ? `${path}.mp4` : path,
                resolution: fixed ? 'custom' : size.value,
                width: fixed ? fixed[0] : null, height: fixed ? fixed[1] : null,
                fps: fps.value === '' ? null : Number(fps.value),
                crf: Number(quality.value), allow_copy: allowCopy.checked, use_cuda: cuda.checked, overwrite: overwrite.checked,
            };
        }

        function problem() {
            if (clips.length < 2) return 'Add at least two videos.';
            if (!output.value.trim() || output.value.trim().endsWith('/')) return 'Enter a file name to save the compilation as.';
            const bad = [...(size.value === 'custom' ? [width, height] : []), fps].find(field => !field.checkValidity());
            return bad ? `${bad.closest('label').firstChild.textContent}: ${bad.validationMessage}` : null;
        }

        // Back to an empty form, whatever was changed.
        const reset = () => { setRequest({}); width.value = '1920'; height.value = '1080'; };

        render();
        return { node, setClips, setRequest, request, problem, reset };
    }

    function openDialog({ clips, folder = '', taken, onQueued }) {
        const form = create();
        form.setClips(clips, folder, taken);
        const opener = document.activeElement;
        const msg = el('div', { class: 'cp-msg', role: 'alert' });
        const submit = el('button', { type: 'submit', class: 'primary' }, 'Create compilation');
        const close = () => {
            document.removeEventListener('keydown', onKey, true);
            overlay.remove();
            opener?.focus?.();
        };
        // Capture phase, so it sees Escape before an open folder picker on top has closed itself.
        const onKey = (e) => {
            if (e.key !== 'Escape' || document.querySelector('.fp-modal:not(.fp-hidden)')) return;
            e.stopPropagation();
            close();
        };
        const overlay = el('div', {
            class: 'ui cp-overlay', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Compile clips',
            onkeydown: (e) => e.stopPropagation(),
        }, el('form', {
            class: 'cp-box', novalidate: true,
            onsubmit: async (e) => {
                e.preventDefault();
                msg.textContent = form.problem() || '';
                if (msg.textContent) return;
                submit.disabled = true;
                const { jobId, error } = await ItemOps.postJob('compilation', form.request());
                submit.disabled = false;
                if (error) { msg.textContent = error; return; }
                close();
                onQueued?.(jobId);
            },
        },
            el('div', { class: 'cp-head' }, el('h2', {}, icon('fa-film'), ' Compile clips'),
                el('button', { type: 'button', class: 'btn-ghost btn-icon', 'aria-label': 'Close', onclick: close }, icon('fa-xmark'))),
            form.node,
            el('div', { class: 'cp-foot' }, submit, el('button', { type: 'button', onclick: close }, 'Cancel'), msg)));
        document.addEventListener('keydown', onKey, true);
        document.body.append(overlay);
        form.node.querySelector('.cp-grip')?.focus();
    }

    window.ClipForm = { create, openDialog };
})();
