/* "Add to playlist" dialog, shared by the gallery and the playlist page.
 *
 *   PlaylistDialog.open({
 *       subject: 'clip.mp4',         // what is being added, for the heading
 *       paths: ['Library/a/b.mp4'],  // gallery paths of videos, or of folders to add every video in them
 *       hash: '...',                 // for a single video: lists its playlists checked, and allows removing it
 *       onAdded: () => {},           // after a batch was added and the dialog closed
 *   });
 *   PlaylistDialog.toast('Removed.', { label: 'Undo', run: () => {} });   // the action may also have an href
 *   await PlaylistDialog.api('GET', '/<id>');   // JSON of /api/playlists/<id>; throws an Error with the reason
 */
window.PlaylistDialog = (function () {
    const CSS = `
    .pl-dialog { width: min(440px, calc(100vw - 32px)); max-height: min(640px, calc(100dvh - 32px)); padding: 0; overflow: hidden; color: var(--text); background: var(--surface); border: 1px solid var(--border-strong); border-radius: var(--r-lg); box-shadow: var(--shadow-lg); }
    .pl-dialog[open] { display: flex; flex-direction: column; }
    .pl-dialog::backdrop { background: rgba(5, 6, 10, 0.72); }
    .pl-dialog-head { display: flex; align-items: flex-start; gap: var(--s-3); padding: var(--s-4) var(--s-4) var(--s-3); }
    .pl-dialog-head > div { flex: 1; min-width: 0; }
    .pl-dialog-head h2 { font-size: 17px; }
    .pl-dialog-head p { overflow: hidden; font-size: 13px; color: var(--text-2); text-overflow: ellipsis; white-space: nowrap; }
    .pl-dialog-list { flex: 1; min-height: 72px; margin: 0; padding: 0 var(--s-2); overflow-y: auto; list-style: none; border-block: 1px solid var(--border); }
    .pl-dialog-empty { padding: var(--s-5) var(--s-3); text-align: center; color: var(--text-2); }
    .ui .pl-choice { display: flex; flex-direction: row; align-items: center; justify-content: flex-start; gap: var(--s-3); width: 100%; min-height: 48px; margin: 2px 0; padding: var(--s-2); font: inherit; text-align: left; color: var(--text); background: none; border: none; border-radius: var(--r-md); cursor: pointer; }
    .ui .pl-choice:hover { background: var(--surface-hover); }
    .pl-choice > span { flex: 1; min-width: 0; }
    .pl-choice strong { display: block; overflow: hidden; font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
    .pl-choice small { color: var(--text-3); }
    .pl-choice > i { color: var(--text-3); }
    .pl-dialog-new { display: flex; gap: var(--s-2); padding: var(--s-3) var(--s-4) 0; }
    .pl-dialog-new input { flex: 1; min-width: 0; }
    .pl-dialog-foot { display: flex; align-items: center; gap: var(--s-3); padding: var(--s-3) var(--s-4) var(--s-4); }
    .pl-dialog-msg { flex: 1; font-size: 13px; color: var(--danger); overflow-wrap: anywhere; }
    .pl-toast { position: fixed; left: 50%; top: calc(var(--appbar-h) + var(--s-3)); z-index: 2300; display: flex; align-items: center; gap: var(--s-4); max-width: calc(100vw - 140px); padding: var(--s-3) var(--s-4); color: var(--text); background: var(--surface-3); border: 1px solid var(--border-strong); border-radius: var(--r-md); box-shadow: var(--shadow-lg); transform: translateX(-50%); }
    .pl-toast.error { border-color: var(--danger); }
    .pl-toast :is(a, button) { flex: none; min-height: 0; padding: 0; font: 600 14px var(--font); color: var(--accent-text); background: none; border: none; cursor: pointer; }
    `;
    let styled = false, toastNode = null, toastTimer = null;

    function el(tag, attrs = {}, ...kids) {
        if (!styled) {
            styled = true;
            document.head.append(el('style', {}, CSS));
        }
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
    const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;

    function clock(seconds) {
        const s = Math.round(seconds), pad = (n) => String(n).padStart(2, '0');
        const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
        return h ? `${h}:${pad(m)}:${pad(s % 60)}` : `${m}:${pad(s % 60)}`;
    }

    async function api(method, path = '', body) {
        const response = await fetch(`/api/playlists${path}`, {
            method,
            headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
            body: body === undefined ? undefined : JSON.stringify(body),
        });
        if (response.status === 204) return null;
        const data = await response.json().catch(() => null);
        if (response.ok) return data;
        const detail = Array.isArray(data?.detail) ? data.detail.map(d => d.msg).join('; ') : data?.detail;
        throw Object.assign(new Error(detail || `HTTP ${response.status}`), { status: response.status });
    }

    function toast(text, action = null, isError = false) {
        clearTimeout(toastTimer);
        toastNode?.remove();
        const close = () => { toastNode?.remove(); toastNode = null; };
        toastNode = el('div', { class: `pl-toast${isError ? ' error' : ''}`, role: isError ? 'alert' : 'status' }, el('span', {}, text));
        if (action?.href) toastNode.append(el('a', { href: action.href }, action.label));
        else if (action) toastNode.append(el('button', { type: 'button', onclick: () => { close(); action.run(); } }, action.label));
        document.body.append(toastNode);
        toastTimer = setTimeout(close, action ? 8000 : 5000);
    }

    function open({ subject, paths, hash = null, onAdded }) {
        const list = el('ul', { class: 'pl-dialog-list' }, el('li', { class: 'pl-dialog-empty' }, 'Loading\u2026'));
        const msg = el('div', { class: 'pl-dialog-msg', role: 'alert' });
        const name = el('input', { type: 'text', placeholder: 'New playlist name', 'aria-label': 'New playlist name', maxlength: '120', autocomplete: 'off' });
        const close = () => dialog.close();
        const url = (p) => `/playlists/${encodeURIComponent(p.id)}`;

        // One change at a time, so quick clicks can't overtake each other.
        async function run(action) {
            if (dialog.inert) return;
            const focused = document.activeElement;
            dialog.inert = true;
            msg.textContent = '';
            try {
                await action();
            } catch (err) {
                msg.textContent = err.message;
            } finally {
                dialog.inert = false;
                if (focused?.isConnected) focused.focus();
            }
        }

        function finish(playlist, added, present) {
            close();
            const dup = present ? ` (${present.toLocaleString()} already there)` : '';
            toast(added ? `Added ${plural(added, 'video')} to ${playlist.name}${dup}.` : `Already in ${playlist.name}.`, { label: 'View', href: url(playlist) });
            onAdded?.();
        }

        const add = (playlist) => run(async () => {
            const result = await api('POST', `/${playlist.id}/items`, { paths });
            finish(result.playlist, result.added, result.already_present);
        });

        const toggle = (playlist, box) => run(async () => {
            const wanted = box.checked;
            try {
                if (wanted) await api('POST', `/${playlist.id}/items`, { paths });
                else await api('POST', `/${playlist.id}/items/remove`, { hashes: [hash] });
            } catch (err) {
                box.checked = !wanted;
                throw err;
            }
        });

        function choice(playlist) {
            const text = el('span', {}, el('strong', {}, playlist.name),
                el('small', {}, `${plural(playlist.num_videos, 'video')} \u00b7 ${clock(playlist.duration)}`));
            if (!hash) return el('li', {}, el('button', { type: 'button', class: 'pl-choice', onclick: () => add(playlist) }, text, icon('fa-plus')));
            const box = el('input', { type: 'checkbox', checked: playlist.contains, onchange: () => toggle(playlist, box) });
            return el('li', {}, el('label', { class: 'pl-choice' }, box, text));
        }

        const form = el('form', {
            class: 'pl-dialog-new',
            onsubmit: (e) => {
                e.preventDefault();
                if (!name.value.trim()) { name.focus(); return; }
                run(async () => {
                    const playlist = await api('POST', '', { name: name.value, paths });
                    finish(playlist, playlist.num_videos, 0);
                });
            },
        }, name, el('button', { type: 'submit' }, 'Create and add'));

        const dialog = el('dialog', { class: 'ui pl-dialog', 'aria-label': `Add ${subject} to a playlist`, onclose: () => dialog.remove() },
            el('div', { class: 'pl-dialog-head' },
                el('div', {}, el('h2', {}, 'Add to playlist'), el('p', { title: subject }, subject)),
                el('button', { type: 'button', class: 'btn-ghost btn-icon btn-sm', 'aria-label': 'Close', onclick: close }, icon('fa-xmark'))),
            list, form,
            el('div', { class: 'pl-dialog-foot' }, msg, el('button', { type: 'button', onclick: close }, hash ? 'Done' : 'Cancel')));
        // Clicks and keys in the dialog aren't meant for the page or player behind it.
        for (const type of ['click', 'keydown']) dialog.addEventListener(type, (e) => e.stopPropagation());
        dialog.addEventListener('mousedown', (e) => {
            const box = dialog.getBoundingClientRect();
            const inside = e.clientX >= box.left && e.clientX <= box.right && e.clientY >= box.top && e.clientY <= box.bottom;
            if (e.target === dialog && !inside) close();
        });
        document.body.append(dialog);
        dialog.showModal();

        run(async () => {
            let items;
            try {
                ({ items } = await api('GET', hash ? `?contains=${encodeURIComponent(hash)}` : ''));
            } catch (err) {
                list.replaceChildren(el('li', { class: 'pl-dialog-empty' }, 'Could not load your playlists.'));
                throw err;
            }
            list.replaceChildren(...(items.length ? items.map(choice) : [el('li', { class: 'pl-dialog-empty' }, 'No playlists yet. Name your first one below.')]));
        }).then(() => { if (dialog.open) (list.querySelector('input, button') || name).focus(); });
    }

    return { open, toast, api, el, icon, plural, clock };
})();
