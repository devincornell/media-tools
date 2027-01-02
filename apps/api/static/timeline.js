/* Timeline view of the gallery.
 *
 * Every video is placed by the `creation_time` in its container tags (data-created-ts on its card) and drawn as
 * long as it lasts. Videos without that tag are listed apart; they are never placed by another date.
 *
 * The cards of the page stay the source of truth: this view reads them, follows their changes, and hands clicks
 * back to the page, so the player, menus and multi-select work as in the other views.
 */

/* Maps time to pixels. Footage is always to scale; with `elastic`, long quiet gaps between videos are compressed,
 * continuously and in order, so a longer gap still looks longer and every pixel still stands for one exact time. */
class TimelineAxis {
    static GAP_PX = 140;
    static SOFTNESS = 0.22;

    /** @param spans `{ts, end}` in seconds, sorted by `ts`. */
    constructor(spans, elastic) {
        this.elastic = elastic;
        this.runs = []; // stretches with footage: [t0, t1], first span, and pixels once scaled
        spans.forEach((span, index) => {
            const run = this.runs[this.runs.length - 1];
            if (run && span.ts <= run.t1) run.t1 = Math.max(run.t1, span.end);
            else this.runs.push({ t0: span.ts, t1: span.end, first: index, x0: 0, x1: 0, folded: false });
        });
        this.gapTime = this.#typicalSession();
        this.setScale(1);
    }

    /** Gaps longer than a typical session of filming are what hides the sessions, so that is where squeezing starts. */
    #typicalSession() {
        const lengths = [];
        let start = this.runs[0]?.t0;
        this.runs.forEach((run, k) => {
            const next = this.runs[k + 1];
            if (next && next.t0 - run.t1 < 3600) return;
            lengths.push(run.t1 - start);
            start = next?.t0;
        });
        lengths.sort((a, b) => a - b);
        return Math.min(Math.max(lengths[lengths.length >> 1] || 0, 1800), 6 * 3600);
    }

    static squeeze(size, limit) {
        return size <= limit ? size : limit * (1 + TimelineAxis.SOFTNESS * Math.log(size / limit));
    }

    setScale(scale) {
        this.scale = scale;
        let x = 0;
        this.runs.forEach((run, k) => {
            if (k) {
                const gap = run.t0 - this.runs[k - 1].t1;
                const width = this.elastic
                    ? TimelineAxis.squeeze(TimelineAxis.squeeze(gap, this.gapTime) * scale, TimelineAxis.GAP_PX)
                    : gap * scale;
                run.folded = width < gap * scale * 0.999;
                x += width;
            }
            run.x0 = x;
            x += (run.t1 - run.t0) * scale;
            run.x1 = x;
        });
        this.width = x;
    }

    /** Last run whose `key` is at or before `value`, or -1. */
    runAt(key, value) {
        let low = 0, high = this.runs.length;
        while (low < high) {
            const mid = (low + high) >> 1;
            if (this.runs[mid][key] <= value) low = mid + 1; else high = mid;
        }
        return low - 1;
    }

    x(time) {
        const k = this.runAt('t0', time);
        if (k < 0) return (time - this.runs[0].t0) * this.scale;
        const run = this.runs[k], next = this.runs[k + 1];
        if (time <= run.t1 || !next) return run.x0 + (time - run.t0) * this.scale;
        return run.x1 + (time - run.t1) / (next.t0 - run.t1) * (next.x0 - run.x1);
    }

    time(x) {
        const k = this.runAt('x0', x);
        if (k < 0) return this.runs[0].t0 + x / this.scale;
        const run = this.runs[k], next = this.runs[k + 1];
        if (x <= run.x1 || !next) return run.t0 + (x - run.x0) / this.scale;
        return run.t1 + (x - run.x1) / (next.x0 - run.x1) * (next.t0 - run.t1);
    }

    /** The squeezed gap at a pixel, as the runs around it. */
    foldAt(x) {
        const k = this.runAt('x0', x), next = this.runs[k + 1];
        return k >= 0 && next?.folded && x > this.runs[k].x1 ? [this.runs[k], next] : null;
    }

    /** Stretches between squeezed gaps, where the clock runs evenly. */
    *evenParts(x0, x1) {
        for (let k = Math.max(0, this.runAt('x0', x0)); k < this.runs.length && this.runs[k].x0 <= x1; k++) {
            const first = k;
            while (k + 1 < this.runs.length && !this.runs[k + 1].folded) k++;
            const from = first ? this.runs[first].x0 : Math.min(x0, 0);
            const to = k === this.runs.length - 1 ? Math.max(x1, this.runs[k].x1) : this.runs[k].x1;
            yield { x0: from, x1: to, t0: this.time(from), t1: this.time(to) };
        }
    }

    /** The scale at which the time from `t0` to `t1` takes `width` pixels. */
    scaleFor(t0, t1, width, max) {
        const before = this.scale;
        let low = Math.log(1e-9), high = Math.log(max);
        for (let n = 0; n < 48; n++) {
            const mid = (low + high) / 2;
            this.setScale(Math.exp(mid));
            if (this.x(t1) - this.x(t0) < width) low = mid; else high = mid;
        }
        this.setScale(before);
        return Math.exp(high);
    }
}

const Timeline = (() => {
    const AXIS_H = 50, RAIL_H = 92, ROW_GAP = 12, CARD_GAP = 10, PAD_LEFT = 28, PAD_BOTTOM = 14;
    const ARC_H = 34;
    const MAX_SCALE = 60; // pixels per second
    const MAX_LANES = 5;
    const OVERVIEW_H = 64;
    const PALETTE = ['#a3acff', '#4ade80', '#fbbf24', '#f472b6', '#22d3ee', '#fb923c', '#c084fc', '#a3e635'];
    const OTHER_COLOR = '#94a3b8';
    const STEPS = [
        ...[1, 5, 15, 30].map(n => ['s', n, n]), ...[1, 5, 15, 30].map(n => ['m', n, n * 60]),
        ...[1, 3, 6, 12].map(n => ['h', n, n * 3600]), ['d', 1, 86400], ['d', 7, 7 * 86400],
        ...[1, 3].map(n => ['mo', n, n * 30.4 * 86400]), ...[1, 2, 5, 10, 25, 100].map(n => ['y', n, n * 365.25 * 86400]),
    ];
    const SKY = [
        [0, '49,46,129', .42], [5, '67,56,140', .36], [6.5, '251,146,60', .2], [9, '96,165,250', .13], [13, '125,211,252', .15],
        [17, '96,165,250', .13], [19.5, '244,114,182', .2], [21.5, '67,56,140', .36], [24, '49,46,129', .42],
    ];
    const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');

    let opts, root, stage, canvas, ctx, layer, over, octx, readout, live, listDialog;
    const ui = {};
    let active = false, items = [], undated = [], colors = new Map(), lanes = 1, axis = null;
    let offset = 0, width = 0, cardSize = 170, cardW = 170, rows = 2, groups = [], groupOf = [], fitScale = 1;
    let pending = 0, animation = 0, syncPending = false, needsFit = true;
    let hover = null, pointerX = null, current = null, onlyGroup = null;
    const pool = new Map();
    const settings = {
        elastic: localStorage.getItem('timelineElastic') !== 'false',
        local: localStorage.getItem('timelineLocalTime') === 'true',
    };

    // ---------------------------------------------------------------- Time

    const pad = (n) => String(n).padStart(2, '0');
    const clock = {
        parts(ts) {
            const d = new Date(ts * 1000), l = settings.local;
            return l
                ? { y: d.getFullYear(), mo: d.getMonth(), d: d.getDate(), h: d.getHours(), m: d.getMinutes(), s: d.getSeconds() }
                : { y: d.getUTCFullYear(), mo: d.getUTCMonth(), d: d.getUTCDate(), h: d.getUTCHours(), m: d.getUTCMinutes(), s: d.getUTCSeconds() };
        },
        make: (y, mo = 0, d = 1, h = 0, m = 0, s = 0) =>
            (settings.local ? new Date(y, mo, d, h, m, s).getTime() : Date.UTC(y, mo, d, h, m, s)) / 1000,
        time(ts) { const p = this.parts(ts); return `${pad(p.h)}:${pad(p.m)}:${pad(p.s)}`; },
        format: (() => {
            const cache = new Map();
            const kinds = {
                day: { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' },
                date: { day: 'numeric', month: 'short', year: 'numeric' }, shortDate: { day: 'numeric', month: 'short' },
                month: { month: 'long', year: 'numeric' }, shortMonth: { month: 'short' }, year: { year: 'numeric' },
            };
            return (ts, kind) => {
                const key = `${kind}${settings.local}`;
                if (!cache.has(key)) cache.set(key, new Intl.DateTimeFormat(undefined, { ...kinds[kind], ...(settings.local ? {} : { timeZone: 'UTC' }) }));
                return cache.get(key).format(ts * 1000);
            };
        })(),
        full(ts) { return `${this.format(ts, 'day')}, ${this.time(ts)}`; },
        /** As short as it can be without leaving open which day it is, when everything from `from` to `to` is in view. */
        within(ts, from, to) {
            const a = this.parts(from), b = this.parts(to);
            if (a.y !== b.y) return `${this.format(ts, 'date')} ${this.time(ts).slice(0, 5)}`;
            return a.mo === b.mo && a.d === b.d ? this.time(ts) : `${this.format(ts, 'shortDate')}, ${this.time(ts)}`;
        },
    };

    function span(seconds) {
        const s = Math.round(Math.abs(seconds));
        const two = (a, unitA, b, unitB) => b ? `${a} ${unitA} ${b} ${unitB}` : `${a} ${unitA}`;
        if (s < 60) return `${s} s`;
        if (s < 3600) return two(Math.floor(s / 60), 'min', s % 60, 's');
        if (s < 86400) return two(Math.floor(s / 3600), 'h', Math.floor(s % 3600 / 60), 'min');
        if (s < 60 * 86400) return two(Math.floor(s / 86400), 'd', Math.floor(s % 86400 / 3600), 'h');
        if (s < 730 * 86400) return `${(s / 86400 / 30.44).toFixed(1)} months`;
        return `${(s / 86400 / 365.25).toFixed(1)} years`;
    }

    /** Round moments of the calendar from `t0` to `t1`. */
    function* ticks([unit, n], t0, t1) {
        const p = clock.parts(t0);
        if (unit === 'y' || unit === 'mo' || unit === 'd') {
            let { y, mo, d } = p;
            if (unit === 'y') { y -= y % n; mo = 0; d = 1; } else if (unit === 'mo') { mo -= mo % n; d = 1; } else d -= (d - 1) % n;
            for (;;) {
                const time = clock.make(y, mo, d);
                if (time > t1) return;
                if (time >= t0) yield time;
                if (unit === 'y') y += n;
                else if (unit === 'mo') mo += n;
                else if (n === 1) { const next = clock.parts(clock.make(y, mo, d + 1)); ({ y, mo, d } = next); }
                else if (d + n > 28) { mo += 1; d = 1; } else d += n;
            }
        }
        const length = { s: 1, m: 60, h: 3600 }[unit] * n;
        let k = Math.floor((p.h * 3600 + p.m * 60 + p.s) / length);
        for (let last = -Infinity; ; k++) {
            const time = clock.make(p.y, p.mo, p.d, 0, 0, k * length);
            if (time > t1) return;
            if (time >= t0 && time > last) yield (last = time);
        }
    }

    const stepFor = (scale, minPx) => STEPS.find(step => step[2] * scale >= minPx) || STEPS[STEPS.length - 1];

    function tickLabel(unit, ts) {
        const p = clock.parts(ts);
        if (unit === 's') return clock.time(ts);
        if (unit === 'm' || unit === 'h') return `${pad(p.h)}:${pad(p.m)}`;
        if (unit === 'd') return String(p.d);
        return unit === 'mo' ? clock.format(ts, 'shortMonth') : String(p.y);
    }

    // ---------------------------------------------------------------- Model

    function groupName(path) {
        const base = opts.folder === '.' || !opts.folder ? '' : `${opts.folder}/`;
        const rest = path.startsWith(base) ? path.slice(base.length) : path;
        return rest.includes('/') ? rest.split('/')[0] : 'This folder';
    }

    function readCards() {
        const all = opts.cards().map(card => {
            const ts = Number.parseFloat(card.dataset.createdTs);
            const duration = Math.max(0, Number.parseFloat(card.dataset.videoDuration) || 0);
            return {
                card, ts, duration, end: ts + duration, path: card.dataset.path, title: card.dataset.videoTitle,
                hash: card.dataset.hash, group: groupName(card.dataset.path), lane: 0, index: -1,
            };
        });
        // A camera without a set clock writes the epoch of the container format, which is no date at all.
        const dated = (item) => Number.isFinite(item.ts) && item.ts > 86400;
        undated = all.filter(item => !dated(item)).sort((a, b) => a.path.localeCompare(b.path));
        items = all.filter(dated).sort((a, b) => a.ts - b.ts || a.path.localeCompare(b.path));

        const counts = new Map();
        for (const item of items) counts.set(item.group, (counts.get(item.group) || 0) + 1);
        const names = [...counts.keys()].sort((a, b) => counts.get(b) - counts.get(a) || a.localeCompare(b));
        colors = new Map(names.map((name, i) => [name, PALETTE[i] || OTHER_COLOR]));
        if (!colors.has(onlyGroup)) onlyGroup = null;

        const ends = [];
        items.forEach((item, index) => {
            item.index = index;
            let lane = ends.findIndex(end => end <= item.ts);
            if (lane < 0) lane = Math.min(ends.length, MAX_LANES - 1);
            item.lane = lane;
            ends[lane] = Math.max(ends[lane] || 0, item.end);
        });
        lanes = Math.max(1, ends.length);
        current = current && items.find(item => item.card === current.card) || null;
        hover = null;
        renderLegend(counts);
        renderUndated();
    }

    /** Follows the page's cards. Keeps the view where it is unless asked to fit. */
    function sync(fit = false) {
        if (!active) return;
        const center = axis && items.length && width ? axis.time(offset + width / 2) : null;
        const scale = axis?.scale;
        readCards();
        root.classList.toggle('tl-none', !items.length);
        renderEmpty();
        if (!items.length) { axis = null; renderCards(); renderSummary(); return; }
        axis = new TimelineAxis(items, settings.elastic);
        resize();
        if (fit || needsFit || center === null || !width) showAll();
        else setView(scale, center, width / 2);
    }

    function queueSync() {
        if (!active || syncPending) return;
        syncPending = true;
        requestAnimationFrame(() => { syncPending = false; sync(); });
    }

    // ---------------------------------------------------------------- Layout

    const cardHeight = () => Math.round(cardW * 9 / 16) + 42;
    const sideHeight = () => rows * (cardHeight() + ROW_GAP);
    const railTop = () => AXIS_H + sideHeight();

    function resize() {
        width = stage.clientWidth;
        cardW = Math.round(Math.min(cardSize, Math.max(120, width * .36))); // on a phone, the timeline needs the room
        const room = Math.max(420, innerHeight * 0.78) - AXIS_H - RAIL_H;
        rows = Math.max(1, Math.min(3, Math.floor(room / 2 / (cardHeight() + ROW_GAP))));
        const height = AXIS_H + RAIL_H + 2 * sideHeight() + PAD_BOTTOM;
        stage.style.height = `${height}px`;
        const ratio = devicePixelRatio || 1;
        for (const [node, context, h] of [[canvas, ctx, height], [over, octx, OVERVIEW_H]]) {
            node.width = Math.round(width * ratio);
            node.height = Math.round(h * ratio);
            context.setTransform(ratio, 0, 0, ratio, 0, 0);
        }
        root.style.setProperty('--tl-card-w', `${cardW}px`);
        root.style.setProperty('--tl-card-h', `${cardHeight()}px`);
        if (axis && width) {
            const inner = Math.max(60, width - PAD_LEFT - cardW - 24);
            fitScale = axis.scaleFor(items[0].ts, Math.max(...axis.runs.map(r => r.t1)), inner, MAX_SCALE);
        }
    }

    /* Hangs cards from the rail, each with its left edge at its exact time. A card takes the outermost free row, and
     * only while all rows between it and the rail are free there, so that no stem passes behind another card. Videos
     * that find no room join the card before them, which makes every stack an unbroken run of time. */
    function layout() {
        const sides = [new Array(rows).fill(-Infinity), new Array(rows).fill(-Infinity)]; // right edges, outermost first
        groups = [];
        groupOf = new Array(items.length);
        for (const item of items) {
            const x = axis.x(item.ts);
            let best = null;
            sides.forEach((side, s) => {
                let row = rows;
                while (row > 0 && side[row - 1] <= x) row--;
                if (row < rows && (!best || row < best.row)) best = { side: s, row };
            });
            if (best) {
                sides[best.side][best.row] = x + cardW + CARD_GAP;
                groups.push({ x, side: best.side, row: best.row, first: item.index, last: item.index, shown: item.index });
            } else groups[groups.length - 1].last = item.index;
            groupOf[item.index] = groups.length - 1;
        }
    }

    function cardTop(group) {
        const step = cardHeight() + ROW_GAP;
        return group.side === 0
            ? AXIS_H + group.row * step
            : railTop() + RAIL_H + ROW_GAP + (rows - 1 - group.row) * step;
    }

    function clampOffset(value) {
        const low = -PAD_LEFT, high = axis.width + cardW + 24 - width;
        return high < low ? low : Math.min(Math.max(value, low), high);
    }

    /** Shows `time` at screen pixel `at`. */
    function setView(scale, time, at) {
        axis.setScale(Math.min(Math.max(scale, fitScale), MAX_SCALE));
        offset = clampOffset(axis.x(time) - at);
        layout();
        invalidate();
    }

    function panBy(dx) {
        offset = clampOffset(offset + dx);
        invalidate();
    }

    function stopAnimation() {
        cancelAnimationFrame(animation);
        animation = 0;
    }

    function animateTo(scale, time, at) {
        stopAnimation();
        const target = Math.min(Math.max(scale, fitScale), MAX_SCALE);
        if (reducedMotion.matches || document.hidden) { setView(target, time, at); return; }
        const from = Math.log(axis.scale), to = Math.log(target), began = performance.now();
        const startAt = Math.min(Math.max(axis.x(time) - offset, -width), 2 * width);
        const frame = (now) => {
            const t = Math.min(1, (now - began) / 420), ease = 1 - (1 - t) ** 3;
            setView(Math.exp(from + (to - from) * ease), time, startAt + (at - startAt) * ease);
            animation = t < 1 ? requestAnimationFrame(frame) : 0;
        };
        animation = requestAnimationFrame(frame);
    }

    const showsAll = () => axis.scale <= fitScale * 1.001;

    function showAll(animate = false) {
        needsFit = false;
        if (animate) animateTo(fitScale, items[0].ts, PAD_LEFT);
        else { stopAnimation(); setView(fitScale, items[0].ts, PAD_LEFT); }
    }

    function zoomAt(factor, x = width / 2, animate = false) {
        if (!axis) return;
        const time = axis.time(offset + x);
        if (animate) animateTo(axis.scale * factor, time, x);
        else { stopAnimation(); setView(axis.scale * factor, time, x); }
    }

    /** Opens a stack by zooming in until it splits, or lists it when its videos share one moment. */
    function openStack(group) {
        const first = items[group.first], last = items[group.last];
        const room = Math.max(80, width - PAD_LEFT - cardW - 60);
        const target = axis.scaleFor(first.ts, Math.max(last.ts, first.ts + .001), room, MAX_SCALE);
        const before = axis.scale, size = group.last - group.first;
        axis.setScale(target);
        layout();
        const after = groups[groupOf[first.index]];
        const splits = after.last - after.first < size || after.first !== group.first;
        axis.setScale(before);
        layout();
        if (splits && target > before * 1.01) animateTo(target, first.ts, PAD_LEFT + 20);
        else showList(group);
    }

    function goTo(item, animate = true) {
        current = item;
        const x = axis.x(item.ts) - offset;
        const visible = x >= 0 && x <= width - cardW;
        if (!visible) {
            if (animate) animateTo(axis.scale, item.ts, width / 2 - cardW / 2);
            else setView(axis.scale, item.ts, width / 2 - cardW / 2);
        }
        invalidate();
    }

    function stepClip(direction) {
        if (!items.length) return;
        const middle = axis.time(offset + width / 2);
        const index = current ? current.index + direction
            : direction > 0 ? items.findIndex(item => item.ts >= middle) : items.findLastIndex(item => item.ts < middle);
        goTo(items[Math.min(Math.max(index, 0), items.length - 1)]);
        live.textContent = describe(current);
    }

    // ---------------------------------------------------------------- Drawing

    function invalidate() {
        if (!pending) pending = requestAnimationFrame(() => { pending = 0; draw(); });
    }

    function draw() {
        if (!active || !axis || !width) return;
        drawStage();
        drawOverview();
        renderCards();
        renderSummary();
        renderReadout();
    }

    function visibleItems() {
        const found = [];
        // Runs do not overlap, so nothing before the run at the left edge can reach into view.
        const start = axis.runs[Math.max(0, axis.runAt('x0', offset))].first;
        for (let i = start; i < items.length; i++) {
            const x0 = axis.x(items[i].ts) - offset;
            if (x0 > width) break;
            const x1 = x0 + Math.max(3, items[i].duration * axis.scale);
            if (x1 >= 0) found.push({ item: items[i], x0, x1 });
        }
        return found;
    }

    function laneBox(lane) {
        const space = RAIL_H - ARC_H - 12, pitch = space / lanes, height = Math.min(20, pitch - (lanes > 1 ? 2 : 0));
        return { y: railTop() + ARC_H + lane * pitch + (lanes > 1 ? 0 : (space - height) / 2), height };
    }

    function roundRect(c, x, y, w, h, r) {
        c.beginPath();
        c.roundRect(x, y, w, h, Math.min(r, w / 2, h / 2));
    }

    function drawSky(part, height) {
        const day = 86400 * axis.scale;
        const strength = Math.min(1, Math.max(0, (day - 50) / 250));
        if (!strength) return;
        const left = Math.max(part.x0, offset), right = Math.min(part.x1, offset + width);
        const start = clock.parts(axis.time(left));
        for (let n = 0; ; n++) {
            const t0 = clock.make(start.y, start.mo, start.d + n), t1 = clock.make(start.y, start.mo, start.d + n + 1);
            const x0 = part.x0 + (t0 - part.t0) * axis.scale, x1 = part.x0 + (t1 - part.t0) * axis.scale;
            if (x0 >= right) return;
            const gradient = ctx.createLinearGradient(x0 - offset, 0, x1 - offset, 0);
            for (const [hour, rgb, alpha] of SKY) gradient.addColorStop(hour / 24, `rgba(${rgb},${alpha * strength})`);
            ctx.fillStyle = gradient;
            const a = Math.max(x0, left), b = Math.min(x1, right);
            ctx.fillRect(a - offset, 0, b - a, height);
        }
    }

    function drawFolds(height) {
        ctx.textAlign = 'center';
        for (let k = Math.max(1, axis.runAt('x0', offset)); k < axis.runs.length; k++) {
            const run = axis.runs[k], before = axis.runs[k - 1];
            const x0 = before.x1 - offset, x1 = run.x0 - offset, w = x1 - x0;
            if (x0 > width) break;
            if (!run.folded || x1 < 0 || w < 3) continue;
            ctx.save();
            ctx.beginPath();
            ctx.rect(x0, AXIS_H, w, height - AXIS_H);
            ctx.clip();
            ctx.fillStyle = 'rgba(0,0,0,.28)';
            ctx.fillRect(x0, AXIS_H, w, height);
            if (w > 14) {
                ctx.strokeStyle = 'rgba(255,255,255,.035)';
                ctx.lineWidth = 1;
                ctx.beginPath();
                const from = Math.max(x0, -10), to = Math.min(x1, width + 10);
                for (let x = from - height - (from - x0 + height) % 10; x < to; x += 10) {
                    ctx.moveTo(x, height);
                    ctx.lineTo(x + height, 0);
                }
                ctx.stroke();
            }
            ctx.restore();
            const y = railTop() + ARC_H + (RAIL_H - ARC_H - 12) / 2;
            ctx.strokeStyle = 'rgba(255,255,255,.28)';
            ctx.setLineDash([2, 5]);
            ctx.beginPath();
            ctx.moveTo(x0, y);
            ctx.lineTo(x1, y);
            ctx.stroke();
            ctx.setLineDash([]);
            const text = span(run.t0 - before.t1);
            ctx.font = '600 11px Inter, sans-serif';
            const textW = ctx.measureText(text).width + 16;
            if (w > textW + 6) {
                const cx = Math.min(Math.max((Math.max(x0, 0) + Math.min(x1, width)) / 2, x0 + textW / 2), x1 - textW / 2);
                ctx.fillStyle = '#1f2430';
                roundRect(ctx, cx - textW / 2, y - 10, textW, 20, 10);
                ctx.fill();
                ctx.fillStyle = '#a7aebd';
                ctx.fillText(text, cx, y + 4);
            }
        }
        ctx.textAlign = 'left';
    }

    function drawAxis(parts, height) {
        const step = stepFor(axis.scale, 84);
        const major = 'smh'.includes(step[0]) ? ['d', 1] : step[0] === 'd' ? ['mo', 1] : step[0] === 'mo' ? ['y', 1] : null;
        const forms = major && { d: ['day', 'date', 'shortDate'], mo: ['month', 'shortMonth'], y: ['year'] }[major[0]];
        const heads = [];
        ctx.lineWidth = 1;
        let free = -Infinity;
        for (const part of parts) {
            const x = (t) => part.x0 + (t - part.t0) * axis.scale - offset;
            const t0 = axis.time(Math.max(part.x0, offset)), t1 = axis.time(Math.min(part.x1, offset + width));
            ctx.font = '500 11px Inter, sans-serif';
            for (const t of ticks(step, t0, t1)) {
                const px = Math.round(x(t)) + .5;
                ctx.strokeStyle = 'rgba(255,255,255,.07)';
                ctx.beginPath();
                ctx.moveTo(px, 30);
                ctx.lineTo(px, height);
                ctx.stroke();
                const text = tickLabel(step[0], t), w = ctx.measureText(text).width;
                if (px - 2 < free || px + w + 5 > part.x1 - offset) continue;
                ctx.fillStyle = '#818998';
                ctx.fillText(text, px + 5, 43);
                free = px + w + 13;
            }
            if (!major) continue;
            heads.push({ x: Math.max(x(t0), 6), t: t0, text: clock.format(t0, forms[0]), line: part.x0 > offset });
            for (const t of ticks(major, t0 + .001, t1)) heads.push({ x: x(t), t, text: clock.format(t, forms[0]), line: true });
        }
        ctx.font = '600 12px Inter, sans-serif';
        const shown = heads.filter((head, i) => !i || head.text !== heads[i - 1].text);
        free = -Infinity;
        shown.forEach((head, i) => {
            if (head.line) {
                ctx.strokeStyle = 'rgba(255,255,255,.2)';
                ctx.beginPath();
                ctx.moveTo(Math.round(head.x) + .5, 6);
                ctx.lineTo(Math.round(head.x) + .5, height);
                ctx.stroke();
            }
            if (head.x < free) return;
            // The first form that leaves room for the next label, so that crowded days still get a name.
            const start = head.x + (head.line ? 6 : 0), room = (shown[i + 1]?.x ?? Infinity) - start - 8;
            const text = forms.map(form => clock.format(head.t, form)).find(form => ctx.measureText(form).width <= room);
            if (!text) return;
            ctx.fillStyle = '#eceef3';
            ctx.fillText(text, start, 20);
            free = start + ctx.measureText(text).width + 8;
        });
    }

    function drawStems() {
        for (const group of groups) {
            const x = Math.round(group.x - offset) + .5;
            if (x < -width || x > width + 2) continue;
            const item = items[group.first], box = laneBox(item.lane), top = cardTop(group);
            const lit = hover && hover.index >= group.first && hover.index <= group.last
                || current && current.index >= group.first && current.index <= group.last;
            ctx.globalAlpha = onlyGroup && !inFocus(group) ? .2 : lit ? 1 : .55;
            ctx.strokeStyle = colors.get(item.group);
            ctx.lineWidth = lit ? 2 : 1;
            const edge = group.side === 0 ? railTop() + 4 : railTop() + RAIL_H - 6;
            ctx.beginPath();
            ctx.moveTo(x, top + 20);
            ctx.lineTo(x, group.side === 0 ? box.y : box.y + box.height);
            if (group.last > group.first) { // the stretch of time the stack covers
                ctx.moveTo(x, edge);
                const end = Math.max(x + 2, axis.x(items[group.last].ts) - offset);
                ctx.lineTo(end, edge);
                ctx.lineTo(end, edge + (group.side === 0 ? 4 : -4));
            }
            ctx.stroke();
        }
        ctx.globalAlpha = 1;
    }

    function drawBars(visible) {
        for (const { item, x0, x1 } of visible) {
            const { y, height } = laneBox(item.lane), lit = item === hover || item === current;
            const a = Math.max(x0, -20), w = Math.min(x1, width + 20) - a;
            ctx.globalAlpha = onlyGroup && item.group !== onlyGroup ? .15 : lit ? 1 : .78;
            ctx.fillStyle = colors.get(item.group);
            roundRect(ctx, a, y, Math.max(3, w - (w > 6 ? 1 : 0)), height, 4);
            ctx.fill();
            if (lit || opts.isSelected(item.card)) {
                ctx.strokeStyle = '#fff';
                ctx.lineWidth = 2;
                ctx.stroke();
            }
        }
        ctx.globalAlpha = 1;
    }

    /** The distances from a video to its neighbours, as arcs over the rail. */
    function drawNeighbours(item) {
        const base = railTop() + ARC_H - 2;
        const arc = (from, to) => {
            const gap = to.ts - from.end;
            if (gap <= 0) return;
            const x0 = axis.x(from.end) - offset, x1 = axis.x(to.ts) - offset;
            ctx.strokeStyle = 'rgba(255,255,255,.75)';
            ctx.lineWidth = 1.5;
            ctx.setLineDash([3, 3]);
            ctx.beginPath();
            ctx.moveTo(x0, base);
            ctx.quadraticCurveTo((x0 + x1) / 2, base - Math.min(44, 10 + (x1 - x0) / 3), x1, base);
            ctx.stroke();
            ctx.setLineDash([]);
            const text = span(gap);
            ctx.font = '600 11px Inter, sans-serif';
            const w = ctx.measureText(text).width + 12;
            const left = Math.max(x0, 0), right = Math.min(x1, width);
            if (right - left < w) return;
            ctx.fillStyle = '#0b0d12';
            roundRect(ctx, (left + right - w) / 2, base - 24, w, 18, 9);
            ctx.fill();
            ctx.fillStyle = '#eceef3';
            ctx.textAlign = 'center';
            ctx.fillText(text, (left + right) / 2, base - 11);
            ctx.textAlign = 'left';
        };
        if (items[item.index - 1]) arc(items[item.index - 1], item);
        if (items[item.index + 1]) arc(item, items[item.index + 1]);
    }

    function drawStage() {
        const height = stage.clientHeight;
        ctx.clearRect(0, 0, width, height);
        const parts = [...axis.evenParts(offset, offset + width)].filter(p => p.x1 >= offset && p.x0 <= offset + width);
        for (const part of parts) drawSky(part, height);
        ctx.fillStyle = 'rgba(11,13,18,.55)';
        ctx.fillRect(0, 0, width, AXIS_H);
        ctx.fillRect(0, railTop(), width, RAIL_H);
        drawFolds(height);
        drawAxis(parts, height);
        drawStems();
        drawBars(visibleItems());
        const focus = hover || current;
        if (focus) drawNeighbours(focus);
        if (pointerX !== null) drawHairline(height);
    }

    function drawHairline(height) {
        const x = offset + pointerX, fold = axis.foldAt(x), t = axis.time(x);
        ctx.strokeStyle = 'rgba(255,255,255,.55)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(Math.round(pointerX) + .5, 26);
        ctx.lineTo(Math.round(pointerX) + .5, height);
        ctx.stroke();
        const text = fold ? `Quiet for ${span(fold[1].t0 - fold[0].t1)}` : clock.full(t);
        ctx.font = '600 11px Inter, sans-serif';
        const w = ctx.measureText(text).width + 16, left = Math.min(Math.max(pointerX - w / 2, 4), width - w - 4);
        ctx.fillStyle = '#4f5bf0';
        roundRect(ctx, left, 27, w, 20, 6);
        ctx.fill();
        ctx.fillStyle = '#fff';
        ctx.fillText(text, left + 8, 41);
    }

    // ---------------------------------------------------------------- Overview: everything, always to scale

    const overSpan = () => {
        const t0 = items[0].ts, t1 = Math.max(axis.runs[axis.runs.length - 1].t1, t0 + 1), margin = (t1 - t0) * .01;
        return { t0: t0 - margin, t1: t1 + margin };
    };
    const overX = (t) => { const s = overSpan(); return (t - s.t0) / (s.t1 - s.t0) * width; };
    const overTime = (x) => { const s = overSpan(); return s.t0 + x / width * (s.t1 - s.t0); };

    function brush() {
        const x0 = Math.max(0, overX(axis.time(offset))), x1 = Math.min(width, overX(axis.time(offset + width)));
        const room = Math.max(0, 10 - (x1 - x0)) / 2; // stays wide enough to grab
        return [x0 - room, x1 + room];
    }

    function drawOverview() {
        octx.clearRect(0, 0, width, OVERVIEW_H);
        const s = overSpan(), scale = width / (s.t1 - s.t0), base = OVERVIEW_H - 20, cell = 4;
        const step = stepFor(scale, 74);
        octx.font = '500 10px Inter, sans-serif';
        octx.lineWidth = 1;
        for (const t of ticks(step, s.t0, s.t1)) {
            const x = Math.round(overX(t)) + .5;
            octx.strokeStyle = 'rgba(255,255,255,.08)';
            octx.beginPath();
            octx.moveTo(x, 0);
            octx.lineTo(x, OVERVIEW_H);
            octx.stroke();
            const text = step[0] === 'mo' && clock.parts(t).mo === 0 ? String(clock.parts(t).y)
                : step[0] === 'd' ? `${clock.parts(t).d} ${clock.format(t, 'shortMonth')}` : tickLabel(step[0], t);
            if (x + octx.measureText(text).width + 4 > width) continue;
            octx.fillStyle = '#818998';
            octx.fillText(text, x + 4, OVERVIEW_H - 6);
        }
        const bins = new Map();
        for (const item of items) {
            const bin = Math.floor(overX(item.ts) / cell);
            if (!bins.has(bin)) bins.set(bin, []);
            bins.get(bin).push(item);
        }
        const most = Math.max(...[...bins.values()].map(b => b.length));
        for (const [bin, members] of bins) {
            const height = 6 + (base - 10) * Math.sqrt(members.length / most);
            let y = base;
            for (const [name, color] of colors) {
                const share = members.filter(m => m.group === name).length / members.length * height;
                if (!share) continue;
                octx.globalAlpha = onlyGroup && name !== onlyGroup ? .2 : .85;
                octx.fillStyle = color;
                octx.fillRect(bin * cell, y - share, cell - 1, share);
                y -= share;
            }
        }
        octx.globalAlpha = 1;
        const [x0, x1] = brush();
        octx.fillStyle = 'rgba(5,6,10,.55)';
        octx.fillRect(0, 0, x0, OVERVIEW_H);
        octx.fillRect(x1, 0, width - x1, OVERVIEW_H);
        octx.strokeStyle = '#a3acff';
        octx.lineWidth = 1.5;
        roundRect(octx, x0 + .75, .75, Math.max(2, x1 - x0 - 1.5), OVERVIEW_H - 1.5, 5);
        octx.stroke();
    }

    function setRange(t0, t1) {
        stopAnimation();
        setView(axis.scaleFor(t0, t1, width, MAX_SCALE), (t0 + t1) / 2, width / 2);
        offset = clampOffset(axis.x(t0));
    }

    function bindOverview() {
        let drag = null;
        const at = (e) => Math.min(Math.max(e.clientX - over.getBoundingClientRect().left, 0), width);
        const kind = (x) => {
            if (showsAll()) return 'new';
            const [x0, x1] = brush();
            if (x1 - x0 > 24 && Math.abs(x - x0) < 6) return 'left';
            if (x1 - x0 > 24 && Math.abs(x - x1) < 6) return 'right';
            return x >= x0 && x <= x1 ? 'move' : 'new';
        };
        over.addEventListener('pointerdown', (e) => {
            if (!axis || e.button) return;
            const x = at(e), [x0, x1] = brush();
            stopAnimation();
            over.setPointerCapture(e.pointerId);
            drag = { kind: kind(x), x, moved: false, grab: x - (x0 + x1) / 2, t0: axis.time(offset), t1: axis.time(offset + width) };
        });
        over.addEventListener('pointermove', (e) => {
            const x = at(e);
            if (!drag) {
                if (axis) over.style.cursor = { left: 'ew-resize', right: 'ew-resize', move: 'grab', new: 'crosshair' }[kind(x)];
                return;
            }
            if (!drag.moved && Math.abs(x - drag.x) < 4) return;
            drag.moved = true;
            if (drag.kind === 'move') setView(axis.scale, overTime(x - drag.grab), width / 2);
            else {
                const fixed = drag.kind === 'left' ? drag.t1 : drag.kind === 'right' ? drag.t0 : overTime(drag.x);
                setRange(Math.min(fixed, overTime(x)), Math.max(fixed, overTime(x), Math.min(fixed, overTime(x)) + 1));
            }
        });
        over.addEventListener('pointerup', () => {
            if (drag && !drag.moved) animateTo(axis.scale, overTime(drag.x), width / 2);
            drag = null;
        });
        over.addEventListener('pointercancel', () => { drag = null; });
    }

    // ---------------------------------------------------------------- Cards

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function icon(name) {
        const node = el('i', `fas ${name}`);
        node.setAttribute('aria-hidden', 'true');
        return node;
    }

    function makeCard() {
        const node = el('div', 'tl-card');
        node.setAttribute('role', 'button');
        node.tabIndex = -1;
        const thumb = el('span', 'tl-thumb'), image = el('img');
        image.alt = '';
        image.loading = 'lazy';
        image.draggable = false;
        const star = icon('fa-star');
        star.classList.add('tl-star');
        const check = icon('fa-check');
        check.classList.add('tl-check');
        thumb.append(icon('fa-film'), image, el('span', 'tl-badge'), star, check);
        const caption = el('span', 'tl-caption');
        caption.append(el('b'), el('span'));
        const menu = el('button', 'tl-menu');
        menu.type = 'button';
        menu.append(icon('fa-ellipsis'));
        node.append(thumb, caption, menu);
        node.parts = { image, badge: thumb.querySelector('.tl-badge'), time: caption.firstChild, title: caption.lastChild, menu };
        return node;
    }

    function setText(node, text) { if (node.textContent !== text) node.textContent = text; }

    function fillCard(node, item, badge, time, title) {
        const { image } = node.parts, src = `/thumb/${item.hash}.gif`;
        if (node.src !== src) { node.src = src; image.style.opacity = ''; image.src = src; }
        setText(node.parts.badge, badge);
        setText(node.parts.time, time);
        setText(node.parts.title, title);
        node.item = item;
    }

    const members = (group) => items.slice(group.first, group.last + 1);
    const inFocus = (group) => members(group).some(item => item.group === onlyGroup);
    const clipLength = (seconds) => {
        const s = Math.round(seconds), h = Math.floor(s / 3600);
        return `${h ? `${h}:` : ''}${h ? pad(Math.floor(s % 3600 / 60)) : Math.floor(s / 60)}:${pad(s % 60)}`;
    };

    function renderCards() {
        const wanted = new Set();
        const view = axis && viewRange(), when = (ts) => clock.within(ts, ...view);
        if (axis) for (const group of groups) {
            const x = group.x - offset;
            if (x > width + 20) break;
            if (x + cardW < -20) continue;
            const key = items[group.first].card, count = group.last - group.first + 1;
            wanted.add(key);
            let node = pool.get(key);
            if (!node) {
                node = makeCard();
                pool.set(key, node);
                layer.append(node);
            }
            const focus = [hover, current].find(item => item && item.index >= group.first && item.index <= group.last);
            const item = focus || items[group.first];
            fillCard(node, item,
                count > 1 ? `${count} videos` : clipLength(item.duration),
                when(item.ts),
                count > 1 && !focus ? `until ${when(items[group.last].ts)}` : item.title);
            node.group = group;
            node.style.transform = `translate(${x.toFixed(1)}px, ${cardTop(group)}px)`;
            node.style.setProperty('--tl-color', colors.get(item.group));
            const all = count > 1 ? members(group) : [item];
            const selected = all.filter(m => opts.isSelected(m.card)).length;
            node.classList.toggle('tl-stack', count > 1);
            node.classList.toggle('tl-selected', selected === count);
            node.classList.toggle('tl-part', selected > 0 && selected < count);
            node.classList.toggle('tl-lit', Boolean(focus));
            node.classList.toggle('tl-dim', Boolean(onlyGroup) && !all.some(m => m.group === onlyGroup));
            node.classList.toggle('tl-fav', all.some(m => m.card.dataset.favorite === 'true'));
            const label = count > 1 ? `${count} videos from ${clock.full(items[group.first].ts)}` : `${item.title}, ${clock.full(item.ts)}`;
            if (node.label !== label) {
                node.label = label;
                node.setAttribute('aria-label', label);
                node.parts.menu.setAttribute('aria-label', count > 1 ? `List ${label}` : `Options for ${item.title}`);
                node.parts.menu.title = count > 1 ? 'List these videos' : 'Options';
                node.parts.menu.firstChild.className = `fas ${count > 1 ? 'fa-list' : 'fa-ellipsis'}`;
            }
        }
        for (const [key, node] of pool) if (!wanted.has(key)) { node.remove(); pool.delete(key); }
    }

    function activate(node, event) {
        const all = node.group ? members(node.group) : [node.item];
        const menu = event.target.closest('.tl-menu');
        if (menu) {
            event.stopPropagation(); // the page closes its menu on any click that reaches it
            if (all.length > 1) showList(node.group); else opts.onMenu(all[0].card, menu);
            return;
        }
        if (opts.isSelecting()) {
            const on = all.some(item => !opts.isSelected(item.card));
            opts.onSelect(all.map(item => item.card), on);
            invalidate();
            return;
        }
        if (all.length > 1) openStack(node.group); else play(all[0]);
    }

    function play(item) {
        if (item.index >= 0) current = item;
        opts.onPlay(item.card);
        invalidate();
    }

    /** All videos of a stack, for those that zooming can't pull apart. */
    function showList(group) {
        const all = members(group);
        ui.listTitle.textContent = `${all.length} videos`;
        ui.listNote.textContent = all[0].ts === all[all.length - 1].ts
            ? `All were created at ${clock.full(all[0].ts)}.`
            : `${clock.full(all[0].ts)} to ${clock.full(all[all.length - 1].ts)}`;
        ui.listItems.replaceChildren(...all.map(item => staticCard(item, clock.time(item.ts))));
        listDialog.showModal();
    }

    function staticCard(item, time) {
        const node = makeCard();
        node.classList.add('tl-static');
        node.tabIndex = 0;
        node.setAttribute('aria-label', `Play ${item.title}`);
        node.parts.menu.setAttribute('aria-label', `Options for ${item.title}`);
        fillCard(node, item, clipLength(item.duration), time, item.title);
        node.style.setProperty('--tl-color', colors.get(item.group) || OTHER_COLOR);
        node.classList.toggle('tl-selected', opts.isSelected(item.card));
        node.classList.toggle('tl-fav', item.card.dataset.favorite === 'true');
        return node;
    }

    function renderUndated() {
        ui.undated.hidden = !undated.length;
        ui.undatedCount.textContent = undated.length;
        ui.undatedItems.replaceChildren(...undated.map(item => staticCard(item, 'No date')));
    }

    function renderLegend(counts) {
        ui.legend.hidden = colors.size < 2;
        ui.legend.replaceChildren(...[...colors].map(([name, color]) => {
            const button = el('button', 'tl-chip');
            button.type = 'button';
            button.style.setProperty('--tl-color', color);
            button.setAttribute('aria-pressed', String(onlyGroup === name));
            button.title = `Highlight videos in ${name}`;
            button.append(el('i'), name, el('span', '', counts.get(name)));
            button.onclick = () => {
                onlyGroup = onlyGroup === name ? null : name;
                renderLegend(counts);
                invalidate();
            };
            return button;
        }));
    }

    function renderEmpty() {
        const searching = opts.isSearching();
        ui.emptyTitle.textContent = searching ? 'No matching videos with a date' : undated.length ? 'No dates to draw' : 'No videos directly in this folder';
        ui.emptyText.textContent = searching ? 'Try another search.'
            : undated.length ? 'None of these videos has a creation time in its metadata.'
                : opts.onIncludeSubfolders ? 'See everything beneath it on one timeline.' : 'Videos added here will appear on a timeline.';
        ui.include.hidden = searching || !opts.onIncludeSubfolders;
    }

    /** The time in view, without the empty margins before the first and after the last video. */
    function viewRange() {
        return [Math.max(axis.time(offset), items[0].ts), Math.min(axis.time(offset + width), axis.runs[axis.runs.length - 1].t1)];
    }

    function renderSummary() {
        if (!axis) { setText(ui.range, ''); setText(ui.counts, ''); return; }
        const [from, to] = viewRange();
        const a = clock.format(from, 'day'), b = clock.format(to, 'day');
        setText(ui.range, a === b ? `${a}, ${clock.time(from)} – ${clock.time(to)}` : to - from < 3 * 86400
            ? `${clock.full(from)} – ${clock.full(to)}` : `${a} – ${b}`);
        const inView = visibleItems();
        setText(ui.counts, `${inView.length} of ${items.length} ${items.length === 1 ? 'video' : 'videos'} in view · ${span(inView.reduce((sum, v) => sum + v.item.duration, 0))} of footage`);
        ui.fit.disabled = ui.zoomOut.disabled = showsAll();
        ui.zoomIn.disabled = axis.scale >= MAX_SCALE * .999;
    }

    function relation(from, to, word) {
        const gap = to.ts - from.end;
        return gap < 0 ? `overlaps the ${word} video by ${span(Math.min(from.end, to.end) - to.ts)}` : `${span(gap)} ${word === 'previous' ? 'after the previous' : 'before the next'}`;
    }

    function describe(item) {
        const before = items[item.index - 1], after = items[item.index + 1];
        return [
            `${item.title}: ${clock.full(item.ts)} – ${clock.time(item.end)}`,
            before && relation(before, item, 'previous'), after && relation(item, after, 'next'),
        ].filter(Boolean).join(' · ');
    }

    function renderReadout() {
        const item = hover || current;
        setText(readout, item ? describe(item)
            : 'Drag to move · pinch or Ctrl + scroll to zoom · click a stack to open it · ← → step through videos');
    }

    // ---------------------------------------------------------------- Input

    function itemAt(x, y) {
        if (!axis || y < railTop() || y > railTop() + RAIL_H) return null;
        let best = null, distance = Infinity;
        for (const { item, x0, x1 } of visibleItems()) {
            if (x < x0 - 3 || x > x1 + 3) continue;
            const box = laneBox(item.lane), d = Math.abs(y - box.y - box.height / 2) + Math.abs(x - Math.min(Math.max(x, x0), x1));
            if (d < distance) { best = item; distance = d; }
        }
        return best;
    }

    function setHover(event) {
        const box = stage.getBoundingClientRect(), x = event.clientX - box.left, y = event.clientY - box.top;
        const node = event.target.closest?.('.tl-card');
        if (node?.group) { // moving across a stack leafs through it
            const { first, last, x: left } = node.group, part = (x - (left - offset)) / cardW;
            hover = items[first + Math.min(last - first, Math.max(0, Math.floor(part * (last - first + 1))))] || null;
        } else hover = itemAt(x, y);
        pointerX = event.pointerType === 'mouse' && !node ? x : null;
        stage.style.cursor = hover && !node ? 'pointer' : '';
        invalidate();
    }

    function bindStage() {
        const pointers = new Map();
        let drag = null, pinch = null, dragged = false;
        const local = (e) => e.clientX - stage.getBoundingClientRect().left;

        stage.addEventListener('pointerdown', (e) => {
            if (!axis || e.button) return;
            stopAnimation();
            if (!pointers.size) dragged = false;
            pointers.set(e.pointerId, local(e));
            drag = { x: local(e), from: local(e) };
            if (pointers.size === 2) {
                const [a, b] = [...pointers.values()];
                pinch = { distance: Math.max(20, Math.abs(a - b)), scale: axis.scale, time: axis.time(offset + (a + b) / 2) };
                dragged = true;
            }
        });
        stage.addEventListener('pointermove', (e) => {
            if (!axis) return;
            if (!pointers.has(e.pointerId)) { setHover(e); return; }
            const x = local(e);
            pointers.set(e.pointerId, x);
            if (pinch && pointers.size === 2) {
                const [a, b] = [...pointers.values()];
                setView(pinch.scale * Math.max(20, Math.abs(a - b)) / pinch.distance, pinch.time, (a + b) / 2);
                return;
            }
            if (!dragged && Math.abs(x - drag.from) < 5) return;
            if (!dragged) {
                // Only now, since capturing at once would take the click away from the cards.
                stage.setPointerCapture(e.pointerId);
                stage.classList.add('tl-dragging');
                dragged = true;
                hover = null;
                pointerX = null;
            }
            panBy(drag.x - x);
            drag.x = x;
        });
        const release = (e) => {
            pointers.delete(e.pointerId);
            pinch = null;
            const left = [...pointers.values()];
            if (left.length) drag = { x: left[0], from: left[0] };
            else stage.classList.remove('tl-dragging');
        };
        stage.addEventListener('pointerup', release);
        stage.addEventListener('pointercancel', release);
        stage.addEventListener('pointerleave', (e) => {
            if (!dragged) pointers.delete(e.pointerId);
            hover = null;
            pointerX = null;
            invalidate();
        });
        stage.addEventListener('click', (e) => {
            if (!axis) return;
            if (dragged) { dragged = false; e.stopPropagation(); return; }
            const node = e.target.closest('.tl-card');
            if (node) { activate(node, e); return; }
            const box = stage.getBoundingClientRect(), item = itemAt(e.clientX - box.left, e.clientY - box.top);
            if (item) activate({ item }, e);
            else { current = null; invalidate(); }
        });
        stage.addEventListener('dblclick', (e) => {
            if (!axis || e.target.closest('.tl-card') || itemAt(local(e), e.clientY - stage.getBoundingClientRect().top)) return;
            zoomAt(3, local(e), true);
        });
        // Plain vertical scrolling is left to the page.
        stage.addEventListener('wheel', (e) => {
            if (!axis) return;
            const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? width : 1;
            if (e.ctrlKey || e.metaKey) {
                e.preventDefault();
                zoomAt(Math.exp(-Math.max(-60, Math.min(60, e.deltaY * unit)) * .01), local(e));
            } else if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
                e.preventDefault();
                stopAnimation();
                panBy((e.deltaX || e.deltaY) * unit);
            }
        }, { passive: false });
        stage.addEventListener('keydown', (e) => {
            if (!axis || e.ctrlKey || e.metaKey || e.altKey || e.target.closest('.tl-menu')) return;
            if (document.body.classList.contains('player-open')) return; // these keys control the player then
            const act = {
                ArrowLeft: () => stepClip(-1), ArrowRight: () => stepClip(1),
                Home: () => goTo(items[0]), End: () => goTo(items[items.length - 1]),
                '+': () => zoomAt(1.8, focusX(), true), '=': () => zoomAt(1.8, focusX(), true),
                '-': () => zoomAt(1 / 1.8, focusX(), true), 0: () => showAll(true),
                Enter: () => current && activate({ item: current }, e), ' ': () => current && activate({ item: current }, e),
            }[e.key];
            if (!act) return;
            e.preventDefault();
            e.stopPropagation();
            act();
        });
        for (const host of [ui.undatedItems, ui.listItems]) {
            host.addEventListener('click', (e) => {
                const node = e.target.closest('.tl-card');
                if (!node) return;
                const menu = e.target.closest('.tl-menu');
                // The player and the menu open beneath a modal dialog.
                if (host === ui.listItems && !(opts.isSelecting() && !menu)) listDialog.close();
                activate(node, e);
                node.classList.toggle('tl-selected', opts.isSelected(node.item.card));
            });
            host.addEventListener('keydown', (e) => {
                if (!['Enter', ' '].includes(e.key) || !e.target.matches('.tl-card')) return;
                e.preventDefault();
                e.target.click();
            });
        }
    }

    function focusX() {
        if (!current) return width / 2;
        const x = axis.x(current.ts) - offset;
        return x >= 0 && x <= width ? x : width / 2;
    }

    // ---------------------------------------------------------------- Set up

    const button = (key, iconName, title, text = '') => `<button type="button" class="view-btn" data-tl="${key}" title="${title}"${text ? '' : ` aria-label="${title}"`}><i class="fas ${iconName}" aria-hidden="true"></i>${text}</button>`;

    function build() {
        root.innerHTML = `
            <div class="tl-bar">
                <div class="tl-summary"><strong data-tl="range"></strong><span data-tl="counts"></span></div>
                <div class="tool-group" role="group" aria-label="Time scale">
                    ${button('elastic', 'fa-compress', 'Squeeze long gaps between videos. Footage stays to scale.', 'Elastic gaps')}
                    ${button('local', 'fa-clock', '', '<span data-tl="zone"></span>')}
                </div>
                <div class="tool-group" role="group" aria-label="Move and zoom">
                    ${button('previous', 'fa-chevron-left', 'Previous video')}${button('next', 'fa-chevron-right', 'Next video')}
                    ${button('zoomOut', 'fa-magnifying-glass-minus', 'Zoom out')}${button('zoomIn', 'fa-magnifying-glass-plus', 'Zoom in')}
                    ${button('fit', 'fa-arrows-left-right-to-line', 'Show everything')}
                </div>
            </div>
            <div class="tl-legend" data-tl="legend" role="group" aria-label="Folders"></div>
            <div class="tl-frame">
                <canvas class="tl-overview" aria-hidden="true" title="Everything at true scale. Drag the window to move, or drag across a period to zoom to it."></canvas>
                <div class="tl-stage" tabindex="0" role="application" aria-label="Timeline of videos. Left and right arrows step through videos, Enter plays, plus and minus zoom, 0 shows everything.">
                    <canvas aria-hidden="true"></canvas><div class="tl-cards"></div>
                </div>
                <p class="tl-readout"></p>
            </div>
            <div class="empty-state tl-empty"><i class="fas fa-timeline" aria-hidden="true"></i><h2 data-tl="emptyTitle"></h2><p data-tl="emptyText"></p>
                <p><button type="button" class="btn btn-primary" data-tl="include"><i class="fas fa-layer-group" aria-hidden="true"></i> Include all subfolders</button></p></div>
            <section class="tl-undated" data-tl="undated" aria-label="Videos without a date">
                <h2 class="section-title"><i class="fas fa-calendar-xmark" aria-hidden="true"></i> Not on the timeline <span class="count" data-tl="undatedCount"></span></h2>
                <p>These have no creation time in their metadata, so their place is unknown.</p>
                <div class="tl-strip" data-tl="undatedItems"></div>
            </section>
            <dialog class="gallery-dialog tl-dialog" aria-labelledby="tlListTitle"><form method="dialog">
                <header><h2 id="tlListTitle" data-tl="listTitle"></h2><button type="submit" class="gallery-dialog-close" aria-label="Close"><i class="fas fa-xmark"></i></button></header>
                <p class="muted" data-tl="listNote"></p><div class="tl-list" data-tl="listItems"></div></form></dialog>
            <div class="visually-hidden" aria-live="polite" data-tl="live"></div>`;
        root.querySelectorAll('[data-tl]').forEach(node => { ui[node.dataset.tl] = node; });
        stage = root.querySelector('.tl-stage');
        canvas = stage.querySelector('canvas');
        ctx = canvas.getContext('2d');
        layer = stage.querySelector('.tl-cards');
        over = root.querySelector('.tl-overview');
        octx = over.getContext('2d');
        readout = root.querySelector('.tl-readout');
        listDialog = root.querySelector('dialog');
        live = ui.live;
    }

    function renderToggles() {
        ui.elastic.setAttribute('aria-pressed', String(settings.elastic));
        ui.local.setAttribute('aria-pressed', String(settings.local));
        ui.zone.textContent = settings.local ? 'Local time' : 'UTC';
        ui.local.title = settings.local
            ? 'Converted from UTC to the time zone of this browser; click for the time as tagged'
            : 'Times as tagged in the files (UTC; many cameras store their own clock time here); click to convert to local time';
    }

    function init(options) {
        opts = options;
        root = options.root;
        build();
        renderToggles();
        bindStage();
        bindOverview();
        ui.previous.onclick = () => stepClip(-1);
        ui.next.onclick = () => stepClip(1);
        ui.zoomIn.onclick = () => zoomAt(2.5, focusX(), true);
        ui.zoomOut.onclick = () => zoomAt(1 / 2.5, focusX(), true);
        ui.fit.onclick = () => axis && showAll(true);
        ui.include.onclick = () => opts.onIncludeSubfolders();
        ui.elastic.onclick = () => {
            settings.elastic = !settings.elastic;
            localStorage.setItem('timelineElastic', String(settings.elastic));
            renderToggles();
            stopAnimation();
            sync(axis && showsAll());
        };
        ui.local.onclick = () => {
            settings.local = !settings.local;
            localStorage.setItem('timelineLocalTime', String(settings.local));
            renderToggles();
            invalidate();
        };
        // Moves, renames, favorites and selections all show up as changes of the cards.
        const observer = new MutationObserver(queueSync);
        document.querySelectorAll('#videosGallery, #clipsGallery').forEach(gallery => observer.observe(gallery, {
            subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'hidden', 'data-favorite', 'data-path'],
        }));
        new ResizeObserver(() => {
            if (!active || !axis || stage.clientWidth === width || !stage.clientWidth) return;
            const all = showsAll(), time = axis.time(offset);
            resize();
            if (all) showAll(); else setView(axis.scale, time, 0);
        }).observe(stage);
    }

    return {
        init,
        setActive(on) {
            active = on;
            root.hidden = !on;
            document.body.classList.toggle('timeline-view', on);
            if (on) sync(); else stopAnimation();
        },
        setCardSize(value) {
            const next = Math.round(Math.min(Math.max(value, 120), 400));
            if (next === cardSize) return;
            cardSize = next;
            if (!active || !axis) return;
            const all = showsAll(), time = axis.time(offset + width / 2);
            resize();
            if (all) showAll(); else setView(axis.scale, time, width / 2);
        },
        /** After a search: show all matches. */
        fit: () => sync(true),
        /** Cards in the order of the timeline, undated ones last. */
        order: () => [...items, ...undated].map(item => item.card),
        /** Marks the video that started playing, so it is easy to find after closing the player. */
        reveal(card) {
            const item = active && axis && items.find(i => i.card === card);
            if (item) goTo(item, false);
        },
    };
})();
