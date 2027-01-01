/* A button and pop-up listing the background jobs, so that work can be started and followed without leaving the page.
 *
 *   JobsPanel.mount({
 *       path: 'Library/a',          // gallery folder the "All jobs" link leads back to
 *       diskPath: 'Library/b',      // folder on disk that new jobs start with there
 *       onItems: (items) => {},     // every refresh: the latest items of GET /api/media-jobs
 *       onFinished: (item) => {},   // once for each watched job that ends, however it ends
 *       showsAfterReload: (item) => true,   // whether a finished job made something this page lists
 *   });
 *   JobsPanel.watch(jobIds);        // open the panel, and keep these jobs listed after they finish
 *
 * A page embedded in Admin has no panel of its own: watch() uses the one of the Admin page around it.
 */
window.JobsPanel = (function () {
    const KIND_LABEL = {
        reindex: 'Rescan', thumbnails: 'Thumbnails', cleanup: 'Cleanup', convert_mp4: 'Convert', move: 'Move + rescan',
        move_item: 'Move', delete_item: 'Delete', montage: 'Montage', compilation: 'Compilation',
        optical_flow: 'Particle simulation', transcribe: 'Transcribe', apply_layout: 'Apply to disk', studio: 'ffstudio render', project: 'Video project',
    };
    const ACTIVE = new Set(['queued', 'running']);
    const watched = new Set();
    const finished = new Set();  // watched jobs already passed to onFinished
    let ui = null, options = {}, timer = null;

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function button(className, text, onclick) {
        const node = el('button', className, text);
        node.type = 'button';
        node.onclick = onclick;
        return node;
    }

    // What a job works on, for display.
    function target({ kind, params: p, target: folder }) {
        switch (kind) {
            case 'move': return `${p.source} \u2192 ${folder}`;
            case 'move_item': {
                const name = p.name || p.path.split('/').pop();
                return `${p.path} \u2192 ${p.merge_into_dest ? `${p.dest} (merged)` : p.dest === '.' ? name : `${p.dest}/${name}`}`;
            }
            case 'delete_item': return p.path;
            case 'project': return `${p.project_name} \u2192 ${p.output}`;
            case 'optical_flow': return p.video;
            case 'transcribe': return p.directory || p.video;
            case 'apply_layout': return p.library || 'All libraries';
            default: return folder ?? '';
        }
    }

    async function cancel(job) {
        const response = await fetch(`/v1/jobs/${encodeURIComponent(job.id)}/cancel`, { method: 'POST' });
        if (!response.ok) alert((await response.json().catch(() => null))?.detail || `HTTP ${response.status}`);
        refresh();
    }

    function row(item) {
        const job = item.job;
        const node = el('div', 'job-row');
        const line = el('div', 'job-line');
        // The panel is narrow, so a file is shown by name; the full path is in the tooltip.
        const full = target(item);
        const short = ['optical_flow', 'transcribe'].includes(item.kind) ? full.split('/').pop() : full;
        const title = el('span', 'job-title', `${KIND_LABEL[item.kind] || item.kind}: ${short}`);
        title.title = full;
        line.append(title, el('span', `job-badge ${job.status}`,
            job.cancel_requested && job.status === 'running' ? 'canceling' : job.status));
        if (ACTIVE.has(job.status) && !job.cancel_requested) line.append(button('job-action', 'Cancel', () => cancel(job)));
        node.append(line);
        if (job.status === 'running') {
            const pct = job.progress_percent ?? 0;
            const bar = el('div', 'job-bar');
            bar.append(el('div'));
            bar.firstChild.style.width = `${pct}%`;
            node.append(bar, el('div', 'job-sub', `${pct}% \u00b7 ${job.progress_stage || 'starting'}`));
        } else if (job.status === 'queued') {
            node.append(el('div', 'job-sub', job.progress_stage || 'Waiting for a worker'));
        }
        if (job.error_message && job.status !== 'succeeded') node.append(el('div', 'job-sub err', job.error_message));
        for (const warning of item.result?.warnings || []) node.append(el('div', 'job-sub', warning));
        if (job.status === 'succeeded' && options.showsAfterReload?.(item)) {
            node.append(button('job-action', 'Reload page to show it', () => location.reload()));
        }
        return node;
    }

    async function refresh() {
        if (!ui) return;
        clearTimeout(timer);
        let delay = isOpen() ? 5000 : 15000;
        try {
            const response = await fetch('/api/media-jobs?limit=15');
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const { items } = await response.json();
            const active = items.filter(i => ACTIVE.has(i.job.status)).length;
            ui.badge.textContent = active;
            ui.badge.hidden = active === 0;
            ui.fab.classList.toggle('busy', active > 0);
            const shown = items.filter(i => ACTIVE.has(i.job.status) || watched.has(i.job.id));
            ui.list.replaceChildren(...(shown.length ? shown.map(row) : [el('div', 'jobs-empty', 'No active jobs.')]));
            options.onItems?.(items);
            for (const item of items) {
                const { id, status } = item.job;
                if (!watched.has(id) || ACTIVE.has(status) || finished.has(id)) continue;
                finished.add(id);
                options.onFinished?.(item);
            }
            if (active) delay = 2000;
        } catch (err) {
            ui.list.replaceChildren(el('div', 'jobs-empty', `Could not load jobs: ${err.message}`));
        }
        clearTimeout(timer);
        timer = setTimeout(refresh, delay);
    }

    const isOpen = () => ui != null && !ui.panel.hidden;

    function setOpen(open) {
        if (!ui) return;
        ui.panel.hidden = !open;
        ui.fab.setAttribute('aria-expanded', String(open));
        if (open) refresh();
    }

    const embedded = () => window.parent !== window && document.documentElement.classList.contains('admin-embed');

    function mount(opts = {}) {
        options = opts;
        if (ui || embedded()) return;
        const icon = (name) => { const i = el('i', `fas ${name}`); i.setAttribute('aria-hidden', 'true'); return i; };
        const fab = button('jobs-fab', null, () => setOpen(!isOpen()));
        fab.id = 'jobsFab';
        fab.title = 'Background jobs';
        fab.setAttribute('aria-label', 'Background jobs');
        fab.setAttribute('aria-controls', 'jobsPanel');
        fab.setAttribute('aria-expanded', 'false');
        const badge = el('span', 'jobs-badge', '0');
        badge.hidden = true;
        fab.append(icon('fa-list-check'), badge);

        const panel = el('div', 'jobs-panel');
        panel.id = 'jobsPanel';
        panel.hidden = true;
        const head = el('div', 'jobs-panel-head');
        const all = el('a', null, 'All jobs');
        all.href = opts.path ? `/jobs?${new URLSearchParams({ path: opts.path, disk: opts.diskPath || '.' })}` : '/jobs';
        all.title = 'History, logs and details';
        const close = button('jobs-close', null, () => setOpen(false));
        close.setAttribute('aria-label', 'Close');
        close.append(icon('fa-xmark'));
        head.append(el('strong', null, 'Background jobs'), all, close);
        const list = el('div', 'jobs-list');
        panel.append(head, list);

        document.body.append(fab, panel);
        ui = { fab, badge, panel, list };
        refresh();
    }

    function watch(jobIds) {
        if (embedded()) { window.parent.JobsPanel?.watch(jobIds); return; }
        for (const id of jobIds) watched.add(id);
        setOpen(true);
    }

    return { mount, watch, refresh, target, KIND_LABEL };
})();
