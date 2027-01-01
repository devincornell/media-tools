/* Draws one frame of a clip on a canvas the way src/mediatools/application/editor/clip_graph.py renders it, as far as a
 * browser can do that quickly. Effects it can't imitate are shown when paused, as a still from the server.
 */
const SERVER_ONLY = new Set(['graph', 'sharpen', 'denoise']);
const small = document.createElement('canvas');
const canFilter = 'filter' in CanvasRenderingContext2D.prototype;

export const needsStill = (clip) => clip.effects.some(e => e.enabled && SERVER_ONLY.has(e.kind));

export function withDefaults(effect, info) {
    return { ...Object.fromEntries((info?.params || []).map(p => [p.name, p.default])), ...effect.params };
}

// A picture of w x h that `draw` paints at the origin; effects wrap it.
function transformed(picture, effect, p) {
    const { w, h, draw } = picture;
    const over = (paint) => ({ ...picture, draw: (ctx, scale) => { draw(ctx, scale); ctx.save(); paint(ctx); ctx.restore(); } });
    const filtered = (filter) => ({ ...picture, filters: (scale) => `${picture.filters(scale)} ${filter(scale)}` });
    switch (effect.kind) {
        case 'zoom': {
            const zoom = p.zoom / 100, zw = w / zoom, zh = h / zoom;
            const x = (w - zw) * (p.x + 100) / 200, y = (h - zh) * (p.y + 100) / 200;
            return { ...picture, w: zw, h: zh, draw: (ctx, s) => { ctx.translate(-x, -y); draw(ctx, s); } };
        }
        case 'turn': {
            const quarter = p.rotate === '90' || p.rotate === '270', tw = quarter ? h : w, th = quarter ? w : h;
            return { ...picture, w: tw, h: th, draw: (ctx, s) => {
                if (p.mirror === 'horizontal') { ctx.translate(tw, 0); ctx.scale(-1, 1); }
                if (p.mirror === 'vertical') { ctx.translate(0, th); ctx.scale(1, -1); }
                ctx.translate(tw / 2, th / 2);
                ctx.rotate(Number(p.rotate) * Math.PI / 180);
                ctx.translate(-w / 2, -h / 2);
                draw(ctx, s);
            } };
        }
        case 'bw': return filtered(() => 'grayscale(1)');
        case 'blur': return filtered((scale) => `blur(${(h * p.amount / 2500 * scale).toFixed(2)}px)`);
        case 'color': {
            const result = filtered(() => `contrast(${1 + p.contrast / 100}) brightness(${1 + p.brightness / 100}) saturate(${1 + p.saturation / 100})`);
            if (!p.warmth) return result;
            return { ...result, draw: (ctx, s) => {
                draw(ctx, s);
                ctx.save();
                ctx.globalCompositeOperation = 'soft-light';
                ctx.globalAlpha = Math.abs(p.warmth) / 130;
                ctx.fillStyle = p.warmth > 0 ? '#ff8a1f' : '#2f8dff';
                ctx.fillRect(0, 0, w, h);
                ctx.restore();
            } };
        }
        case 'vignette': return over((ctx) => {
            const shade = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, Math.hypot(w, h) / 2);
            const edge = 1 - Math.cos(1.2 * p.amount / 100) ** 4;
            shade.addColorStop(0, 'transparent');
            shade.addColorStop(0.5, `rgba(0,0,0,${edge * 0.28})`);
            shade.addColorStop(1, `rgba(0,0,0,${edge})`);
            ctx.fillStyle = shade;
            ctx.fillRect(0, 0, w, h);
        });
        default: return picture;
    }
}

function paint(ctx, picture, x, y, w, h) {
    const scale = w / picture.w;
    ctx.save();
    ctx.beginPath();
    ctx.rect(x, y, w, h);
    ctx.clip();
    ctx.translate(x, y);
    ctx.scale(scale, h / picture.h);
    const filter = picture.filters(scale).trim();
    if (canFilter && filter) ctx.filter = filter;
    picture.draw(ctx, scale);
    ctx.restore();
}

function text(ctx, p, W, H) {
    if (!p.text.trim()) return;
    const size = Math.max(6, H * p.size / 100), margin = H * 0.06;
    ctx.save();
    ctx.font = `${size}px "DejaVu Sans", Verdana, sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const box = ctx.measureText(p.text), height = size * 0.95;
    const y = p.position === 'top' ? margin + height / 2 : p.position === 'middle' ? H / 2 : H - margin - height / 2;
    if (p.background === 'box') {
        const pad = H * 0.015;
        ctx.fillStyle = 'rgba(0,0,0,0.55)';
        ctx.fillRect(W / 2 - box.width / 2 - pad, y - height / 2 - pad, box.width + 2 * pad, height + 2 * pad);
    } else {
        ctx.lineWidth = Math.max(1, H * 0.006);
        ctx.lineJoin = 'round';
        ctx.strokeStyle = 'rgba(0,0,0,0.7)';
        ctx.strokeText(p.text, W / 2, y);
    }
    ctx.fillStyle = '#fff';
    ctx.fillText(p.text, W / 2, y);
    ctx.restore();
}

/* source: a video, image or bitmap of sw x sh pixels. effectInfo: kind -> description from the server.
 * darkness: 0-1, for fades. */
export function drawClip(ctx, source, sw, sh, clip, frame, effectInfo, darkness = 0) {
    const W = ctx.canvas.width, H = ctx.canvas.height;
    ctx.fillStyle = '#000';
    ctx.fillRect(0, 0, W, H);
    if (!sw || !sh) return;
    let picture = { w: sw, h: sh, filters: () => '', draw: (c) => c.drawImage(source, 0, 0, sw, sh) };
    const active = clip.effects.filter(e => e.enabled && effectInfo.has(e.kind)).map(e => [e, withDefaults(e, effectInfo.get(e.kind))]);
    for (const [effect, params] of active) picture = transformed(picture, effect, params);

    const fit = clip.fit || frame.fit;
    const grow = fit === 'cover' ? Math.max : Math.min;
    const scale = grow(W / picture.w, H / picture.h);
    const w = picture.w * scale, h = picture.h * scale;
    if (fit === 'blur') {
        small.width = 32;
        small.height = Math.max(2, Math.round(32 * H / W));
        const cover = Math.max(small.width / picture.w, small.height / picture.h);
        const bw = picture.w * cover, bh = picture.h * cover;
        paint(small.getContext('2d'), picture, (small.width - bw) / 2, (small.height - bh) / 2, bw, bh);
        ctx.imageSmoothingQuality = 'high';
        ctx.drawImage(small, 0, 0, W, H);
        ctx.fillStyle = 'rgba(0,0,0,0.16)';
        ctx.fillRect(0, 0, W, H);
    }
    paint(ctx, picture, (W - w) / 2, (H - h) / 2, w, h);
    for (const [effect, params] of active) if (effect.kind === 'text') text(ctx, params, W, H);
    shade(ctx, darkness);
}

export function shade(ctx, darkness) {
    if (darkness <= 0) return;
    ctx.fillStyle = `rgba(0,0,0,${Math.min(1, darkness)})`;
    ctx.fillRect(0, 0, ctx.canvas.width, ctx.canvas.height);
}

// How far a clip is faded out, 0-1, `t` seconds after its start.
export function fadeAt(item, t, duration) {
    const into = item.fade_in ? Math.max(0, 1 - t / Math.min(item.fade_in, duration)) : 0;
    const out = item.fade_out ? Math.max(0, 1 - (duration - t) / Math.min(item.fade_out, duration)) : 0;
    return Math.min(1, Math.max(into, out));
}
