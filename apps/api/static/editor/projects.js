/* The list of video projects. */
import { api, clock, dialog, el, icon, iconButton, plural, toast } from './dom.js';

const $ = (id) => document.getElementById(id);
const url = (project) => `/editor/${encodeURIComponent(project.id)}`;

function ago(iso) {
    const minutes = (Date.now() - new Date(iso)) / 60000, format = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });
    if (minutes < 1) return 'just now';
    if (minutes < 60) return format.format(-Math.round(minutes), 'minute');
    if (minutes < 1440) return format.format(-Math.round(minutes / 60), 'hour');
    return minutes < 43200 ? format.format(-Math.round(minutes / 1440), 'day') : new Date(iso).toLocaleDateString();
}

function card(project) {
    const covers = project.cover_hashes, shown = covers.length >= 4 ? covers : covers.slice(0, 1);
    const run = (action) => async () => {
        try { await action(); } catch (error) { toast(error.message, null, true); }
        load();
    };
    return el('article', { class: 'pj-card' },
        el('a', { href: url(project) },
            el('span', { class: `pj-cover${shown.length === 4 ? '' : ' single'}` }, ...(shown.length ? shown.map(h => el('img', { src: `/thumb/${encodeURIComponent(h)}`, alt: '', loading: 'lazy' })) : [icon('fa-film')])),
            el('span', { class: 'pj-text' }, el('strong', {}, project.name),
                el('small', {}, `${project.num_clips ? `${plural(project.num_clips, 'clip')} \u00b7 ${clock(project.duration, 0)}` : 'Empty'} \u00b7 ${ago(project.updated_at)}`))),
        el('div', { class: 'pj-actions' },
            iconButton('fa-pen', `Rename ${project.name}`, () => rename(project), { class: 'btn-ghost btn-icon btn-sm' }),
            iconButton('fa-copy', `Duplicate ${project.name}`, run(() => api('POST', `/projects/${project.id}/duplicate`)), { class: 'btn-ghost btn-icon btn-sm' }),
            iconButton('fa-trash', `Delete ${project.name}`, run(async () => {
                if (confirm(`Delete the project \u201c${project.name}\u201d? Its videos, and anything exported from it, are kept.`)) await api('DELETE', `/projects/${project.id}`);
            }), { class: 'btn-ghost btn-icon btn-sm' })));
}

function rename(project) {
    const name = el('input', { type: 'text', value: project.name, maxlength: '120', required: true, autocomplete: 'off' });
    dialog('Rename project', [el('label', {}, 'Name', name)], {
        submitLabel: 'Rename', submit: async () => { await api('PATCH', `/projects/${project.id}`, { name: name.value }); load(); },
    });
    name.select();
}

async function load() {
    try {
        const { items } = await api('GET', '/projects');
        $('grid').replaceChildren(...items.map(card));
        $('empty').hidden = items.length > 0;
        $('problem').hidden = true;
    } catch (error) {
        $('problem').textContent = `The projects could not be loaded: ${error.message}`;
        $('problem').hidden = false;
    }
}

$('newBtn').addEventListener('click', async () => {
    try {
        location.href = url(await api('POST', '/projects', {}));
    } catch (error) {
        toast(error.message, null, true);
    }
});
JobsPanel.mount();
window.addEventListener('pageshow', load);
