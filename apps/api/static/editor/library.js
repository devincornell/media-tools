/* The gallery's videos and music, to pick from. Moving the mouse across a video skims through it. */
import { api, button, clock, el, frameUrl, icon, iconButton, loadPicture, toast, urlPath } from './dom.js';
import { DRAG_TYPE } from './timeline.js';

const SKIM_STEPS = 12;
const PLACE_KEY = 'editor.library.path';
const UPLOAD_KEY = 'editor.music.folder';
const AUDIO_TYPES = '.mp3,.m4a,.aac,.wav,.flac,.ogg,.opus,.wma,.aif,.aiff';

export class Library {
    constructor(root, store, actions) {
        Object.assign(this, { root, store, actions });
        this.tab = 'videos';
        const first = store.doc.clips[0]?.path;
        this.path = new URLSearchParams(location.search).get('path') || localStorage.getItem(PLACE_KEY) || first?.slice(0, first.lastIndexOf('/')) || '.';
        this.tabs = ['videos', 'music'].map(tab => el('button', { type: 'button', role: 'tab', onclick: () => this.setTab(tab) }, tab === 'videos' ? 'Videos' : 'Music'));
        this.search = el('input', { type: 'search', 'aria-label': 'Search', autocomplete: 'off', oninput: () => { clearTimeout(this.timer); this.timer = setTimeout(() => this.refresh(), 200); } });
        this.crumbs = el('nav', { class: 'lib-crumbs', 'aria-label': 'Folder' });
        this.list = el('div', { class: 'lib-list' });
        this.foot = el('div', { class: 'lib-foot' }, button(' Upload music\u2026', () => this.upload(), { class: 'btn-sm' }, icon('fa-upload')));
        root.append(el('div', { class: 'lib-tabs', role: 'tablist' }, ...this.tabs), el('div', { class: 'lib-search' }, this.search), this.crumbs, this.list, this.foot);
        this.player = new Audio();
        this.player.addEventListener('ended', () => this.listen(null));
        store.addEventListener('doc', (e) => { if (!e.detail.live) this.mark(); });
        store.addEventListener('select', () => this.mark());
        this.setTab('videos');
    }

    setTab(tab) {
        this.tab = tab;
        this.tabs.forEach((node, i) => node.setAttribute('aria-selected', String((i ? 'music' : 'videos') === tab)));
        this.search.value = '';
        this.search.placeholder = tab === 'videos' ? 'Search videos here and below' : 'Search music';
        this.foot.hidden = tab !== 'music';
        this.listen(null);
        this.list.replaceChildren();
        this.refresh();
    }

    async refresh() {
        const request = this.request = {};
        try {
            const query = this.search.value.trim();
            const result = this.tab === 'music' ? await api('GET', '/audio') : await this.browse(query);
            if (this.request !== request) return;
            if (this.tab === 'music') this.showMusic(result.items, query);
            else this.showVideos(result, query);
        } catch (error) {
            if (this.request === request) this.list.replaceChildren(el('p', { class: 'lib-note' }, error.message));
        }
    }

    async browse(query) {
        const get = (path) => api('GET', `/media?${new URLSearchParams({ path, query })}`);
        try {
            return await get(this.path);
        } catch (error) {
            // The folder of last time may be gone.
            if (error.status !== 404 || this.path === '.') throw error;
            this.path = '.';
            return get('.');
        }
    }

    go(path) {
        this.path = path;
        localStorage.setItem(PLACE_KEY, path);
        this.search.value = '';
        this.list.scrollTop = 0;
        this.refresh();
    }

    // ------------------------------------------------------------ Videos

    showVideos({ path, folders, videos, truncated }, query) {
        const parts = path === '.' ? [] : path.split('/');
        this.crumbs.replaceChildren(button('Libraries', () => this.go('.')),
            ...parts.flatMap((part, i) => ['/', button(part, () => this.go(parts.slice(0, i + 1).join('/')))]));
        // Pictures are only made for videos that are scrolled to.
        this.watcher?.disconnect();
        this.watcher = new IntersectionObserver((entries) => {
            for (const e of entries) if (e.isIntersecting) { this.watcher.unobserve(e.target); this.cards.find(c => c.node === e.target)?.load(); }
        }, { root: this.list, rootMargin: '200px' });
        this.cards = videos.map(v => this.card(v));
        const content = [
            ...(query ? [] : folders.map(f => button('', () => this.go(f.path), { class: 'lib-folder', title: f.name }, icon('fa-folder'), el('span', {}, f.name)))),
            el('div', { class: 'lib-grid' }, ...this.cards.map(c => c.node)),
        ];
        if (truncated) content.push(el('p', { class: 'lib-note' }, `Only the first ${videos.length} are shown. Search to find others.`));
        else if (!videos.length && (query || !folders.length)) content.push(el('p', { class: 'lib-note' }, query ? 'No videos match.' : 'There are no videos in this folder.'));
        this.list.replaceChildren(...content);
        this.mark();
    }

    card(video) {
        const at = Math.min(video.duration * 0.2, 10);
        const image = el('img', { alt: '', draggable: 'false' });
        const used = el('span', { class: 'lib-used' });
        const line = el('span', { class: 'skim' });
        line.hidden = true;
        const picture = el('div', { class: 'lib-pic' }, image, used, el('span', { class: 'lib-time' }, clock(video.duration, 0)), line);
        const node = el('div', { class: 'lib-video', draggable: 'true', tabindex: '0', role: 'button', title: `${video.file_name}\n${video.res_str} \u00b7 ${video.frame_rate_str} fps`, 'aria-label': `Open ${video.file_name}` },
            picture, el('span', { class: 'lib-name' }, video.file_name),
            iconButton('fa-plus', 'Add the whole video to the timeline', (e) => { e.stopPropagation(); this.actions.addWhole(video); }, { class: 'lib-add' }));
        let skimmed = null;
        picture.addEventListener('pointermove', (e) => {
            const box = picture.getBoundingClientRect(), step = Math.floor((e.clientX - box.left) / box.width * SKIM_STEPS);
            line.hidden = false;
            line.style.left = `${e.clientX - box.left}px`;
            if (step !== skimmed) { skimmed = step; loadPicture(image, frameUrl(video.hash, (step + 0.5) / SKIM_STEPS * video.duration, 160)); }
        });
        picture.addEventListener('pointerleave', () => { line.hidden = true; skimmed = null; loadPicture(image, frameUrl(video.hash, at, 160)); });
        // Where it was clicked is where it opens.
        node.addEventListener('click', (e) => {
            const box = picture.getBoundingClientRect(), part = e.detail && e.clientY < box.bottom ? (e.clientX - box.left) / box.width : 0;
            this.actions.open(video, video.duration < 3 ? 0 : Math.max(0, part) * video.duration);
        });
        node.addEventListener('keydown', (e) => { if (e.target === node && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); e.stopPropagation(); this.actions.open(video, 0); } });
        node.addEventListener('dragstart', (e) => { e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(video)); e.dataTransfer.effectAllowed = 'copy'; });
        this.watcher.observe(node);
        return { node, video, used, load: () => loadPicture(image, frameUrl(video.hash, at, 160)) };
    }

    // Which videos are used and which one is open.
    mark() {
        const counts = new Map();
        for (const c of this.store.doc.clips) counts.set(c.hash, (counts.get(c.hash) || 0) + 1);
        for (const { node, video, used } of this.cards || []) {
            const n = counts.get(video.hash) || 0;
            used.hidden = !n;
            used.textContent = n > 1 ? `\u2713 ${n}` : '\u2713';
            used.title = `Used ${n === 1 ? 'once' : `${n} times`} in this project`;
            node.classList.toggle('open', this.store.source?.video.hash === video.hash);
        }
    }

    // ------------------------------------------------------------ Music

    showMusic(files, query) {
        const words = query.toLowerCase().split(/\s+/);
        const found = files.filter(f => words.every(w => f.path.toLowerCase().includes(w)));
        this.crumbs.replaceChildren();
        this.songs = new Map();
        this.list.replaceChildren(...found.slice(0, 300).map(file => {
            const play = iconButton('fa-play', `Listen to ${file.name}`, () => this.listen(this.heard === file ? null : file));
            this.songs.set(file.entry_id, play);
            return el('div', { class: 'lib-song', title: file.path }, play,
                el('span', {}, file.name, el('small', {}, file.path.slice(0, file.path.lastIndexOf('/')))),
                iconButton('fa-plus', 'Add to the timeline', () => { this.listen(null); this.actions.addMusic(file); }));
        }));
        if (!found.length) this.list.append(el('p', { class: 'lib-note' }, files.length ? 'No music matches.' : 'There are no audio files in your libraries yet. Upload one below, or put some in a library folder and rescan it.'));
    }

    listen(file) {
        this.heard = file;
        this.player.pause();
        if (file) {
            this.player.src = `/file/${urlPath(file.path)}`;
            this.player.play().catch(() => toast('This browser can\u2019t play that file.', null, true));
        }
        for (const [id, node] of this.songs || []) node.firstChild.className = `fas ${file?.entry_id === id ? 'fa-stop' : 'fa-play'}`;
    }

    upload() {
        const input = el('input', { type: 'file', accept: AUDIO_TYPES, multiple: true });
        input.addEventListener('change', () => {
            const files = [...input.files];
            if (!files.length) return;
            window.FolderPicker.open({
                title: 'Where should the music be stored?', scope: 'gallery', startRel: localStorage.getItem(UPLOAD_KEY) || undefined, allowNewFolder: true,
                onChoose: (folder) => { localStorage.setItem(UPLOAD_KEY, folder.rel); this.send(files, folder.rel); },
            });
        });
        input.click();
    }

    async send(files, folder) {
        try {
            for (const [i, file] of files.entries()) {
                toast(`Uploading ${file.name} (${i + 1} of ${files.length})\u2026`);
                const response = await fetch(`/api/uploads/file?${new URLSearchParams({ dest: folder, path: file.name })}`, { method: 'PUT', body: file });
                // Already there: then it only has to be found by the scan.
                if (!response.ok && response.status !== 409) throw new Error((await response.json().catch(() => null))?.detail || `HTTP ${response.status}`);
            }
            const response = await fetch('/api/jobs/reindex', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: folder }) });
            const job = await response.json();
            if (!response.ok) throw new Error(job.detail);
            toast('Uploaded. Adding to the library\u2026');
            for (let status = 'queued'; ['queued', 'running'].includes(status);) {
                await new Promise(r => setTimeout(r, 1000));
                ({ status } = await (await fetch(`/v1/jobs/${job.job_id}`)).json());
            }
            toast('The music is ready to use.');
            if (this.tab === 'music') this.refresh();
        } catch (error) {
            toast(`Upload failed: ${error.message}`, null, true);
        }
    }
}
