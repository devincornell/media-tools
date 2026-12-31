/* Shared folder picker dialog.
 *
 *   FolderPicker.open({
 *     scope: 'gallery' | 'source' | 'server' | 'tree',  // which folders on disk to browse: the libraries, the
 *                                       // folders to move files from, or everything the server may use.
 *                                       // 'tree' browses the gallery's own folders instead, which have no absolute
 *                                       // path: `path` and `rel` are both the gallery path
 *     title: 'Choose a folder',
 *     start: '/abs/path',               // optional starting folder
 *     startRel: 'Library/folder',       // optional `<library>/<path>` to start at (scopes 'gallery' and 'tree')
 *     display: 'rel' | 'path',          // how the selection is shown (default: rel for gallery, path otherwise)
 *     note: (listing) => 'extra text',  // optional text appended to the selection line
 *     allowNewFolder: true,             // show a "New folder" button (scopes 'gallery' and 'tree'); nothing is created here:
 *                                       // onChoose gets a listing with virtual: true for a folder the caller must create
 *     onChoose: (listing) => {},        // receives the /api/fs/dirs listing of the chosen folder (Enter also chooses)
 *     pickVideo: true,                  // choose a video file instead: video files are listed under the folders,
 *                                       // clicking one calls onChoose(listing, video) with an /api/fs/dirs `videos` entry
 *   });
 */
(function () {
    const CSS = `
    .fp-modal { position: fixed; inset: 0; background: rgba(0,0,0,0.6); display: flex; align-items: center; justify-content: center; z-index: 1000; font-family: inherit; }
    .fp-hidden { display: none !important; }
    .fp-box { background: #161616; color: #fff; border: 1px solid rgba(255,255,255,0.1); border-radius: 12px; width: min(760px, 94vw); height: min(620px, 88vh); display: flex; flex-direction: column; font-size: 14px; }
    .fp-box button, .fp-box select { font: inherit; color: inherit; background: #202020; border: 1px solid rgba(255,255,255,0.1); border-radius: 8px; padding: 0.4rem 0.7rem; cursor: pointer; }
    .fp-box button:disabled { opacity: 0.4; cursor: default; }
    .fp-box button.fp-primary { background: #6366f1; border-color: #6366f1; }
    .fp-head, .fp-foot { padding: 0.75rem 1rem; display: flex; gap: 0.6rem; align-items: center; }
    .fp-head { border-bottom: 1px solid rgba(255,255,255,0.1); }
    .fp-foot { border-top: 1px solid rgba(255,255,255,0.1); }
    .fp-title { font-weight: 600; flex: 1; }
    .fp-filter { padding: 0.5rem 1rem; border-bottom: 1px solid rgba(255,255,255,0.1); }
    .fp-filter input { width: 100%; box-sizing: border-box; font: inherit; color: inherit; background: #202020; border: 1px solid rgba(255,255,255,0.1); border-radius: 8px; padding: 0.4rem 0.7rem; }
    .fp-filter input:focus { outline: none; border-color: #6366f1; }
    .fp-crumbs { padding: 0.5rem 1rem; font-size: 0.85rem; color: #a3a3a3; display: flex; flex-wrap: wrap; gap: 0.2rem; border-bottom: 1px solid rgba(255,255,255,0.1); }
    .fp-crumbs a { color: #fff; text-decoration: none; cursor: pointer; }
    .fp-crumbs a:hover { text-decoration: underline; }
    .fp-list { flex: 1; overflow: auto; }
    .fp-row { display: flex; align-items: center; gap: 0.6rem; padding: 0.35rem 1rem; cursor: pointer; font-size: 0.9rem; }
    .fp-row:nth-child(even) { background: #1b1b1b; }
    .fp-row:hover { background: #2a2a40; }
    .fp-row .fp-ico { color: #5aa9f6; width: 1.1rem; text-align: center; }
    .fp-row.fp-file .fp-ico { color: #a3a3a3; }
    .fp-row .fp-nm { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .fp-row .fp-meta { color: #a3a3a3; font-size: 0.78rem; white-space: nowrap; }
    .fp-row.fp-dot .fp-nm { color: #a3a3a3; }
    .fp-row.fp-locked .fp-ico { color: #f59e0b; }
    .fp-sel { flex: 1; font-size: 0.82rem; color: #a3a3a3; overflow-wrap: anywhere; }
    `;

    const state = { opts: null, listing: null, dom: null, labels: new Map() };

    const el = (tag, attrs = {}, ...kids) => {
        const n = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs)) {
            if (k === 'class') n.className = v;
            else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
            else n.setAttribute(k, v);
        }
        for (const c of kids) if (c != null) n.append(c instanceof Node ? c : String(c));
        return n;
    };

    function errorText(body, fallback) {
        if (!body || body.detail == null) return fallback;
        return typeof body.detail === 'string' ? body.detail : fallback;
    }

    function build() {
        if (state.dom) return state.dom;
        document.head.append(el('style', {}, CSS));
        const d = {
            title: el('span', { class: 'fp-title' }),
            root: el('select', { onchange: () => go(d.root.value) }),
            filter: el('input', {
                type: 'search', 'aria-label': 'Filter',
                autocomplete: 'off', spellcheck: 'false', oninput: () => state.listing && render(), onkeydown: filterKey,
            }),
            crumbs: el('div', { class: 'fp-crumbs' }),
            list: el('div', { class: 'fp-list' }),
            sel: el('span', { class: 'fp-sel' }),
            up: el('button', { type: 'button', onclick: () => state.listing?.parent && go(state.listing.parent) },
                el('i', { class: 'fas fa-arrow-up' }), ' Up'),
            newFolder: el('button', { type: 'button', title: 'Pick a new folder to create here', onclick: newFolder },
                el('i', { class: 'fas fa-folder-plus' }), ' New folder'),
            choose: el('button', { type: 'button', class: 'fp-primary', onclick: () => choose(null) }, 'Choose this folder'),
        };
        d.modal = el('div', { class: 'fp-modal fp-hidden', role: 'dialog', 'aria-modal': 'true', onclick: (e) => { if (e.target === d.modal) close(); } },
            el('div', { class: 'fp-box' },
                el('div', { class: 'fp-head' }, d.title, d.root,
                    el('button', { type: 'button', title: 'Close', onclick: close }, el('i', { class: 'fas fa-xmark' }))),
                el('div', { class: 'fp-filter' }, d.filter), d.crumbs, d.list,
                el('div', { class: 'fp-foot' }, d.sel, d.newFolder, d.up, el('button', { type: 'button', onclick: close }, 'Cancel'), d.choose)));
        document.body.append(d.modal);
        document.addEventListener('keydown', (e) => {
            if (d.modal.classList.contains('fp-hidden')) return;
            if (e.key === 'Escape') close();
            // Buttons and the root selector keep Enter for their own action.
            else if (e.key === 'Enter' && !e.shiftKey && !e.repeat && !e.isComposing && !e.target.closest('button, select')) {
                e.preventDefault();
                choose(null);
            }
        });
        state.dom = d;
        return d;
    }

    const matchesFilter = (x) => x.name.toLowerCase().includes(state.dom.filter.value.trim().toLowerCase());
    const visibleDirs = () => state.listing.dirs.filter(matchesFilter);
    const visibleVideos = () => (state.opts.pickVideo ? (state.listing.videos || []).filter(matchesFilter) : []);

    // Shift+Enter opens the folder when the filter has narrowed the list to one (plain Enter chooses the current folder,
    // or in video mode the only video left by the filter).
    function filterKey(e) {
        if (e.key !== 'Enter' || !e.shiftKey || !state.listing) return;
        const matches = visibleDirs();
        if (matches.length === 1 && matches[0].readable) go(matches[0].path);
    }

    function close() { state.dom?.modal.classList.add('fp-hidden'); }

    function choose(video) {
        if (!state.listing || !state.opts) return;
        if (state.opts.pickVideo && !video) {
            const videos = visibleVideos();
            if (videos.length !== 1) return;
            video = videos[0];
        }
        const cb = state.opts.onChoose;
        const listing = state.listing;
        close();
        cb?.(listing, video);
    }

    // Descends into a folder that doesn't exist yet; it is created by whatever uses the choice.
    function newFolder() {
        const L = state.listing;
        if (!L || L.rel == null) return;
        const input = prompt(`New folder inside ${L.rel || '.'}:`);
        if (input == null) return;
        const parts = input.split('/').map(p => p.trim()).filter(Boolean);
        if (!parts.length) return;
        if (parts.some(p => p === '.' || p === '..')) { alert('Use a plain folder name without "." or "..".'); return; }
        const existing = L.virtual ? null : L.dirs.find(x => x.name === parts[0]);
        if (existing && parts.length === 1) {
            if (existing.readable) go(existing.path);
            return;
        }
        state.dom.filter.value = '';
        state.listing = {
            ...L,
            path: `${L.path.replace(/\/+$/, '')}/${parts.join('/')}`,
            rel: [L.rel, ...parts].filter(Boolean).join('/'),
            parent: L.virtual ? L.parent : L.path,
            virtualDepth: (L.virtualDepth || 0) + parts.length,
            virtual: true,
            num_files: 0,
            dirs: [],
        };
        render();
    }

    function fmtSize(bytes) {
        const units = ['B', 'KB', 'MB', 'GB', 'TB'];
        let i = 0;
        while (bytes >= 1024 && i < units.length - 1) { bytes /= 1024; i++; }
        return `${bytes.toFixed(i ? 1 : 0)} ${units[i]}`;
    }

    const NO_ROOTS = {
        gallery: 'There are no libraries yet. Add one in Admin, under Libraries.',
        tree: 'There are no libraries yet. Add one in Admin, under Libraries.',
        source: 'There are no folders to move files from yet. Add them in Admin, under Worker.',
        server: 'No folders are available here.',
    };

    async function loadRoots() {
        const res = await fetch('/api/fs/roots');
        return res.ok ? await res.json() : [];
    }

    // The absolute path of a path on disk that starts with a library (`Library/folder`), or null if there is no such library.
    function absolutePath(roots, rel) {
        const [name, ...rest] = (rel || '').replace(/^\.?\/+/, '').split('/');
        const root = roots.find(r => r.scope === 'gallery' && r.name === name);
        return root ? [root.path.replace(/\/+$/, ''), ...rest].filter((p, i) => i === 0 || p).join('/') : null;
    }

    // A gallery folder in the shape of a listing of /api/fs/dirs.
    async function treeListing(path) {
        const res = await fetch(`/api/gallery/folders?${new URLSearchParams({ path })}`);
        const data = await res.json().catch(() => null);
        if (!res.ok) return { error: errorText(data, `HTTP ${res.status}`) };
        return { listing: {
            root: path.split('/')[0], path: data.path, rel: data.path, parent: data.parent, writable: true, num_files: data.files,
            dirs: data.folders.map(f => ({ ...f, readable: true, writable: true, num_files: f.files, has_subdirs: f.has_subfolders })),
        } };
    }

    async function go(path) {
        const d = build();
        if (state.opts.scope === 'tree') {
            const { listing, error } = await treeListing(path);
            if (error) { d.sel.textContent = error; return false; }
            d.filter.value = '';
            state.listing = listing;
            render();
            return true;
        }
        const params = new URLSearchParams({ scope: state.opts.scope });
        if (path) params.set('path', path);
        if (state.opts.pickVideo) params.set('videos', 'true');
        const res = await fetch(`/api/fs/dirs?${params}`);
        const data = await res.json().catch(() => null);
        if (!res.ok) {
            d.sel.textContent = errorText(data, `HTTP ${res.status}`);
            return false;
        }
        d.filter.value = '';
        state.listing = data;
        render();
        return true;
    }

    function dirMeta(x) {
        const files = x.readable ? `${x.num_files.toLocaleString()}${x.more_files ? '+' : ''} files` : 'no access';
        const link = x.is_symlink ? `\u2192 ${x.link_target} \u00b7 ` : '';
        return link + (x.writable ? files : `${files} \u00b7 read-only (owner: ${x.owner})`);
    }

    function render() {
        const d = state.dom, L = state.listing, o = state.opts;
        d.root.value = L.root;
        const crumbs = [el('a', { onclick: () => go(L.root), title: L.root }, state.labels.get(L.root) || L.root)];
        const rest = L.path.slice(L.root.length).split('/').filter(Boolean);
        const realCount = rest.length - (L.virtualDepth || 0);
        rest.forEach((part, i) => {
            const target = L.root.replace(/\/$/, '') + '/' + rest.slice(0, i + 1).join('/');
            crumbs.push(' / ', i < realCount ? el('a', { onclick: () => go(target) }, part) : el('span', {}, `${part} (new)`));
        });
        d.crumbs.replaceChildren(...crumbs);
        const shown = visibleDirs();
        const rows = shown.map(x => el('div', {
            class: `fp-row${x.name.startsWith('.') ? ' fp-dot' : ''}${x.writable ? '' : ' fp-locked'}`,
            title: x.path, onclick: () => x.readable && go(x.path),
        }, el('i', { class: `fas ${x.is_symlink ? 'fa-link' : x.writable ? 'fa-folder' : 'fa-folder-closed'} fp-ico` }),
           el('span', { class: 'fp-nm' }, x.name),
           el('span', { class: 'fp-meta' }, dirMeta(x)),
           x.has_subdirs ? el('i', { class: 'fas fa-chevron-right fp-meta' }) : null));
        for (const v of visibleVideos()) {
            rows.push(el('div', { class: 'fp-row fp-file', title: v.path, onclick: () => choose(v) },
                el('i', { class: 'fas fa-film fp-ico' }),
                el('span', { class: 'fp-nm' }, v.name),
                el('span', { class: 'fp-meta' }, fmtSize(v.size))));
        }
        const empty = o.pickVideo ? (L.dirs.length || (L.videos || []).length ? 'Nothing matches the filter.' : 'No subfolders or videos here')
            : L.virtual ? 'This new folder will be created when you choose it.'
            : L.dirs.length ? 'No folders match the filter.'
            : `No subfolders \u00b7 ${L.num_files.toLocaleString()} files here`;
        d.list.replaceChildren(...(rows.length ? rows : [el('div', { class: 'fp-row fp-meta' }, empty)]));
        d.up.disabled = !L.parent;
        d.choose.classList.toggle('fp-hidden', !!o.pickVideo);
        d.newFolder.classList.toggle('fp-hidden', !(o.allowNewFolder && ['gallery', 'tree'].includes(o.scope)));
        d.newFolder.disabled = !L.writable;
        const showPath = (o.display || (['gallery', 'tree'].includes(o.scope) ? 'rel' : 'path')) === 'path';
        let note = o.pickVideo ? `${showPath ? L.path : (L.rel || '.')} \u00b7 click a video to choose it`
            : `Selected: ${showPath ? L.path : (L.rel || '.')}${L.virtual ? ' (new folder)' : ''}`;
        if (!L.writable && !o.pickVideo && o.scope !== 'server') note += o.scope === 'source'
            ? ` \u00b7 \u26a0 the server can't delete files here (owner: ${L.owner}); the move would be refused`
            : ` \u00b7 \u26a0 read-only for the server (owner: ${L.owner})`;
        const extra = o.note?.(L);
        if (extra) note += ` \u00b7 ${extra}`;
        d.sel.textContent = note;
    }

    async function open(opts) {
        state.opts = { scope: 'gallery', title: 'Choose a folder', ...opts };
        const allRoots = await loadRoots();
        if (state.opts.scope === 'tree') {
            allRoots.push(...allRoots.filter(r => r.scope === 'gallery').map(r => ({ scope: 'tree', path: r.name, name: r.name })));
        }
        const scoped = allRoots.filter(r => r.scope === state.opts.scope);
        const roots = scoped.map(r => r.path);
        state.labels = new Map(scoped.map(r => [r.path, r.name || r.path]));
        if (!roots.length) { alert(NO_ROOTS[state.opts.scope]); return; }
        const d = build();
        d.title.textContent = state.opts.title;
        d.filter.placeholder = state.opts.pickVideo ? 'Filter folders and videos in this directory' : 'Filter folders in this directory';
        d.root.replaceChildren(...roots.map(r => el('option', { value: r, title: r }, state.labels.get(r))));
        d.root.classList.toggle('fp-hidden', roots.length < 2);
        d.modal.classList.remove('fp-hidden');
        d.filter.value = '';
        let start = state.opts.start || null;
        if (!start && state.opts.scope === 'tree') start = state.opts.startRel || roots[0];
        if (!start && state.opts.startRel !== undefined && state.opts.scope === 'gallery') {
            start = absolutePath(allRoots, state.opts.startRel) || roots[0];
        }
        if (!(await go(start))) await go(roots[0]);
        d.filter.focus();
    }

    window.FolderPicker = { open, close, loadRoots, absolutePath };
})();
