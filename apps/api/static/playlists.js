/* The pages /playlists (all playlists) and /playlists/<id> (one playlist, which doubles as the player's queue). */
(function () {
    'use strict';

    const { api, el, icon, plural, clock, toast } = PlaylistDialog;
    const $ = (id) => document.getElementById(id);
    const mediaUrl = (prefix, path) => `${prefix}/${path.split('/').map(encodeURIComponent).join('/')}`;
    const thumb = (hash) => el('img', { src: `/thumb/${hash}.gif`, alt: '', loading: 'lazy', draggable: 'false', onerror: (e) => e.target.remove() });
    const playlistId = decodeURIComponent(location.pathname.split('/')[2] || '');
    const MAX_COMPILE = 1000;

    function showProblem(err) {
        $('listView').hidden = $('detailView').hidden = true;
        $('problem').hidden = false;
        $('problem').replaceChildren(icon('fa-triangle-exclamation'),
            el('h2', {}, err.status === 404 ? 'Playlist not found' : 'Could not load this page'),
            el('p', {}, err.status === 404 ? 'It may have been deleted.' : err.message),
            el('p', {}, el('a', { class: 'btn', href: '/playlists' }, 'All playlists')));
    }

    // ------------------------------------------------------------ Name and description dialog

    let submitEdit = null;

    function openEdit({ title, button, name = '', description = '', save }) {
        $('editTitle').textContent = title;
        $('editSubmit').textContent = button;
        $('editName').value = name;
        $('editDescription').value = description;
        $('editMsg').textContent = '';
        submitEdit = save;
        $('editDialog').showModal();
        $('editName').select();
    }

    $('editForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        $('editSubmit').disabled = true;
        $('editMsg').textContent = '';
        try {
            await submitEdit({ name: $('editName').value, description: $('editDescription').value });
            $('editDialog').close();
        } catch (err) {
            $('editMsg').textContent = err.message;
        } finally {
            $('editSubmit').disabled = false;
        }
    });
    $('editCancel').addEventListener('click', () => $('editDialog').close());

    // ------------------------------------------------------------ All playlists

    function card(p) {
        const url = `/playlists/${encodeURIComponent(p.id)}`;
        const covers = p.cover_hashes.length === 4 ? p.cover_hashes : p.cover_hashes.slice(0, 1);
        return el('article', { class: 'pl-card' },
            el('a', { href: url },
                el('div', { class: `pl-cover${covers.length === 4 ? ' mosaic' : ''}` }, ...(covers.length ? covers.map(thumb) : [icon('fa-film')])),
                el('div', { class: 'pl-card-text' },
                    el('h2', { title: p.name }, p.name),
                    el('p', {}, `${plural(p.num_videos, 'video')} \u00b7 ${clock(p.duration)}`),
                    p.description ? el('p', { title: p.description }, p.description) : null)),
            p.num_videos ? el('a', { class: 'pl-card-play', href: `${url}?play=1`, title: 'Play', 'aria-label': `Play ${p.name}` }, icon('fa-play')) : null);
    }

    async function showAll() {
        const { items } = await api('GET');
        $('grid').replaceChildren(...items.map(card));
        $('gridEmpty').hidden = items.length > 0;
        $('listView').hidden = false;
        $('newBtn').addEventListener('click', () => openEdit({
            title: 'New playlist', button: 'Create',
            save: async (body) => { location.href = `/playlists/${encodeURIComponent((await api('POST', '', body)).id)}`; },
        }));
    }

    if (!playlistId) {
        showAll().catch(showProblem);
        return;
    }

    // ------------------------------------------------------------ One playlist: data

    const base = `/${encodeURIComponent(playlistId)}`;
    let playlist = null;
    let items = [];             // in playback order; `video` is null for unavailable ones
    const rows = new Map();     // item hash -> its <li>
    let dragging = false;
    let work = Promise.resolve();  // changes reach the server one after another, in order
    let orderTimer = null;

    const nameOf = (item) => item.video?.vid_title || ItemOps.baseName(item.path);
    const available = () => items.filter(item => item.video);
    const find = (hash) => items.find(item => item.hash === hash);

    // Resolves to whether it worked. After a failure the page shows what the server has.
    function change(action) {
        flushOrder();
        const result = work.then(action).then(() => true, async (err) => {
            toast(`Could not change the playlist: ${err.message}`, null, true);
            await load().catch(showProblem);
            return false;
        });
        work = result;
        return result;
    }

    const putOrder = () => api('PUT', `${base}/order`, { hashes: items.map(item => item.hash) });

    function flushOrder() {
        if (orderTimer === null) return;
        clearTimeout(orderTimer);
        orderTimer = null;
        change(putOrder);
    }

    function saveOrder(delay = 0) {
        clearTimeout(orderTimer);
        orderTimer = setTimeout(flushOrder, delay);
    }

    window.addEventListener('beforeunload', (e) => {
        if (orderTimer === null) return;
        flushOrder();
        e.preventDefault();
    });

    async function load() {
        playlist = await api('GET', base);
        items = playlist.items;
        rows.clear();
        renderHead();
        render();
    }

    // ------------------------------------------------------------ One playlist: list

    function renderHead() {
        document.title = `${playlist.name} \u00b7 Playlists`;
        $('name').textContent = playlist.name;
        $('description').textContent = playlist.description;
        $('description').hidden = !playlist.description;
    }

    function render() {
        const playable = available();
        const missing = items.length - playable.length;
        for (const item of items) if (!rows.has(item.hash)) rows.set(item.hash, buildRow(item));
        $('list').replaceChildren(...items.map(item => rows.get(item.hash)));
        items.forEach((item, i) => { rows.get(item.hash).querySelector('.pl-num').textContent = i + 1; });

        $('stats').textContent = [
            plural(items.length, 'video'), clock(playable.reduce((sum, item) => sum + item.video.duration, 0)),
            missing ? `${missing.toLocaleString()} unavailable` : null,
        ].filter(Boolean).join(' \u00b7 ');
        $('listEmpty').hidden = items.length > 0;
        for (const id of ['playBtn', 'shufflePlayBtn']) $(id).disabled = !playable.length;
        $('sortSelect').disabled = items.length < 2;
        $('compileBtn').disabled = playable.length < 2 || playable.length > MAX_COMPILE;
        $('projectBtn').disabled = !available().length || available().length > MAX_COMPILE;
        $('cleanBtn').hidden = !missing;
        $('cleanBtn').textContent = `Remove unavailable (${missing})`;
        renderPlayer();
    }

    function buildRow(item) {
        const { video } = item;
        const name = nameOf(item);
        const tool = (ico, label, onclick, optional) => el('button', {
            type: 'button', class: `btn-ghost btn-icon btn-sm${optional ? ' pl-optional' : ''}`, title: label, 'aria-label': `${label}: ${name}`, onclick,
        }, icon(ico));
        const folder = ItemOps.parentOf(item.path);
        const row = el('li', { class: `pl-row${video ? '' : ' unavailable'}` },
            el('button', {
                type: 'button', class: 'pl-grip', title: 'Drag, or use the arrow keys, to reorder', 'aria-label': `Reorder ${name}`,
                onpointerdown: (e) => startDrag(e, row),
                onkeydown: (e) => {
                    const by = { ArrowUp: -1, ArrowDown: 1 }[e.key];
                    if (!by) return;
                    e.preventDefault();
                    moveTo(item, items.indexOf(item) + by, 400);
                    e.target.focus();
                    row.scrollIntoView({ block: 'nearest' });
                },
            }, icon('fa-grip-vertical')),
            el('span', { class: 'pl-num' }),
            el('button', { type: 'button', class: 'pl-open', title: item.path, disabled: !video, onclick: () => play(item.hash) },
                el('span', { class: 'pl-thumb' }, icon(video ? 'fa-film' : 'fa-link-slash'), video?.thumb_exists ? thumb(item.hash) : null,
                    video ? el('span', {}, clock(video.duration)) : null),
                el('span', { class: 'pl-text' }, el('strong', {}, name),
                    el('small', {}, video ? [video.res_str, folder].filter(Boolean).join(' \u00b7 ') : `Unavailable \u00b7 last seen in ${folder}`))),
            el('span', { class: 'pl-tools' },
                tool('fa-angles-up', 'Move to the top', () => moveTo(item, 0), true),
                video ? tool('fa-plus', 'Add to another playlist', () => PlaylistDialog.open({ subject: name, paths: [item.path], hash: item.hash }), true) : null,
                video ? el('a', { class: 'btn btn-ghost btn-icon btn-sm pl-optional', href: mediaUrl('/page', folder), title: 'Show in its folder', 'aria-label': `Show ${name} in its folder` }, icon('fa-folder-open')) : null,
                tool('fa-xmark', 'Remove from this playlist', () => remove(item))));
        return row;
    }

    function moveTo(item, index, delay = 0) {
        const from = items.indexOf(item);
        if (index < 0 || index >= items.length || index === from) return;
        items.splice(from, 1);
        items.splice(index, 0, item);
        render();
        saveOrder(delay);
        $('announce').textContent = `${nameOf(item)}: position ${index + 1} of ${items.length}`;
    }

    // Pointer events rather than HTML drag and drop, which doesn't work on touch screens.
    function startDrag(event, row) {
        if (event.button !== 0 || dragging) return;
        event.preventDefault();
        event.currentTarget.focus();
        dragging = true;
        row.classList.add('dragging');
        $('list').classList.add('sorting');
        const before = items.map(item => item.hash).join();
        let y = event.clientY, frame = 0;
        const middle = (r) => { const b = r.getBoundingClientRect(); return b.top + b.height / 2; };
        // The dragged row stays in the document and its neighbors move around it: moving it would end a touch drag.
        const place = () => {
            while (row.previousElementSibling && y < middle(row.previousElementSibling)) row.after(row.previousElementSibling);
            while (row.nextElementSibling && y > middle(row.nextElementSibling)) row.before(row.nextElementSibling);
        };
        const tick = () => {
            // Scroll near the edges of the visible part of the list, which starts below a player stacked on top of it.
            const player = $('player').getBoundingClientRect();
            const stacked = !$('player').hidden && player.right > $('list').getBoundingClientRect().left;
            const top = Math.max(document.querySelector('.appbar').offsetHeight, stacked ? player.bottom : 0);
            const speed = y < top + 40 ? -10 : y > window.innerHeight - 40 ? 10 : 0;
            if (speed) { window.scrollBy(0, speed); place(); }
            frame = requestAnimationFrame(tick);
        };
        const onMove = (e) => { if (e.pointerId === event.pointerId) { y = e.clientY; place(); } };
        const onEnd = (e) => {
            if (e.pointerId !== event.pointerId) return;
            cancelAnimationFrame(frame);
            document.removeEventListener('pointermove', onMove);
            document.removeEventListener('pointerup', onEnd);
            document.removeEventListener('pointercancel', onEnd);
            dragging = false;
            row.classList.remove('dragging');
            $('list').classList.remove('sorting');
            const position = new Map([...$('list').children].map((node, i) => [node, i]));
            items.sort((a, b) => position.get(rows.get(a.hash)) - position.get(rows.get(b.hash)));
            if (items.map(item => item.hash).join() === before) return;
            render();
            saveOrder();
        };
        document.addEventListener('pointermove', onMove);
        document.addEventListener('pointerup', onEnd);
        document.addEventListener('pointercancel', onEnd);
        frame = requestAnimationFrame(tick);
    }

    async function remove(item) {
        const index = items.indexOf(item);
        items.splice(index, 1);
        render();
        if (!await change(() => api('POST', `${base}/items/remove`, { hashes: [item.hash] }))) return;
        toast(`Removed ${nameOf(item)}.`, item.video && {
            label: 'Undo',
            run: async () => {
                if (!await change(() => api('POST', `${base}/items`, { paths: [item.path] }))) return;
                items.splice(Math.min(index, items.length), 0, item);
                render();
                saveOrder();
            },
        });
    }

    $('cleanBtn').addEventListener('click', async () => {
        const gone = items.filter(item => !item.video);
        if (!confirm(`Remove ${plural(gone.length, 'unavailable video')} from this playlist?\n\nIf their library is only disconnected from the gallery for now, keep them: they come back with it.`)) return;
        items = available();
        render();
        await change(() => api('POST', `${base}/items/remove`, { hashes: gone.map(item => item.hash) }));
    });

    function shuffled(list) {
        const result = [...list];
        for (let i = result.length - 1; i > 0; i--) {
            const j = Math.floor(Math.random() * (i + 1));
            [result[i], result[j]] = [result[j], result[i]];
        }
        return result;
    }

    // Items without the value sorted by come last.
    function sortedBy(key, direction = 1) {
        return [...items].sort((a, b) => {
            const x = key(a), y = key(b);
            if (x == null || y == null) return Number(x == null) - Number(y == null);
            return direction * (typeof x === 'string' ? x.localeCompare(y, undefined, { numeric: true }) : x - y);
        });
    }

    const filmed = (item) => item.video && (item.video.created_ts ?? item.video.modified_ts);
    const ARRANGE = {
        name: () => sortedBy(nameOf),
        shortest: () => sortedBy(item => item.video?.duration),
        longest: () => sortedBy(item => item.video?.duration, -1),
        oldest: () => sortedBy(filmed),
        newest: () => sortedBy(filmed, -1),
        added: () => sortedBy(item => item.added_at),
        reverse: () => [...items].reverse(),
        random: () => shuffled(items),
    };

    $('sortSelect').addEventListener('change', (e) => {
        const before = items.map(item => item.hash);
        items = ARRANGE[e.target.value]();
        e.target.value = '';
        render();
        saveOrder();
        toast('Playlist rearranged.', {
            label: 'Undo',
            run: () => {
                const position = new Map(before.map((hash, i) => [hash, i]));
                items = sortedBy(item => position.get(item.hash));
                render();
                saveOrder();
            },
        });
    });

    // ------------------------------------------------------------ One playlist: other actions

    $('editBtn').addEventListener('click', () => openEdit({
        title: 'Edit playlist', button: 'Save', name: playlist.name, description: playlist.description,
        save: async (body) => {
            const { name, description } = await api('PATCH', base, body);
            playlist = { ...playlist, name, description };
            renderHead();
        },
    }));

    $('duplicateBtn').addEventListener('click', () => change(async () => {
        const copy = await api('POST', `${base}/duplicate`);
        toast(`Created ${copy.name}.`, { label: 'View', href: `/playlists/${encodeURIComponent(copy.id)}` });
    }));

    $('deleteBtn').addEventListener('click', async () => {
        if (!confirm(`Delete the playlist "${playlist.name}"? The videos themselves are kept.`)) return;
        if (!await change(() => api('DELETE', base))) return;
        closePlayer();
        writeProgress(null);
        location.href = '/playlists';
    });

    $('exportLink').href = `/api/playlists${base}/export.m3u8`;

    $('projectBtn').addEventListener('click', () => ProjectDialog.open({
        subject: playlist.name, name: playlist.name, paths: available().map(({ video }) => video.vid_path_rel),
    }));
    $('compileBtn').addEventListener('click', async () => {
        const clips = available().map(({ hash, video }) => ({
            path: video.disk_path, hash, title: video.file_name, duration: video.duration, resolution: video.res_str, created: video.created,
        }));
        // Only to find where the first video's folder stores new files, and to suggest a free file name; the job checks again.
        const page = await fetch(mediaUrl('/api/directory', ItemOps.parentOf(available()[0].path))).then(r => (r.ok ? r.json() : null), () => null);
        const taken = new Set(page ? [...page.vids, ...page.clips].map(v => v.file_name) : []);
        const folder = page?.disk_folder ?? ItemOps.parentOf(clips[0].path);
        ClipForm.openDialog({ clips, folder, taken, onQueued: (jobId) => JobsPanel.watch([jobId]) });
    });

    // ------------------------------------------------------------ Player

    const video = $('video');
    VideoSeek.attach(video);
    const REPEAT = ['off', 'all', 'one'];
    const PROGRESS_KEY = `mediatools.playlist.progress.${playlistId}`;
    const player = {
        hash: null,       // of the current video; it may since have been removed from the playlist
        index: 0,         // its place in the playback order, to know what follows once it is removed
        queue: [],        // playback order while shuffling
        shuffle: localStorage.getItem('playlistShuffle') === 'true',
        repeat: REPEAT.includes(localStorage.getItem('playlistRepeat')) ? localStorage.getItem('playlistRepeat') : 'off',
        subtitles: localStorage.getItem('videoSubtitlesEnabled') !== 'false',
        failures: 0,      // videos in a row that would not play
        skipTimer: null,
        savedAt: 0,
        startAt: 0,
    };

    // Hashes in playback order. A shuffled order is kept while the playlist changes around it.
    function order() {
        const playable = available().map(item => item.hash);
        if (!player.shuffle) return playable;
        const known = new Set(player.queue), current = new Set(playable);
        player.queue = [...player.queue.filter(hash => current.has(hash)), ...shuffled(playable.filter(hash => !known.has(hash)))];
        return player.queue;
    }

    // The place in the order of the video `by` steps away, or -1 at either end.
    function neighbor(hashes, by) {
        const at = hashes.indexOf(player.hash);
        const index = at >= 0 ? at + by : by > 0 ? player.index : player.index - 1;
        if (index >= 0 && index < hashes.length) return index;
        return player.repeat === 'all' && hashes.length ? (index < 0 ? hashes.length - 1 : 0) : -1;
    }

    function play(hash, startAt = 0) {
        const item = find(hash);
        if (!item?.video) return;
        clearTimeout(player.skipTimer);
        player.hash = hash;
        player.startAt = startAt;
        VideoTelemetry.start(video, { path: item.path, title: item.video.vid_title, player: 'playlist' });
        $('player').hidden = false;
        $('layout').classList.add('playing');
        $('nowTitle').textContent = item.video.vid_title;
        setInfo();
        const track = $('track');
        if (item.video.has_subtitles) track.src = mediaUrl('/subtitles', item.path);
        else track.removeAttribute('src');
        track.track.mode = player.subtitles ? 'showing' : 'hidden';
        video.src = mediaUrl('/video', item.path);
        video.defaultPlaybackRate = video.playbackRate = Number($('speedSelect').value);
        video.play().catch((err) => {
            // Some browsers don't start a page's first video without a click on it.
            if (err.name === 'NotAllowedError' && player.hash === hash) setInfo('Press play to start.');
        });
        writeProgress({ hash, time: startAt });
        renderPlayer();
        if (!dragging) rows.get(hash).scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        if ('mediaSession' in navigator) {
            navigator.mediaSession.metadata = new MediaMetadata({ title: item.video.vid_title, album: playlist.name });
        }
    }

    function start(shuffle) {
        setShuffle(shuffle, true);
        const [first] = order();
        if (first) play(first);
    }

    function step(by, automatic = false) {
        if (player.hash === null) return;
        const hashes = order();
        const index = neighbor(hashes, by);
        if (index >= 0) {
            const wrapped = by > 0 && index === 0 && hashes.length > 1;
            if (wrapped && player.shuffle) {  // another round in another order, not starting with what just played
                const [first, ...rest] = shuffled(hashes);
                player.queue = first === player.hash ? [...rest, first] : [first, ...rest];
                play(player.queue[0]);
            } else {
                play(hashes[index]);
            }
        } else if (automatic) {
            setInfo('End of the playlist.');
            writeProgress(null);
        }
    }

    function closePlayer() {
        if (player.hash === null) return;
        clearTimeout(player.skipTimer);
        savePosition();
        VideoTelemetry.end(video);
        player.hash = null;
        if (document.fullscreenElement) document.exitFullscreen();
        video.pause();
        video.removeAttribute('src');
        $('track').removeAttribute('src');
        video.load();
        $('player').hidden = true;
        $('layout').classList.remove('playing');
        renderPlayer();
    }

    function setInfo(problem = '') {
        const item = find(player.hash);
        $('nowInfo').classList.toggle('error', problem.startsWith('Can'));
        $('nowInfo').textContent = problem || (item ? [item.video.duration_str, item.video.res_str].filter(Boolean).join(' \u00b7 ') : 'Removed from this playlist');
    }

    function setShuffle(on, restart = false) {
        player.shuffle = on;
        localStorage.setItem('playlistShuffle', String(on));
        const playable = available().map(item => item.hash);
        const current = !restart && playable.includes(player.hash) ? [player.hash] : [];
        player.queue = on ? [...current, ...shuffled(playable.filter(hash => !current.includes(hash)))] : [];
        renderPlayer();
    }

    function renderPlayer() {
        for (const [hash, row] of rows) row.classList.toggle('current', hash === player.hash);
        rows.get(player.hash)?.querySelector('.pl-open').setAttribute('aria-current', 'true');
        for (const node of $('list').querySelectorAll('.pl-row:not(.current) [aria-current]')) node.removeAttribute('aria-current');

        if (player.hash !== null) {
            const hashes = order(), at = hashes.indexOf(player.hash);
            if (at >= 0) player.index = at;
            $('prevBtn').disabled = neighbor(hashes, -1) < 0;
            $('nextBtn').disabled = neighbor(hashes, 1) < 0;
        }
        const mode = (id, on, label) => {
            $(id).setAttribute('aria-pressed', String(on));
            $(id).setAttribute('aria-label', label);
            $(id).title = label;
        };
        mode('shuffleBtn', player.shuffle, player.shuffle ? 'Shuffle is on' : 'Shuffle is off');
        mode('repeatBtn', player.repeat !== 'off', { off: 'Repeat is off', all: 'Repeating the playlist', one: 'Repeating this video' }[player.repeat]);
        $('repeatBtn').querySelector('.pl-one').classList.toggle('on', player.repeat === 'one');
        const captioned = Boolean(find(player.hash)?.video?.has_subtitles);
        $('subtitlesBtn').disabled = !captioned;
        mode('subtitlesBtn', captioned && player.subtitles, !captioned ? 'This video has no subtitles' : player.subtitles ? 'Subtitles are on' : 'Subtitles are off');
        video.loop = player.repeat === 'one';

        const saved = readProgress();
        const resumable = player.hash === null && saved && find(saved.hash)?.video ? find(saved.hash) : null;
        $('resumeBtn').hidden = !resumable;
        if (resumable) $('resumeBtn').title = `Continue ${nameOf(resumable)} at ${clock(saved.time)}`;
    }

    // ---- Where playback stopped, remembered per playlist in this browser

    function readProgress() {
        try {
            return JSON.parse(localStorage.getItem(PROGRESS_KEY));
        } catch {
            return null;
        }
    }

    function writeProgress(value) {
        if (value) localStorage.setItem(PROGRESS_KEY, JSON.stringify(value));
        else localStorage.removeItem(PROGRESS_KEY);
        player.savedAt = performance.now();
    }

    function savePosition() {
        if (player.hash !== null && video.currentTime > 0 && !video.ended) writeProgress({ hash: player.hash, time: video.currentTime });
    }

    video.addEventListener('loadedmetadata', () => {
        if (player.startAt > 0 && player.startAt < video.duration - 1) video.currentTime = player.startAt;
        player.startAt = 0;
    });
    video.addEventListener('timeupdate', () => { if (performance.now() - player.savedAt > 5000) savePosition(); });
    video.addEventListener('pause', savePosition);
    window.addEventListener('pagehide', savePosition);
    video.addEventListener('playing', () => { player.failures = 0; setInfo(); });
    video.addEventListener('ended', () => step(1, true));
    video.addEventListener('error', () => {
        if (player.hash === null) return;
        player.failures++;
        const hashes = order();
        const more = neighbor(hashes, 1) >= 0 && player.failures < hashes.length;
        setInfo(`Can't play this video in the browser.${more ? ' Skipping it\u2026' : ''}`);
        clearTimeout(player.skipTimer);
        if (more) player.skipTimer = setTimeout(() => step(1, true), 3000);
    });

    $('playBtn').addEventListener('click', () => start(false));
    $('shufflePlayBtn').addEventListener('click', () => start(true));
    $('resumeBtn').addEventListener('click', () => {
        const saved = readProgress();
        if (saved) play(saved.hash, saved.time);
    });
    $('prevBtn').addEventListener('click', () => step(-1));
    $('back10Btn').addEventListener('click', () => VideoSeek.seekBy(video, -10));
    $('forward10Btn').addEventListener('click', () => VideoSeek.seekBy(video, 10));
    $('nextBtn').addEventListener('click', () => step(1));
    $('closeBtn').addEventListener('click', closePlayer);
    $('shuffleBtn').addEventListener('click', () => setShuffle(!player.shuffle));
    $('repeatBtn').addEventListener('click', () => {
        player.repeat = REPEAT[(REPEAT.indexOf(player.repeat) + 1) % REPEAT.length];
        localStorage.setItem('playlistRepeat', player.repeat);
        renderPlayer();
    });
    $('speedSelect').addEventListener('change', (e) => { video.defaultPlaybackRate = video.playbackRate = Number(e.target.value); });
    $('subtitlesBtn').addEventListener('click', () => {
        player.subtitles = !player.subtitles;
        localStorage.setItem('videoSubtitlesEnabled', String(player.subtitles));
        $('track').track.mode = player.subtitles ? 'showing' : 'hidden';
        renderPlayer();
    });

    document.addEventListener('keydown', (e) => {
        if (player.hash === null || e.ctrlKey || e.metaKey || e.altKey || document.querySelector('dialog[open]')) return;
        if (e.target.closest('input, select, textarea, .fp-modal, .cp-overlay')) return;
        const key = e.key.toLowerCase();
        if (key === 'n') step(1);
        else if (key === 'p') step(-1);
        else if (key === 'f') { if (document.fullscreenElement) document.exitFullscreen(); else video.requestFullscreen(); }
        else if (key === ' ' && !e.target.closest('button, a')) { if (video.paused) video.play().catch(() => {}); else video.pause(); }
        else return;
        e.preventDefault();
    });

    if ('mediaSession' in navigator) {
        navigator.mediaSession.setActionHandler('previoustrack', () => step(-1));
        navigator.mediaSession.setActionHandler('nexttrack', () => step(1));
    }

    load().then(() => {
        $('detailView').hidden = false;
        JobsPanel.mount();
        const params = new URLSearchParams(location.search);
        if (!params.has('play')) return;
        history.replaceState(null, '', location.pathname);  // so that a reload doesn't start over
        start(false);
    }).catch(showProblem);
})();
