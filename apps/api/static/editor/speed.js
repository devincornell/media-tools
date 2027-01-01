/* The same speed calculation as src/mediatools/video/speed_curve.py, so that the preview matches what is rendered.
 * Keep the two in step; tests/test_editor.py compares them.
 */
export const MIN_SPEED = 0.02;
export const MAX_SPEED = 50;
const PIECES_PER_RAMP = 24;

export const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

export class SpeedCurve {
    // points: [{ at, speed, shape: 'smooth' | 'linear' | 'hold' }] in order of `at` (source seconds)
    constructor(points) {
        this.points = points;
    }

    speedAt(at) {
        const p = this.points;
        if (at < p[0].at) return p[0].speed;
        for (let i = 0; i + 1 < p.length; i++) {
            const a = p[i], b = p[i + 1];
            if (at >= b.at) continue;
            if (a.shape === 'hold' || a.speed === b.speed) return a.speed;
            let u = (at - a.at) / (b.at - a.at);
            if (a.shape === 'smooth') u = u * u * (3 - 2 * u);
            return Math.exp(Math.log(a.speed) * (1 - u) + Math.log(b.speed) * u);
        }
        return p[p.length - 1].speed;
    }

    // Constant-speed pieces [source start, source end, output seconds], in absolute source time.
    pieces(start, end) {
        const p = this.points;
        const edges = [start, ...p.map(q => q.at).filter(at => at > start && at < end), end];
        const result = [];
        for (let k = 0; k + 1 < edges.length; k++) {
            const a = edges[k], b = edges[k + 1];
            const i = p.findIndex((q, j) => j + 1 < p.length && q.at <= a && a < p[j + 1].at && q.shape !== 'hold' && q.speed !== p[j + 1].speed);
            if (i < 0) {
                result.push([a, b, (b - a) / this.speedAt(a)]);
                continue;
            }
            const before = p[i], after = p[i + 1];
            const n = Math.max(4, Math.ceil(PIECES_PER_RAMP * (b - a) / (after.at - before.at)));
            const step = (b - a) / n;
            for (let j = 0; j < n; j++) {
                const s = a + step * j;
                const right = j === n - 1 && b === after.at ? after.speed : this.speedAt(s + step);
                result.push([s, s + step, step / 6 * (1 / this.speedAt(s) + 4 / this.speedAt(s + step / 2) + 1 / right)]);
            }
        }
        return result;
    }

    map(start, end) {
        return new TimeMap(this, start, end);
    }
}

/* Converts between source time and output time (from 0) for the part of a video from `start` to `end`. */
export class TimeMap {
    constructor(curve, start, end) {
        this.curve = curve;
        this.start = start;
        this.end = end;
        let at = 0;
        this.pieces = curve.pieces(start, end).map(([a, b, output]) => {
            const piece = { a, b, output, at };
            at += output;
            return piece;
        });
        this.duration = at;
    }

    toOutput(source) {
        if (source <= this.start) return 0;
        if (source >= this.end) return this.duration;
        const p = this.pieces.find(q => source < q.b) || this.pieces[this.pieces.length - 1];
        return p.at + p.output * (source - p.a) / (p.b - p.a);
    }

    toSource(output) {
        if (output <= 0) return this.start;
        if (output >= this.duration) return this.end;
        const p = this.pieces.find(q => output < q.at + q.output) || this.pieces[this.pieces.length - 1];
        return p.a + (p.b - p.a) * (output - p.at) / p.output;
    }

    speedAt(source) {
        return this.curve.speedAt(source);
    }
}
