/* Turns a compiled ffstudio graph plus chosen files into the `items` of POST /api/studio/run.
 * Shared by the ffstudio run dialog and the jobs page.
 *
 *   StudioRun.buildItems(compiled, inputs, outputs, graphName)
 *     compiled:  CompileView from POST /api/studio/compile
 *     inputs:    { [input node id]: [file, ...] }   (one input may list several files: one run per file)
 *     outputs:   { [output node id]: { dir, name } } (name may use {stem} {name} {ext} {graph} {n} {date} {output})
 *   returns { items } or { items?, error }
 */
window.StudioRun = (function () {
    function slug(s) {
        return s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40) || 'graph';
    }
    const joinPath = (dir, name) => (!dir || dir === '.' ? name : `${dir.replace(/\/+$/, '')}/${name}`);

    function buildItems(compiled, runInputs, runOutputs, graphName) {
        const c = compiled;
        const multi = c.inputs.filter(i => (runInputs[i.node] || []).length > 1);
        if (multi.length > 1) return { error: 'Only one input can have several files (that input is processed as a batch).' };
        for (const i of c.inputs) if (!(runInputs[i.node] || []).length) return { error: `Choose a file for input "${i.name}".` };
        const batch = multi[0];
        const primary = batch || c.inputs[0];
        const files = batch ? runInputs[batch.node] : [null];
        const date = new Date().toISOString().slice(0, 10).replace(/-/g, '');
        const width = String(files.length).length;
        const items = files.map((file, idx) => {
            const inputs = {};
            for (const i of c.inputs) inputs[i.node] = batch && i.node === batch.node ? file : runInputs[i.node][0];
            const src = primary ? inputs[primary.node] : '';
            const base = src ? src.split('/').pop() : 'output';
            const dot = base.lastIndexOf('.');
            const vars = {
                stem: dot > 0 ? base.slice(0, dot) : base, name: base, ext: dot > 0 ? base.slice(dot + 1) : '',
                graph: slug(graphName), n: String(idx + 1).padStart(width, '0'), date,
            };
            const outputs = {};
            for (const o of c.outputs) {
                const r = runOutputs[o.node];
                const name = r.name.replace(/\{(\w+)\}/g, (m, k) => (k === 'output' ? o.name : k in vars ? vars[k] : m));
                outputs[o.node] = joinPath(r.dir.trim(), name);
            }
            return { inputs, outputs };
        });
        const seen = new Set();
        for (const it of items) for (const p of Object.values(it.outputs)) {
            if (seen.has(p)) return { items, error: `Two runs would write ${p}: add {stem} or {n} to the file name.` };
            seen.add(p);
        }
        return { items };
    }

    return { buildItems, slug, joinPath };
})();
