/* "Edit in a project" dialog of the gallery and the playlist page: makes clips of whole videos in a video project.
 *
 *   ProjectDialog.open({
 *       subject: 'clip.mp4',         // what is being added, for the heading
 *       paths: ['Library/a/b.mp4'],  // gallery paths of videos, or of folders to add every video in them
 *       name: 'Trip',                // suggested name of a new project (optional)
 *       onAdded: () => {},           // after they were added to a project that stays closed
 *   });
 * Needs playlistdialog.js, whose look it shares.
 */
window.ProjectDialog = (function () {
    const { el, icon, plural, clock, toast } = window.PlaylistDialog;

    async function api(method, path, body) {
        const response = await fetch(`/api/editor/projects${path}`, {
            method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined,
        });
        const data = await response.json().catch(() => null);
        if (response.ok) return data;
        throw new Error(typeof data?.detail === 'string' ? data.detail : `HTTP ${response.status}`);
    }
    const url = (project) => `/editor/${encodeURIComponent(project.id)}`;

    function open({ subject, paths, name: suggested = '', onAdded }) {
        const list = el('ul', { class: 'pl-dialog-list' }, el('li', { class: 'pl-dialog-empty' }, 'Loading\u2026'));
        const msg = el('div', { class: 'pl-dialog-msg', role: 'alert' });
        const name = el('input', { type: 'text', value: suggested, placeholder: 'New project name', 'aria-label': 'New project name', maxlength: '120', autocomplete: 'off' });

        async function run(action) {
            if (dialog.inert) return;
            dialog.inert = true;
            msg.textContent = '';
            try { await action(); } catch (error) { msg.textContent = error.message; } finally { dialog.inert = false; }
        }
        const add = (project) => run(async () => {
            const result = await api('POST', `/${project.id}/clips`, { paths });
            dialog.close();
            toast(`Added ${plural(result.added, 'clip')} to ${project.name}.`, { label: 'Open', href: url(project) });
            onAdded?.();
        });
        const choice = (project) => el('li', {}, el('button', { type: 'button', class: 'pl-choice', onclick: () => add(project) },
            el('span', {}, el('strong', {}, project.name), el('small', {}, `${plural(project.num_clips, 'clip')} \u00b7 ${clock(project.duration)}`)), icon('fa-plus')));

        const dialog = el('dialog', { class: 'ui pl-dialog', 'aria-label': `Edit ${subject} in a video project`, onclose: () => dialog.remove() },
            el('div', { class: 'pl-dialog-head' },
                el('div', {}, el('h2', {}, 'Edit in a video project'), el('p', { title: subject }, subject)),
                el('button', { type: 'button', class: 'btn-ghost btn-icon btn-sm', 'aria-label': 'Close', onclick: () => dialog.close() }, icon('fa-xmark'))),
            el('form', {
                class: 'pl-dialog-new', style: 'padding-bottom: var(--s-3)',
                onsubmit: (e) => {
                    e.preventDefault();
                    run(async () => { location.href = url(await api('POST', '', { ...(name.value.trim() ? { name: name.value } : {}), paths })); });
                },
            }, name, el('button', { type: 'submit', class: 'primary' }, 'Create and open')),
            list, el('div', { class: 'pl-dialog-foot' }, msg, el('button', { type: 'button', onclick: () => dialog.close() }, 'Cancel')));
        // Clicks and keys in the dialog aren't meant for the page or player behind it.
        for (const type of ['click', 'keydown']) dialog.addEventListener(type, (e) => e.stopPropagation());
        document.body.append(dialog);
        dialog.showModal();
        name.select();
        run(async () => {
            const { items } = await api('GET', '');
            list.replaceChildren(...(items.length ? items.map(choice) : [el('li', { class: 'pl-dialog-empty' }, 'No other projects yet.')]));
        }).then(() => name.focus());
    }

    return { open };
})();
