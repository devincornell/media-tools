(function () {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const state = { group: 'videos', data: null };

    function fmtDuration(seconds) {
        if (!Number.isFinite(seconds) || seconds < 1) return '0s';
        const total = Math.round(seconds);
        const hours = Math.floor(total / 3600);
        const minutes = Math.floor((total % 3600) / 60);
        const remaining = total % 60;
        if (hours) return `${hours}h ${minutes}m`;
        if (minutes) return `${minutes}m ${remaining}s`;
        return `${remaining}s`;
    }

    function fmtNumber(value) {
        return Number(value || 0).toLocaleString();
    }

    function fmtDate(value) {
        if (!value) return '—';
        return new Date(value).toLocaleString(undefined, {
            month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
        });
    }

    function urlPath(path) {
        return path.split('/').map(encodeURIComponent).join('/');
    }

    function node(tag, className, text) {
        const item = document.createElement(tag);
        if (className) item.className = className;
        if (text !== undefined) item.textContent = text;
        return item;
    }

    async function load() {
        $('errorBox').hidden = true;
        $('loading').hidden = false;
        $('dashboard').hidden = true;
        $('refreshBtn').disabled = true;
        try {
            const response = await fetch(`/api/telemetry/summary?days=${encodeURIComponent($('periodSelect').value)}`);
            if (!response.ok) {
                let message = `HTTP ${response.status}`;
                try {
                    const body = await response.json();
                    if (body.detail) message = body.detail;
                } catch (error) {
                    if (!(error instanceof SyntaxError)) throw error;
                }
                throw new Error(message);
            }
            state.data = await response.json();
            render();
            $('dashboard').hidden = false;
        } catch (error) {
            $('errorBox').textContent = `Could not load telemetry: ${error.message}`;
            $('errorBox').hidden = false;
            console.error('Telemetry dashboard failed:', error);
        } finally {
            $('loading').hidden = true;
            $('refreshBtn').disabled = false;
        }
    }

    function render() {
        const { overview } = state.data;
        const metrics = [
            ['Watch time', fmtDuration(overview.watch_seconds), `${fmtNumber(overview.play_count)} playback starts`, 'fa-clock'],
            ['Sessions', fmtNumber(overview.session_count), `${fmtNumber(overview.viewer_count)} anonymous browsers`, 'fa-play-circle'],
            ['Videos', fmtNumber(overview.video_count), `Across ${fmtNumber(overview.directory_count)} paths`, 'fa-film'],
            ['Completions', fmtNumber(overview.completion_count), `${fmtNumber(overview.seek_count)} seeks · ${fmtNumber(overview.error_count)} errors`, 'fa-circle-check'],
        ];
        $('metricGrid').replaceChildren(...metrics.map(([label, value, detail, icon]) => {
            const card = node('div', 'metric');
            const title = node('div', 'label');
            title.append(node('i', `fas ${icon}`), document.createTextNode(label));
            card.append(title, node('div', 'value', value), node('div', 'detail', detail));
            return card;
        }));
        $('updatedAt').textContent = `Updated ${fmtDate(state.data.generated_at)}`;
        renderChart();
        renderTable();
    }

    function renderChart() {
        const daily = state.data.daily;
        const maxWatch = Math.max(1, ...daily.map(day => day.watch_seconds));
        const maxPlays = Math.max(1, ...daily.map(day => day.play_count));
        const showLabelEvery = Math.max(1, Math.ceil(daily.length / 12));
        $('activityChart').replaceChildren(...daily.map((day, index) => {
            const column = node('div', 'chart-day');
            const bar = node('div', 'chart-watch');
            bar.style.height = `${Math.max(2, day.watch_seconds / maxWatch * 100)}%`;
            const plays = node('div', 'chart-plays');
            plays.style.height = `${day.play_count / maxPlays * 100}%`;
            bar.append(plays);
            const label = new Date(`${day.date}T00:00:00`);
            if (index % showLabelEvery === 0 || index === daily.length - 1) {
                column.append(node('span', 'chart-label', label.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })));
            }
            column.append(
                bar,
                node('span', 'chart-tooltip', `${day.date}: ${fmtDuration(day.watch_seconds)}, ${fmtNumber(day.play_count)} starts`),
            );
            return column;
        }));
        if (!daily.length) $('activityChart').append(node('p', 'hint', 'No activity in this period.'));
    }

    function renderTable() {
        const query = $('summarySearch').value.trim().toLowerCase();
        const isVideo = state.group === 'videos';
        const rows = state.data[state.group].filter(row => {
            const text = isVideo
                ? `${row.video_title || ''} ${row.video_path} ${row.directory_path}`
                : row.path;
            return !query || text.toLowerCase().includes(query);
        });
        $('tableHead').replaceChildren(rowElement(
            ['Item', isVideo ? 'Path' : 'Videos', 'Watch time', 'Starts', 'Sessions', 'Completed', 'Viewers', 'Last watched'],
            true,
        ));
        $('tableBody').replaceChildren(...rows.map(isVideo ? videoRow : pathRow));
        if (!rows.length) {
            const empty = node('tr', 'empty-row');
            const cell = node('td', '', query ? 'No matching telemetry.' : 'No playback activity yet.');
            cell.colSpan = 8;
            empty.append(cell);
            $('tableBody').append(empty);
        }
        $('tableNote').textContent = rows.length === state.data[state.group].length
            ? `${fmtNumber(rows.length)} ${isVideo ? 'videos' : 'paths'} shown`
            : `${fmtNumber(rows.length)} of ${fmtNumber(state.data[state.group].length)} shown`;
    }

    function rowElement(values, head = false) {
        const row = node('tr');
        values.forEach((value, index) => {
            const cell = node(head ? 'th' : 'td', index >= 2 ? 'num' : '', value);
            row.append(cell);
        });
        return row;
    }

    function videoRow(row) {
        const result = node('tr');
        const name = node('td', 'name-cell');
        const link = node('a', '', row.video_title || row.video_path.split('/').pop());
        link.href = `/video/${urlPath(row.video_path)}`;
        link.target = '_blank';
        link.title = row.video_path;
        name.append(link, node('span', 'muted-path', row.video_path));
        const path = node('td', 'name-cell');
        const pathLink = node('a', '', row.directory_path);
        pathLink.href = `/page/${urlPath(row.directory_path === '.' ? '' : row.directory_path)}`;
        path.append(pathLink);
        result.append(
            name,
            path,
            ...[
                fmtDuration(row.watch_seconds),
                fmtNumber(row.play_count),
                fmtNumber(row.session_count),
                `${fmtNumber(row.completion_count)} (${Math.round(row.completion_rate * 100)}%)`,
                fmtNumber(row.viewer_count),
                fmtDate(row.last_watched_at),
            ].map(value => node('td', 'num', value)),
        );
        return result;
    }

    function pathRow(row) {
        const result = node('tr');
        const name = node('td', 'name-cell');
        const link = node('a', '', row.path);
        link.href = `/page/${urlPath(row.path === '.' ? '' : row.path)}`;
        name.append(link);
        result.append(
            name,
            node('td', 'num', fmtNumber(row.video_count)),
            ...[
                fmtDuration(row.watch_seconds),
                fmtNumber(row.play_count),
                fmtNumber(row.session_count),
                fmtNumber(row.completion_count),
                fmtNumber(row.viewer_count),
                fmtDate(row.last_watched_at),
            ].map(value => node('td', 'num', value)),
        );
        return result;
    }

    document.querySelectorAll('.telemetry-tab').forEach(button => {
        button.addEventListener('click', () => {
            state.group = button.dataset.group;
            document.querySelectorAll('.telemetry-tab').forEach(tab => {
                const active = tab === button;
                tab.classList.toggle('active', active);
                tab.setAttribute('aria-selected', String(active));
            });
            renderTable();
        });
    });
    $('summarySearch').addEventListener('input', renderTable);
    $('periodSelect').addEventListener('change', load);
    $('refreshBtn').addEventListener('click', load);
    load();
}());
