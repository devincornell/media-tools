/* The "new job" form in a dialog, shown over whatever page opened it. Used by the gallery's card menus and the jobs page.
 *
 *   JobForm.open({
 *       kind: 'optical_flow',              // preselected task (default: a rescan)
 *       title: 'Particle simulation',      // names the one task this dialog is for, which hides the task selector
 *       videoRel: 'Library/a/clip.mp4',    // path on disk to fill in for optical_flow, transcribe and studio
 *       outputDir: 'Library/b',            // folder on disk for new files (default: next to the video)
 *       subject: 'Library/c/clip.mp4',     // shown under the title instead of the path on disk
 *       video: '/abs/clip.mp4',            // the same as an absolute path (optical_flow and transcribe)
 *       embed: true,                       // transcribe: also write the transcript into the file
 *       graphId: '...',                    // studio: saved graph to run
 *       path: 'Library/a',                 // folder to fill in for the folder tasks
 *       onQueued: (jobIds) => {},
 *   });
 *   JobForm.runAgain(item, { onQueued });  // refilled from an item of GET /api/media-jobs
 *
 * Needs picker.js, studiorun.js and clipform.js. Element ids are prefixed with `jf-` to stay clear of the host page's.
 */
window.JobForm = (function () {
const CSS = `
    .jf-hidden { display: none !important; }
    .jf-overlay .row { display: flex; flex-wrap: wrap; gap: var(--s-3) var(--s-4); align-items: end; }
    .jf-overlay .row > label:has(.field) { flex: 1 1 22rem; }
    .jf-overlay .field { display: flex; gap: var(--s-2); }
    .jf-overlay .field input { flex: 1; min-width: 0; }
    .jf-overlay .msg { min-height: 1.4em; margin-top: var(--s-3); font-size: 14px; }
    .jf-overlay .msg.error, .jf-overlay .danger { color: var(--danger); }
    .jf-overlay .msg.ok { color: var(--success); }
    .jf-overlay .danger { font-size: 13px; }
    .jf-overlay .montage { display: grid; gap: var(--s-4); margin-top: var(--s-4); }
    .jf-overlay .montage fieldset { margin: 0; padding: var(--s-4); border: 1px solid var(--border); border-radius: var(--r-md); }
    .jf-overlay .montage legend { padding: 0 var(--s-2); font-size: 12px; font-weight: 600; letter-spacing: 0.05em; text-transform: uppercase; color: var(--text-3); }
    .jf-overlay .montage details > summary { margin-bottom: var(--s-3); font-size: 14px; color: var(--text-2); cursor: pointer; }
    .jf-overlay .montage details > summary:hover { color: var(--text); }
    .jf-overlay .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(13rem, 1fr)); gap: var(--s-3) var(--s-4); align-items: end; }
    .jf-overlay .grid .wide { grid-column: 1 / -1; }
    .jf-overlay .montage input[type=text], .jf-overlay .montage input[type=number], .jf-overlay .montage input[type=datetime-local], .jf-overlay .montage select, .jf-overlay .montage textarea { width: 100%; min-width: 0; }
    .jf-overlay .checks { display: flex; flex-wrap: wrap; gap: var(--s-2) var(--s-5); }
    .jf-overlay { position: fixed; inset: 0; z-index: 900; display: flex; align-items: flex-start; justify-content: center; padding: 4vh var(--s-4); overflow-y: auto; background: rgba(0, 0, 0, 0.6); }
    .jf-box { width: min(980px, 100%); margin: auto 0; padding: var(--s-5); background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-lg, 12px); box-shadow: 0 20px 60px rgba(0, 0, 0, 0.5); }
    .jf-head { display: flex; align-items: center; justify-content: space-between; gap: var(--s-3); margin-bottom: var(--s-4); }
    .jf-head h2 { margin: 0; }
    .jf-foot { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-3); margin-top: var(--s-4); }
    .jf-overlay .preview { margin: 0; padding-left: 1.2rem; font: 12px/1.6 var(--mono); overflow-wrap: anywhere; color: var(--text-2); }
    .jf-overlay:focus { outline: none; }
    .jf-overlay .target { font: 13px var(--mono); overflow-wrap: anywhere; }
`;
const FORM = `
<form id="jf-jobForm">
    <div class="row">
        <label data-task>Task
            <select id="jf-kind">
                <option value="reindex">Rescan index</option>
                <option value="cleanup">Clean up videos</option>
                <option value="move">Move into library + rescan</option>
                <option value="montage">Create montage</option>
                <option value="compilation">Compile clips in order</option>
                <option value="optical_flow">Particle simulation</option>
                <option value="transcribe">Transcribe with Whisper</option>
                <option value="studio">ffstudio graph</option>
                <option value="thumbnails" data-rerun-only hidden>Generate thumbnails (run again)</option>
                <option value="convert_mp4" data-rerun-only hidden>Convert to MP4 (run again)</option>
                <option value="move_item" data-rerun-only hidden>Move item (run again)</option>
                <option value="delete_item" data-rerun-only hidden>Delete item (run again)</option>
            </select>
        </label>
        <label data-for="reindex thumbnails convert_mp4 cleanup">Folder (starts with the library name; . for every library)
            <span class="field"><input type="text" id="jf-path" value="."><button type="button" data-pick="path">Browse&hellip;</button></span>
        </label>
        <label data-for="move_item delete_item">Item (starts with the library name)
            <span class="field"><input type="text" id="jf-itemPath"><button type="button" data-pick="itemPath">Browse item&hellip;</button></span>
        </label>
        <label data-for="move">Source directory (absolute)
            <span class="field"><input type="text" id="jf-source" placeholder="/path/inside/an/allowed/root"><button type="button" data-pick="source">Browse&hellip;</button></span>
        </label>
        <label data-for="move">Destination (starts with the library name; created if missing)
            <span class="field"><input type="text" id="jf-dest" placeholder="Library/new/folder"><button type="button" data-pick="dest">Browse&hellip;</button></span>
        </label>
        <label data-for="move">Parallel workers
            <input type="number" id="jf-workers" value="4" min="1" max="16">
        </label>
    </div>
    <div class="row" data-for="thumbnails" style="margin-top: 0.75rem">
        <label>Parallel workers
            <input type="number" id="jf-thumbOnlyWorkers" placeholder="default" title="Leave empty to use the number in Admin" min="1" max="16">
        </label>
        <label class="check"><input type="checkbox" id="jf-thumbOnlyOverwrite"> Regenerate existing thumbnails</label>
    </div>
    <div class="row" data-for="move_item" style="margin-top: 0.75rem">
        <label>Destination folder (starts with the library name)
            <span class="field"><input type="text" id="jf-itemDest" value="."><button type="button" data-pick="itemDest">Browse&hellip;</button></span>
        </label>
        <label>New name (optional)
            <input type="text" id="jf-itemName">
        </label>
        <label>Parallel workers
            <input type="number" id="jf-itemWorkers" value="4" min="1" max="16">
        </label>
        <label class="check"><input type="checkbox" id="jf-itemMerge"> Merge folder contents into destination</label>
    </div>
    <p class="danger" data-for="delete_item">This permanently deletes the item and everything inside it.</p>
    <div class="row" data-for="reindex" style="margin-top: 0.75rem">
        <label class="check"><input type="checkbox" id="jf-thumbs"> Also generate thumbnails</label>
        <label class="thumb-opt">Thumbnail workers
            <input type="number" id="jf-thumbWorkers" placeholder="default" title="Leave empty to use the number in Admin" min="1" max="16">
        </label>
        <label class="check thumb-opt"><input type="checkbox" id="jf-overwrite"> Regenerate existing thumbnails</label>
        <label title="Embedded subtitles are always read into the database">Subtitle workers
            <input type="number" id="jf-subtitleWorkers" value="2" min="1" max="16">
        </label>
        <label class="check"><input type="checkbox" id="jf-overwriteSubtitles"> Re-read embedded subtitles already stored</label>
    </div>
    <div class="row" data-for="cleanup" style="margin-top: 0.75rem">
        <label class="check"><input type="checkbox" id="jf-deleteEmpty" checked> Empty files</label>
        <label class="check"><input type="checkbox" id="jf-deleteUnprobable"> Unprobable files</label>
        <label class="check"><input type="checkbox" id="jf-deleteDuplicates"> Duplicates (same folder)</label>
        <label class="check"><input type="checkbox" id="jf-dryRun" checked> Dry run (report only)</label>
        <span id="jf-dryRunWarning" class="danger jf-hidden">Files will be permanently deleted.</span>
    </div>
    <div class="montage" data-for="montage">
        <fieldset>
            <legend>Source videos</legend>
            <div class="grid">
                <label class="wide">Directories to search (absolute, one per line)
                    <textarea id="jf-mSources" rows="3" placeholder="/path/inside/an/allowed/root"></textarea>
                    <span class="field">
                        <button type="button" class="small" data-pick="mSourceExt">Add from source folders&hellip;</button>
                        <button type="button" class="small" data-pick="mSourceGallery">Add from gallery&hellip;</button>
                    </span>
                </label>
                <label>Created from (UTC, optional)
                    <input type="datetime-local" id="jf-mStart" step="1">
                </label>
                <label>Created to (UTC, optional)
                    <input type="datetime-local" id="jf-mEnd" step="1">
                </label>
                <label>Filename contains (optional)
                    <input type="text" id="jf-mName" placeholder="GX">
                </label>
            </div>
        </fieldset>
        <fieldset>
            <legend>Montage</legend>
            <div class="grid">
                <label class="wide">Output file (library/folder/name.mp4)
                    <span class="field"><input type="text" id="jf-mOutput" placeholder="Library/montages/trip.mp4"><button type="button" data-pick="mOutput">Browse&hellip;</button></span>
                </label>
                <label>Length by
                    <select id="jf-mMode">
                        <option value="target">Target montage length</option>
                        <option value="ratio">One clip per N seconds of footage</option>
                    </select>
                </label>
                <label id="jf-mTargetLabel">Target length (minutes) <input type="number" id="jf-mTarget" value="10" min="0.1" step="any"></label>
                <label id="jf-mRatioLabel" class="jf-hidden">Seconds of footage per clip <input type="number" id="jf-mRatio" value="90" min="1" step="any"></label>
                <label>Clip duration (s) <input type="number" id="jf-mDuration" value="2" min="0.1" step="any"></label>
            </div>
        </fieldset>
        <fieldset>
            <legend>Video format</legend>
            <div class="grid">
                <label>Width <input type="number" id="jf-mWidth" value="1920" min="16" max="7680"></label>
                <label>Height <input type="number" id="jf-mHeight" value="1080" min="16" max="4320"></label>
                <label>FPS <input type="number" id="jf-mFps" value="30" min="1" max="240"></label>
            </div>
        </fieldset>
        <details>
            <summary>Advanced options</summary>
            <div class="grid">
                <label>Parallel workers <input type="number" id="jf-mWorkers" value="2" min="1" max="16"></label>
                <label>Random seed <input type="number" id="jf-mSeed" value="0"></label>
                <label>Max clips per video <input type="number" id="jf-mMaxPer" min="1" placeholder="no limit"></label>
                <label>Max total clips <input type="number" id="jf-mMaxTotal" min="1" placeholder="no limit"></label>
                <div class="checks wide">
                    <label class="check"><input type="checkbox" id="jf-mShuffle"> Shuffle clips</label>
                    <label class="check"><input type="checkbox" id="jf-mCuda"> Use CUDA</label>
                    <label class="check"><input type="checkbox" id="jf-mOverwrite"> Overwrite existing output</label>
                </div>
            </div>
        </details>
    </div>
    <div id="jf-compilationHost" data-for="compilation" style="margin-top: var(--s-4)"></div>
    <div class="montage" data-for="optical_flow">
        <fieldset>
            <legend>Source video</legend>
            <div class="grid">
                <label class="wide">Video (absolute path)
                    <input type="text" id="jf-fVideo" placeholder="/path/inside/an/allowed/root/clip.mp4">
                    <span class="field">
                        <button type="button" class="small" data-pick="fVideoGallery">Choose from gallery&hellip;</button>
                        <button type="button" class="small" data-pick="fVideoSource" id="jf-fVideoSourceBtn">Choose from source folders&hellip;</button>
                    </span>
                </label>
                <label>Max frame pairs <input type="number" id="jf-fMaxFrames" min="1" placeholder="whole video"></label>
                <label>Frame step <input type="number" id="jf-fStep" value="1" min="1" max="600"></label>
            </div>
        </fieldset>
        <fieldset>
            <legend>Flow estimation</legend>
            <div class="grid">
                <label>Algorithm
                    <select id="jf-fAlgorithm">
                        <option value="raft">RAFT (deep learning, GPU)</option>
                        <option value="dis">DIS (fast, CPU)</option>
                        <option value="farneback">Farneback (classical)</option>
                    </select>
                </label>
                <label data-algo="raft">RAFT model
                    <select id="jf-fRaftVariant"><option value="small">small</option><option value="large">large</option></select>
                </label>
                <label data-algo="raft">RAFT max height (rows) <input type="number" id="jf-fRaftHeight" value="360" min="16" max="2160"></label>
                <label data-algo="raft">RAFT refinement iterations <input type="number" id="jf-fRaftUpdates" min="1" max="64" placeholder="model default"></label>
                <label data-algo="dis">DIS preset
                    <select id="jf-fDisPreset"><option>ultrafast</option><option>fast</option><option selected>medium</option></select>
                </label>
                <label>Cache height (rows, 0 = full) <input type="number" id="jf-fCacheHeight" value="360" min="0" max="4320"></label>
                <label class="wide jf-hidden" id="jf-fCacheDirField">Cache directory (absolute; empty for the server default)
                    <input type="text" id="jf-fCacheDir" spellcheck="false">
                    <span class="field">
                        <button type="button" class="small" data-pick="fCacheGallery">Choose in gallery&hellip;</button>
                        <button type="button" class="small" data-pick="fCacheSource" id="jf-fCacheSourceBtn">Choose in source folders&hellip;</button>
                    </span>
                </label>
                <div class="checks wide">
                    <label class="check"><input type="checkbox" id="jf-fCacheEnabled"> Keep flow cache after the job</label>
                    <label class="check jf-hidden" id="jf-fRecomputeField"><input type="checkbox" id="jf-fRecompute"> Recompute cached flow</label>
                </div>
                <p class="muted wide" style="margin: 0; font-size: 13px">Temporary flow files are used while the simulation runs and deleted afterwards. Keep the cache only if you want later jobs or interruptions to reuse them.</p>
            </div>
        </fieldset>
        <fieldset>
            <legend><label class="check"><input type="checkbox" id="jf-fOverlayEnabled"> Flow overlay video (optional)</label></legend>
            <div class="grid" id="jf-fOverlayFields">
                <label class="wide">Output file (library/folder/name.mp4)
                    <span class="field"><input type="text" id="jf-fOverlay" placeholder="Library/particle_simulation/clip_overlay.mp4"><button type="button" data-pick="fOverlay">Browse&hellip;</button></span>
                </label>
                <label>Color opacity <input type="number" id="jf-fAlpha" value="0.5" min="0" max="1" step="0.05"></label>
                <label>Full-brightness flow (px) <input type="number" id="jf-fMaxFlow" min="0.01" step="any" placeholder="2% of width"></label>
                <label>Arrow spacing (px, 0 = none) <input type="number" id="jf-fArrowEvery" value="48" min="0" max="512"></label>
                <label>Arrow length multiplier <input type="number" id="jf-fArrowScale" value="3" min="0.1" max="50" step="any"></label>
                <div class="checks wide">
                    <label class="check"><input type="checkbox" id="jf-fSideBySide"> Original side by side</label>
                    <label class="check"><input type="checkbox" id="jf-fOverlayOverwrite"> Overwrite existing overlay video</label>
                </div>
            </div>
        </fieldset>
        <fieldset>
            <legend><label class="check"><input type="checkbox" id="jf-fParticlesEnabled" checked> Particle simulation video</label></legend>
            <div class="grid" id="jf-fParticlesFields">
                <label class="wide">Output file (library/folder/name.mp4)
                    <span class="field"><input type="text" id="jf-fParticles" placeholder="Library/particle_simulation/clip_particles.mp4"><button type="button" data-pick="fParticles">Browse&hellip;</button></span>
                </label>
                <label>Particles <input type="number" id="jf-fPCount" value="4000" min="1" max="100000"></label>
                <label>Lifetime (frames) <input type="number" id="jf-fPLifetime" value="90" min="1" max="10000"></label>
                <label>Trail fade (0&ndash;0.99) <input type="number" id="jf-fPFade" value="0.85" min="0" max="0.99" step="0.01"></label>
                <label>Substeps per frame <input type="number" id="jf-fPSubsteps" value="4" min="1" max="32"></label>
                <label>Flow motion
                    <select id="jf-fPMotion">
                        <option value="velocity">Direct velocity (current)</option>
                        <option value="acceleration">Acceleration with momentum</option>
                    </select>
                </label>
                <label>Output height (0 = source) <input type="number" id="jf-fPHeight" value="720" min="0" max="4320"></label>
                <label>Random seed <input type="number" id="jf-fPSeed" value="0"></label>
                <div class="checks wide">
                    <label class="check"><input type="checkbox" id="jf-fPWhite"> White particles (no direction color)</label>
                    <label class="check"><input type="checkbox" id="jf-fPOverlay"> Overlay particles on the source video</label>
                    <label class="check"><input type="checkbox" id="jf-fPKeepAudio" checked> Keep original audio</label>
                    <label class="check"><input type="checkbox" id="jf-fParticlesOverwrite"> Overwrite existing particle video</label>
                </div>
            </div>
        </fieldset>
    </div>
    <div class="montage" data-for="transcribe">
        <fieldset>
            <legend>Source</legend>
            <div class="grid">
                <label>Transcribe
                    <select id="jf-tMode">
                        <option value="video">One video</option>
                        <option value="directory">All videos in a directory</option>
                    </select>
                </label>
                <label class="wide" data-transcribe-mode="video">Video (absolute path)
                    <input type="text" id="jf-tVideo" placeholder="/path/to/library/clip.mp4">
                    <span class="field">
                        <button type="button" class="small" data-pick="tVideo">Choose from gallery&hellip;</button>
                    </span>
                </label>
                <label class="wide" data-transcribe-mode="directory">Directory (absolute path)
                    <input type="text" id="jf-tDirectory" placeholder="/path/to/library">
                    <span class="field">
                        <button type="button" class="small" data-pick="tDirectory">Choose from gallery&hellip;</button>
                    </span>
                </label>
                <div class="checks wide" data-transcribe-mode="directory">
                    <label class="check"><input type="checkbox" id="jf-tRecursive" checked> Include subdirectories</label>
                </div>
            </div>
        </fieldset>
        <fieldset>
            <legend>Whisper transcription</legend>
            <div class="grid">
                <label>Model
                    <select id="jf-tModel">
                        <option value="tiny">tiny (fastest)</option>
                        <option value="base">base</option>
                        <option value="small">small</option>
                        <option value="medium">medium</option>
                        <option value="large">large (slowest)</option>
                        <option value="turbo" selected>turbo (recommended)</option>
                    </select>
                </label>
                <label>Language
                    <input type="text" id="jf-tLanguage" placeholder="auto-detect">
                </label>
                <p class="muted wide" style="margin: 0; font-size: 13px">Transcripts are stored in the database and shown in the gallery player. Videos that already have embedded subtitles or a stored transcript are skipped.</p>
                <div class="checks wide">
                    <label class="check"><input type="checkbox" id="jf-tOverwrite"> Run Whisper even if there already is a transcript</label>
                    <label class="check"><input type="checkbox" id="jf-tEmbed"> Also embed the transcript in the video files</label>
                </div>
                <p class="muted wide jf-hidden" id="jf-tEmbedNote" style="margin: 0; font-size: 13px"><strong>This modifies the original files</strong> (MP4, MOV and MKV only). Audio and video are not re-encoded and other subtitles are kept; an earlier MediaTools Whisper track is replaced. A stored transcript made with the same model is reused.</p>
            </div>
        </fieldset>
    </div>
    <div class="montage" data-for="studio">
        <fieldset>
            <legend>Graph</legend>
            <div class="grid">
                <label class="wide">Saved graph or example
                    <select id="jf-sGraph"><option value="">Choose a graph&hellip;</option></select>
                </label>
                <p id="jf-sInfo" class="muted wide" style="margin: 0; font-size: 13px">Graphs are built and saved in <a target="_blank" rel="noopener" href="/studio">ffstudio</a>.</p>
            </div>
        </fieldset>
        <fieldset id="jf-sInputsBox" class="jf-hidden">
            <legend>Inputs</legend>
            <p class="muted" style="margin: 0 0 var(--s-3); font-size: 13px">One file per line, starting with the library name, or absolute inside a source folder. Give <b>several files for one input</b> to run the graph once per file.</p>
            <div class="grid" id="jf-sInputs"></div>
        </fieldset>
        <fieldset id="jf-sOutputsBox" class="jf-hidden">
            <legend>Outputs (paths start with the library name)</legend>
            <p class="muted" style="margin: 0 0 var(--s-3); font-size: 13px">File names may use <code>{stem}</code> <code>{name}</code> <code>{ext}</code> <code>{graph}</code> <code>{n}</code> <code>{date}</code> <code>{output}</code>.</p>
            <div class="grid" id="jf-sOutputs"></div>
        </fieldset>
        <fieldset id="jf-sParamsBox" class="jf-hidden">
            <legend>Parameters</legend>
            <div class="grid" id="jf-sParams"></div>
        </fieldset>
        <div id="jf-sRunBox" class="jf-hidden">
            <div class="checks"><label class="check"><input type="checkbox" id="jf-sOverwrite"> Overwrite existing outputs</label></div>
            <div class="muted" id="jf-sSummary" style="margin-top: var(--s-3); font-size: 13px"></div>
            <ol class="preview" id="jf-sPreview"></ol>
        </div>
    </div>
    <p id="jf-moveDisabled" class="danger jf-hidden" data-for="move">Move jobs are disabled until you add the folders to move from in <a target="_blank" rel="noopener" href="/admin#worker">Worker settings</a>.</p>
    <p id="jf-workerOff" class="muted jf-hidden">This server isn't running a job worker; jobs will wait for a separate worker process.</p>
    <div class="jf-foot">
        <button type="submit" class="primary" id="jf-submitBtn">Queue job</button>
        <button type="button" id="jf-cancelBtn">Cancel</button>
        <div id="jf-formMsg" class="msg" style="margin: 0"></div>
    </div>
</form>
`;
const ENDPOINT = {
    reindex: 'reindex', thumbnails: 'thumbnails', cleanup: 'cleanup', convert_mp4: 'convert-mp4',
    move: 'move', move_item: 'move-item', delete_item: 'delete-item',
    montage: 'montage', compilation: 'compilation', optical_flow: 'optical-flow', transcribe: 'transcribe',
};
const $ = (id) => document.getElementById(`jf-${id}`);
let overlay = null;    // the dialog, built the first time it is opened
let clipForm = null;
let options = {};      // of the current open()
let opener = null;     // element to return focus to
let session = 0;       // increases on every open and close, so slow loads can tell they are outdated

function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (k === 'class') node.className = v;
        else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v);
    }
    for (const c of children) if (c != null) node.append(c instanceof Node ? c : String(c));
    return node;
}

function errorText(body, fallback) {
    if (!body || body.detail == null) return fallback;
    if (typeof body.detail === 'string') return body.detail;
    return body.detail.map(d => `${(d.loc || []).slice(1).join('.') || 'request'}: ${d.msg}`).join('; ');
}

let copyRoots = [];
let pickerRoots = [];  // libraries and source roots, from /api/fs/roots
// A folder for outputs that have no input video in a library to go next to.
const fallbackDir = (name) => [pickerRoots.find(r => r.scope === 'gallery')?.name, name].filter(Boolean).join('/');
const baseName = (p) => p.replace(/\/+$/, '').split('/').pop();

function destFor(rel) {
    const name = baseName($('source').value.trim());
    return [rel && rel !== '.' ? rel : '', name].filter(Boolean).join('/');
}

// Suggested outputs for a chosen video: next to it when it is in the gallery, else under particle_simulation/.
function suggestFlowOutputs(videoPath, rel) {
    const name = baseName(videoPath);
    const stem = name.includes('.') ? name.slice(0, name.lastIndexOf('.')) : name;
    const dir = options.outputDir && options.outputDir !== '.' ? options.outputDir : rel != null ? rel.split('/').slice(0, -1).join('/') : fallbackDir('particle_simulation');
    const out = (suffix) => [dir, `${stem}_${suffix}.mp4`].filter(Boolean).join('/');
    $('fOverlay').value = out('overlay');
    $('fParticles').value = out('particles');
}

function setFlowVideo(path, rel) {
    const changed = $('fVideo').value.trim() !== path;
    $('fVideo').value = path;
    if (changed || (!$('fOverlay').value.trim() && !$('fParticles').value.trim())) suggestFlowOutputs(path, rel);
}

function openPicker(field) {
    if (field === 'tDirectory') {
        const current = $('tDirectory').value.trim();
        FolderPicker.open({
            scope: 'gallery', title: 'Choose a directory to transcribe',
            start: current || null,
            onChoose: (L) => { $('tDirectory').value = L.path; },
        });
        return;
    }
    if (field === 'tVideo') {
        const current = $('tVideo').value.trim();
        FolderPicker.open({
            scope: 'gallery', pickVideo: true, title: 'Choose a video to transcribe',
            start: current ? current.split('/').slice(0, -1).join('/') : null,
            onChoose: (L, video) => { $('tVideo').value = video.path; },
        });
        return;
    }
    if (field === 'fVideoGallery' || field === 'fVideoSource') {
        const current = $('fVideo').value.trim();
        FolderPicker.open({
            scope: field === 'fVideoGallery' ? 'gallery' : 'source', pickVideo: true, title: 'Choose a video',
            start: current ? current.split('/').slice(0, -1).join('/') : null,
            onChoose: (L, video) => setFlowVideo(video.path, video.rel),
        });
        return;
    }
    if (field === 'fCacheGallery' || field === 'fCacheSource') {
        const current = $('fCacheDir').value.trim();
        FolderPicker.open({
            scope: field === 'fCacheGallery' ? 'gallery' : 'source', title: 'Choose the flow cache folder',
            start: current || null, allowNewFolder: field === 'fCacheGallery',
            onChoose: (L) => { $('fCacheDir').value = L.path; },
        });
        return;
    }
    if (field === 'fOverlay' || field === 'fParticles') {
        const parts = $(field).value.trim().split('/');
        const file = /\.mp4$/i.test(parts[parts.length - 1]) ? parts.pop() : (field === 'fOverlay' ? 'flow.mp4' : 'particles.mp4');
        FolderPicker.open({
            scope: 'gallery', title: 'Choose where to save the video', startRel: parts.join('/'), allowNewFolder: true,
            note: (L) => `will save as ${[L.rel && L.rel !== '.' ? L.rel : '', file].filter(Boolean).join('/')}`,
            onChoose: (L) => { $(field).value = [L.rel && L.rel !== '.' ? L.rel : '', file].filter(Boolean).join('/'); },
        });
        return;
    }
    if (field === 'mSourceExt' || field === 'mSourceGallery') {
        const scope = field === 'mSourceExt' ? 'source' : 'gallery';
        FolderPicker.open({
            scope, title: 'Choose a folder to search for videos',
            onChoose: (L) => {
                const lines = $('mSources').value.split('\n').map(s => s.trim()).filter(Boolean);
                if (!lines.includes(L.path)) lines.push(L.path);
                $('mSources').value = lines.join('\n');
            },
        });
        return;
    }
    if (field === 'mOutput') {
        const parts = $('mOutput').value.trim().split('/');
        const file = /\.mp4$/i.test(parts[parts.length - 1]) ? parts.pop() : 'montage.mp4';
        FolderPicker.open({
            scope: 'gallery', title: 'Choose where to save the montage', startRel: parts.join('/'),
            note: (L) => `will save as ${[L.rel && L.rel !== '.' ? L.rel : '', file].filter(Boolean).join('/')}`,
            onChoose: (L) => { $('mOutput').value = [L.rel && L.rel !== '.' ? L.rel : '', file].filter(Boolean).join('/'); },
        });
        return;
    }
    const current = $(field).value.trim();
    const hasSource = () => $('source').value.trim() !== '';
    if (field === 'source') {
        FolderPicker.open({
            scope: 'source', title: 'Choose the folder to move', start: current || null,
            onChoose: (L) => { $('source').value = L.path; },
        });
    } else if (field === 'itemPath') {
        FolderPicker.open({
            scope: 'gallery', title: 'Choose an item to move or delete',
            note: (L) => `Choose folder ${L.rel || '.'}`,
            startRel: current.split('/').slice(0, -1).join('/'),
            onChoose: (L) => { $('itemPath').value = L.rel || '.'; },
        });
    } else if (field === 'itemDest') {
        FolderPicker.open({
            scope: 'gallery', title: 'Choose the destination folder', startRel: current,
            onChoose: (L) => { $('itemDest').value = L.rel || '.'; },
        });
    } else if (field === 'dest') {
        FolderPicker.open({
            scope: 'gallery', title: 'Choose where to move it', startRel: current.split('/').slice(0, -1).join('/'),
            note: (L) => (hasSource() ? `will move into ${destFor(L.rel)}` : ''),
            onChoose: (L) => { $('dest').value = hasSource() ? destFor(L.rel) : (L.rel || '.'); },
        });
    } else {
        FolderPicker.open({
            scope: 'gallery', title: 'Choose a folder', startRel: current,
            onChoose: (L) => { $('path').value = L.rel || '.'; },
        });
    }
}

function updateForm() {
    const kind = $('kind').value;
    overlay.querySelectorAll('[data-for]').forEach(n => n.classList.toggle('jf-hidden', !n.dataset.for.split(' ').includes(kind)));
    $('dryRunWarning').classList.toggle('jf-hidden', $('dryRun').checked);
    if (kind === 'move') $('moveDisabled').classList.toggle('jf-hidden', copyRoots.length > 0);
    const algo = $('fAlgorithm').value;
    overlay.querySelectorAll('[data-algo]').forEach(n => n.classList.toggle('jf-hidden', n.dataset.algo !== algo));
    $('fVideoSourceBtn').classList.toggle('jf-hidden', copyRoots.length === 0);
    $('fCacheSourceBtn').classList.toggle('jf-hidden', copyRoots.length === 0);
    const keepCache = $('fCacheEnabled').checked;
    $('fCacheDirField').classList.toggle('jf-hidden', !keepCache);
    $('fRecomputeField').classList.toggle('jf-hidden', !keepCache);
    overlay.querySelectorAll('[data-transcribe-mode]').forEach(n =>
        n.classList.toggle('jf-hidden', n.dataset.transcribeMode !== $('tMode').value)
    );
    const byRatio = $('mMode').value === 'ratio';
    $('mTargetLabel').classList.toggle('jf-hidden', byRatio);
    $('mRatioLabel').classList.toggle('jf-hidden', !byRatio);
    $('tEmbedNote').classList.toggle('jf-hidden', !$('tEmbed').checked);
    for (const [enabled, fields] of [['fOverlayEnabled', 'fOverlayFields'], ['fParticlesEnabled', 'fParticlesFields']]) {
        $(fields).querySelectorAll('input, select, button, textarea').forEach(control => {
            control.disabled = !$(enabled).checked;
        });
    }
    overlay.querySelectorAll('.thumb-opt').forEach(n => n.classList.toggle('jf-hidden', !$('thumbs').checked));
    if (kind === 'studio') loadGraphList().catch(() => {});
}

// The folder of a repeated job can be a gallery folder. One that is typed or chosen here is a folder on disk.
let galleryFolder = null;
const inGallery = (path) => galleryFolder !== null && path === galleryFolder;

function buildRequest(kind) {
    const workers = Number($('workers').value);
    switch (kind) {
        case 'reindex': return {
            path: $('path').value || '.',
            in_gallery: inGallery($('path').value),
            overwrite_subtitles: $('overwriteSubtitles').checked,
            subtitle_workers: Number($('subtitleWorkers').value),
        };
        case 'thumbnails': return {
            path: $('path').value || '.',
            in_gallery: inGallery($('path').value),
            overwrite: $('kind').querySelector(':checked')?.dataset.rerunOnly != null ? $('thumbOnlyOverwrite').checked : $('overwrite').checked,
            workers: $('kind').querySelector(':checked')?.dataset.rerunOnly != null ? Number($('thumbOnlyWorkers').value) || null : Number($('thumbWorkers').value) || null,
        };
        case 'convert_mp4': return { path: $('path').value || '.' };
        case 'cleanup': return {
            path: $('path').value || '.', delete_empty: $('deleteEmpty').checked,
            delete_unprobable: $('deleteUnprobable').checked, delete_duplicates: $('deleteDuplicates').checked,
            dry_run: $('dryRun').checked,
        };
        case 'move': return { source: $('source').value, dest: $('dest').value, workers };
        case 'move_item': return {
            path: $('itemPath').value, dest: $('itemDest').value || '.', name: $('itemName').value.trim() || null,
            merge_into_dest: $('itemMerge').checked, workers: Number($('itemWorkers').value),
        };
        case 'delete_item': return { path: $('itemPath').value };
        case 'montage': {
            const optInt = (id) => ($(id).value === '' ? null : Number($(id).value));
            const byRatio = $('mMode').value === 'ratio';
            return {
                sources: $('mSources').value.split('\n').map(s => s.trim()).filter(Boolean),
                output: $('mOutput').value.trim(),
                start: $('mStart').value || null, end: $('mEnd').value || null,
                name_contains: $('mName').value.trim() || null,
                width: Number($('mWidth').value), height: Number($('mHeight').value), fps: Number($('mFps').value),
                clip_ratio: byRatio ? Number($('mRatio').value) : null,
                target_duration: byRatio ? null : Number($('mTarget').value) * 60,
                clip_duration: Number($('mDuration').value),
                random_seed: Number($('mSeed').value), workers: Number($('mWorkers').value),
                max_clips_per_video: optInt('mMaxPer'), max_total_clips: optInt('mMaxTotal'),
                shuffle_clips: $('mShuffle').checked, use_cuda: $('mCuda').checked, overwrite: $('mOverwrite').checked,
            };
        }
        case 'compilation': {
            const problem = clipForm.problem();
            if (problem) throw new Error(problem);
            return clipForm.request();
        }
        case 'optical_flow': {
            const opt = (id) => ($(id).value.trim() === '' ? null : Number($(id).value));
            const text = (id) => $(id).value.trim() || null;
            return {
                video: $('fVideo').value.trim(), max_frames: opt('fMaxFrames'), step: Number($('fStep').value),
                algorithm: $('fAlgorithm').value, cache_height: Number($('fCacheHeight').value),
                dis_preset: $('fDisPreset').value, raft_variant: $('fRaftVariant').value,
                raft_max_height: Number($('fRaftHeight').value), raft_flow_updates: opt('fRaftUpdates'),
                cache_flow: $('fCacheEnabled').checked,
                recompute: $('fCacheEnabled').checked && $('fRecompute').checked,
                cache_dir: $('fCacheEnabled').checked ? text('fCacheDir') : null,
                overlay_output: $('fOverlayEnabled').checked ? text('fOverlay') : null,
                overlay_overwrite: $('fOverlayOverwrite').checked,
                side_by_side: $('fSideBySide').checked,
                alpha: Number($('fAlpha').value), max_flow: opt('fMaxFlow'),
                arrow_every: Number($('fArrowEvery').value), arrow_scale: Number($('fArrowScale').value),
                particles_output: $('fParticlesEnabled').checked ? text('fParticles') : null,
                particles_overwrite: $('fParticlesOverwrite').checked,
                particle_count: Number($('fPCount').value),
                particle_lifetime: Number($('fPLifetime').value), particle_fade: Number($('fPFade').value),
                particle_substeps: Number($('fPSubsteps').value), particle_height: Number($('fPHeight').value),
                particle_motion: $('fPMotion').value,
                particle_seed: Number($('fPSeed').value), particle_white: $('fPWhite').checked,
                particle_keep_audio: $('fPKeepAudio').checked, particle_overlay: $('fPOverlay').checked,
            };
        }
        case 'transcribe':
            return {
                video: $('tMode').value === 'video' ? $('tVideo').value.trim() : null,
                directory: $('tMode').value === 'directory' ? $('tDirectory').value.trim() : null,
                in_gallery: $('tMode').value === 'directory' && inGallery($('tDirectory').value.trim()),
                recursive: $('tRecursive').checked,
                model: $('tModel').value,
                language: $('tLanguage').value.trim() || null,
                overwrite: $('tOverwrite').checked,
                embed: $('tEmbed').checked,
            };
    }
}

async function post(url, body) {
    const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => null);
    if (!res.ok) throw new Error(errorText(data, `HTTP ${res.status}`));
    return data;
}

// Returns the ids of the queued jobs.
async function queue(kind) {
    if (kind === 'studio') {
        const { items, error } = studioItems();
        if (error) throw new Error(error);
        const data = await post('/api/studio/run', {
            graph: ST.doc, graph_id: ST.graphId, graph_name: ST.name, items, params: ST.params, overwrite: $('sOverwrite').checked,
        });
        return data.jobs.map(j => j.job_id);
    }
    const body = buildRequest(kind);
    if (kind === 'cleanup' && !body.dry_run && !confirm(`Permanently delete matching files ${body.path === '.' ? 'in every library' : `under "${body.path}"`}?`)) return null;
    if (kind === 'move' && !confirm(`Move everything from\n${body.source}\ninto\n${body.dest}?\nThe source folder is removed afterwards. Files whose names clash with different files already there are kept under a numbered name.`)) return null;
    if (kind === 'move_item' && !confirm(`Move "${body.path}" into "${body.dest}" with the same settings?`)) return null;
    if (kind === 'delete_item' && !confirm(`Permanently delete "${body.path}"? This can't be undone.`)) return null;
    const ids = [(await post(`/api/jobs/${ENDPOINT[kind]}`, body)).job_id];
    if (kind === 'reindex' && $('thumbs').checked) {
        try {
            ids.push((await post(`/api/jobs/${ENDPOINT.thumbnails}`, buildRequest('thumbnails'))).job_id);
        } catch (e) {
            throw Object.assign(new Error(`The rescan is queued, but thumbnails failed: ${e.message}`), { queued: ids });
        }
    }
    return ids;
}

async function submitJob(event) {
    event.preventDefault();
    const { onQueued } = options;
    const current = session;
    setMessage('Submitting...');
    $('submitBtn').disabled = true;
    try {
        const ids = await queue($('kind').value);
        if (current === session) setMessage('');
        if (ids === null) return;
        if (current === session) close();
        onQueued?.(ids);
    } catch (e) {
        if (current === session) setMessage(e.message, true);
        if (e.queued) onQueued?.(e.queued);
    } finally {
        $('submitBtn').disabled = false;
    }
}

// ---------------------------------------------------------------- ffstudio graphs
const ST = {
    listed: false, loadPromise: null, examples: [], doc: null, graphId: null, name: '',
    compiled: null, inputs: {}, outputs: {}, params: {}, seq: 0,
};
const dirOf = (p) => (p.includes('/') ? p.split('/').slice(0, -1).join('/') : '.');

async function getJson(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => null);
    if (!res.ok) throw new Error(errorText(data, `HTTP ${res.status}`));
    return data;
}

async function loadGraphList() {
    if (ST.listed) return;
    if (ST.loadPromise) return ST.loadPromise;
    ST.loadPromise = (async () => {
        try {
            const [graphs, examples] = await Promise.all([getJson('/api/studio/graphs'), getJson('/api/studio/examples')]);
            ST.examples = examples.items;
            const select = $('sGraph');
            select.querySelectorAll('optgroup').forEach(group => group.remove());
            if (graphs.items.length) {
                select.append(el('optgroup', { label: 'Saved graphs' }, ...graphs.items.map(g => el('option', { value: `saved:${g.id}` }, g.name))));
            }
            select.append(el('optgroup', { label: 'Examples' }, ...examples.items.map(x => el('option', { value: `example:${x.id}` }, `${x.category}: ${x.title}`))));
            ST.listed = true;
        } catch (e) {
            $('sInfo').textContent = `Could not load graphs: ${e.message}`;
            throw e;
        } finally {
            ST.loadPromise = null;
        }
    })();
    return ST.loadPromise;
}

function studioReset() {
    for (const id of ['sInputsBox', 'sOutputsBox', 'sParamsBox', 'sRunBox']) $(id).classList.add('jf-hidden');
    ST.doc = null; ST.compiled = null;
}

async function chooseGraph() {
    const value = $('sGraph').value;
    const seq = ++ST.seq;
    studioReset();
    const info = $('sInfo');
    if (!value) { info.replaceChildren('Graphs are built and saved in ', el('a', { target: '_blank', rel: 'noopener', href: '/studio' }, 'ffstudio'), '.'); return; }
    info.textContent = 'Loading...';
    try {
        const [type, id] = [value.slice(0, value.indexOf(':')), value.slice(value.indexOf(':') + 1)];
        let doc, name, description, link;
        if (type === 'saved') {
            const g = await getJson(`/api/studio/graphs/${encodeURIComponent(id)}`);
            ({ graph: doc, name, description } = g);
            link = `/studio?graph=${encodeURIComponent(id)}`;
        } else {
            const x = ST.examples.find(e => e.id === id);
            doc = x.graph; name = x.title; description = x.summary; link = '/studio';
        }

        const compiled = await getJson('/api/studio/compile', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ graph: doc, params: {} }),
        });
        if (seq !== ST.seq) return;
        const open = el('a', { target: '_blank', rel: 'noopener', href: link }, 'Open in ffstudio');
        if (!compiled.ok) {
            const problems = compiled.issues.filter(i => i.severity !== 'warning').map(i => i.message);
            info.replaceChildren(el('span', { class: 'danger' }, `This graph has problems: ${problems.join('; ') || 'see ffstudio'}. `), open);
            return;
        }
        if (!compiled.outputs.length) { info.replaceChildren(el('span', { class: 'danger' }, 'This graph has no output node. '), open); return; }
        Object.assign(ST, { doc, name, graphId: type === 'saved' ? id : null, compiled, inputs: {}, outputs: {}, params: {} });
        for (const i of compiled.inputs) ST.inputs[i.node] = i.sample_path ? [i.sample_path] : [];
        for (const o of compiled.outputs) ST.outputs[o.node] = { dir: fallbackDir('studio'), name: o.filename, dirTouched: false };
        info.replaceChildren(description ? `${description} ` : '', open);
        renderStudio();
    } catch (e) {
        if (seq === ST.seq) info.replaceChildren(el('span', { class: 'danger' }, e.message));
    }
}

async function selectStudioGraph(graphId, videoRel) {
    await loadGraphList();
    const option = Array.from($('sGraph').options).find(
        item => item.value === `saved:${graphId}`,
    );
    if (!option) throw new Error('The saved ffstudio graph is no longer available.');
    $('sGraph').value = option.value;
    await chooseGraph();
    if (!ST.compiled) throw new Error('The saved ffstudio graph could not be prepared for running.');
    if (videoRel && ST.compiled.inputs.length) {
        const first = ST.compiled.inputs[0];
        ST.inputs[first.node] = [videoRel];
        renderStudio();
    }
}

function addInputFile(node, path) {
    const files = ST.inputs[node];
    if (!files.includes(path)) files.push(path);
    $(`sIn-${node}`).value = files.join('\n');
    updateStudio();
}

function renderStudio() {
    const c = ST.compiled;
    $('sInputs').replaceChildren(...c.inputs.map(i => {
        const area = el('textarea', { id: `jf-sIn-${i.node}`, rows: '2', spellcheck: 'false', placeholder: 'Library/trips/clip.mp4' });
        area.value = ST.inputs[i.node].join('\n');
        area.addEventListener('input', () => { ST.inputs[i.node] = area.value.split('\n').map(x => x.trim()).filter(Boolean); updateStudio(); });
        const pick = (scope) => FolderPicker.open({
            scope, pickVideo: true, title: `Add a video to input "${i.name}"`,
            onChoose: (L, video) => addInputFile(i.node, scope === 'gallery' ? video.rel : video.path),
        });
        return el('label', { class: 'wide' }, i.name, area, el('span', { class: 'field' },
            el('button', { type: 'button', class: 'small', onclick: () => pick('gallery') }, 'Add from gallery\u2026'),
            copyRoots.length ? el('button', { type: 'button', class: 'small', onclick: () => pick('source') }, 'Add from source folders\u2026') : null));
    }));
    $('sOutputs').replaceChildren(...c.outputs.flatMap(o => {
        const r = ST.outputs[o.node];
        const dir = el('input', { type: 'text', id: `jf-sDir-${o.node}`, spellcheck: 'false' });
        dir.value = r.dir;
        dir.addEventListener('input', () => { r.dir = dir.value.trim() || '.'; r.dirTouched = true; updateStudio(); });
        const name = el('input', { type: 'text', spellcheck: 'false' });
        name.value = r.name;
        name.addEventListener('input', () => { r.name = name.value.trim(); updateStudio(); });
        const browse = el('button', { type: 'button', onclick: () => FolderPicker.open({
            scope: 'gallery', title: `Folder for output "${o.name}"`, startRel: r.dir === '.' ? '' : r.dir, allowNewFolder: true,
            onChoose: (L) => { r.dir = L.rel || '.'; r.dirTouched = true; dir.value = r.dir; updateStudio(); },
        }) }, 'Browse\u2026');
        return [
            el('label', {}, `${o.name}: folder`, el('span', { class: 'field' }, dir, browse)),
            el('label', {}, `${o.name}: file name`, name),
        ];
    }));
    const params = ST.doc.params || [];
    $('sParams').replaceChildren(...params.map(p => {
        const input = el('input', { type: 'text', spellcheck: 'false', placeholder: 'empty: leave the options unset', title: p.description || p.name });
        input.value = p.name in ST.params ? ST.params[p.name] : p.default;
        input.addEventListener('input', () => { if (input.value === p.default) delete ST.params[p.name]; else ST.params[p.name] = input.value; });
        return el('label', {}, p.name, input, p.description ? el('span', { class: 'muted', style: 'font-size: 12px' }, p.description) : null);
    }));
    $('sInputsBox').classList.toggle('jf-hidden', !c.inputs.length);
    $('sOutputsBox').classList.remove('jf-hidden');
    $('sParamsBox').classList.toggle('jf-hidden', !params.length);
    $('sRunBox').classList.remove('jf-hidden');
    updateStudio();
}

function studioItems() {
    if (!ST.compiled) return { error: 'Choose a graph.' };
    return StudioRun.buildItems(ST.compiled, ST.inputs, ST.outputs, ST.name);
}

function updateStudio() {
    const c = ST.compiled;
    // Until a folder is chosen, outputs go next to the (first) input file, as in ffstudio.
    const primary = c.inputs.find(i => ST.inputs[i.node].length > 1) || c.inputs[0];
    const first = primary ? ST.inputs[primary.node][0] : null;
    for (const o of c.outputs) {
        const r = ST.outputs[o.node];
        if (!r.dirTouched) { r.dir = options.outputDir && options.outputDir !== '.' ? options.outputDir
            : first && !first.startsWith('/') ? dirOf(first) : fallbackDir('studio'); $(`sDir-${o.node}`).value = r.dir; }
    }
    const { items, error } = studioItems();
    $('sSummary').className = error ? 'danger' : 'muted';
    $('sSummary').textContent = error || `${items.length} job(s):`;
    $('sPreview').replaceChildren(...(error ? [] : items.slice(0, 5).map(it =>
        el('li', {}, `${Object.values(it.inputs).join(' + ') || '(no inputs)'} \u2192 ${Object.values(it.outputs).join(', ')}`))),
        ...(!error && items.length > 5 ? [el('li', { style: 'list-style: none' }, `\u2026 and ${items.length - 5} more`)] : []));
}

function setField(id, value) {
    const field = $(id);
    if (field.type === 'checkbox') field.checked = Boolean(value);
    else field.value = value == null ? '' : String(value);
}

function datetimeField(value) {
    if (!value) return '';
    return String(value).slice(0, 19);
}

function prefillMediaJob(item) {
    const p = item.params;
    galleryFolder = p.in_gallery ? p.path ?? p.directory : null;
    switch (item.kind) {
        case 'reindex':
            setField('path', p.path);
            setField('overwriteSubtitles', p.overwrite_subtitles);
            setField('subtitleWorkers', p.subtitle_workers ?? 2);
            break;
        case 'thumbnails':
            setField('path', p.path);
            setField('thumbOnlyWorkers', p.workers);
            setField('thumbOnlyOverwrite', p.overwrite);
            break;
        case 'convert_mp4':
            setField('path', p.path);
            break;
        case 'cleanup':
            for (const [id, key] of Object.entries({
                path: 'path', deleteEmpty: 'delete_empty', deleteUnprobable: 'delete_unprobable',
                deleteDuplicates: 'delete_duplicates', dryRun: 'dry_run',
            })) setField(id, p[key]);
            break;
        case 'move':
            setField('source', p.source);
            setField('dest', p.dest);
            setField('workers', p.workers);
            break;
        case 'move_item':
            setField('itemPath', p.path);
            setField('itemDest', p.dest);
            setField('itemName', p.name);
            setField('itemMerge', p.merge_into_dest);
            setField('itemWorkers', p.workers);
            break;
        case 'delete_item':
            setField('itemPath', p.path);
            break;
        case 'montage':
            setField('mSources', (p.sources || []).join('\n'));
            setField('mStart', datetimeField(p.start));
            setField('mEnd', datetimeField(p.end));
            setField('mName', p.name_contains);
            setField('mOutput', p.output);
            setField('mMode', p.clip_ratio == null ? 'target' : 'ratio');
            setField('mTarget', p.target_duration == null ? '' : Number(p.target_duration) / 60);
            setField('mRatio', p.clip_ratio);
            for (const [id, key] of Object.entries({
                mDuration: 'clip_duration', mWidth: 'width', mHeight: 'height', mFps: 'fps',
                mWorkers: 'workers', mSeed: 'random_seed', mMaxPer: 'max_clips_per_video',
                mMaxTotal: 'max_total_clips', mShuffle: 'shuffle_clips', mCuda: 'use_cuda',
                mOverwrite: 'overwrite',
            })) setField(id, p[key]);
            break;
        case 'compilation':
            clipForm.setRequest(p);
            break;
        case 'optical_flow':
            for (const [id, key] of Object.entries({
                fVideo: 'video', fMaxFrames: 'max_frames', fStep: 'step', fAlgorithm: 'algorithm',
                fCacheHeight: 'cache_height', fCacheDir: 'cache_dir', fDisPreset: 'dis_preset',
                fRaftVariant: 'raft_variant', fRaftHeight: 'raft_max_height',
                fRaftUpdates: 'raft_flow_updates', fRecompute: 'recompute',
                fOverlay: 'overlay_output', fSideBySide: 'side_by_side', fAlpha: 'alpha',
                fMaxFlow: 'max_flow', fArrowEvery: 'arrow_every', fArrowScale: 'arrow_scale',
                fParticles: 'particles_output', fPCount: 'particle_count',
                fPLifetime: 'particle_lifetime', fPFade: 'particle_fade',
                fPSubsteps: 'particle_substeps', fPHeight: 'particle_height',
                fPSeed: 'particle_seed', fPWhite: 'particle_white',
            })) setField(id, p[key]);
            setField('fPMotion', p.particle_motion ?? 'velocity');
            setField('fCacheEnabled', p.cache_flow ?? true); // Older saved jobs always used the persistent cache.
            setField('fOverlayEnabled', Boolean(p.overlay_output));
            setField('fParticlesEnabled', Boolean(p.particles_output));
            setField('fOverlayOverwrite', Boolean(p.overlay_overwrite || p.overwrite));
            setField('fParticlesOverwrite', Boolean(p.particles_overwrite || p.overwrite));
            setField('fPKeepAudio', p.particle_keep_audio ?? true);
            setField('fPOverlay', p.particle_overlay ?? false);
            break;
        case 'transcribe':
            setField('tMode', p.directory ? 'directory' : 'video');
            setField('tVideo', p.video);
            setField('tDirectory', p.directory);
            setField('tRecursive', p.recursive ?? true);
            setField('tModel', p.model ?? 'turbo');
            setField('tLanguage', p.language);
            setField('tOverwrite', p.overwrite ?? false);
            // Jobs from before this option always embedded.
            setField('tEmbed', p.embed ?? true);
            break;
        default:
            throw new Error(`Cannot prefill job kind: ${item.kind}`);
    }
}

async function prefillStudioJob(item) {
    const p = item.params;
    $('sInfo').textContent = 'Loading previous run...';
    const compiled = await post('/api/studio/compile', { graph: p.graph, params: p.param_values || {} });
    if (!compiled.ok) {
        const problems = compiled.issues.filter(i => i.severity !== 'warning').map(i => i.message);
        throw new Error(`The saved graph can't be run as-is: ${problems.join('; ') || 'open it in ffstudio first'}`);
    }
    const inputs = {};
    for (const input of compiled.inputs) inputs[input.node] = p.inputs?.[input.node] ? [p.inputs[input.node]] : [];
    const outputs = {};
    for (const output of compiled.outputs) {
        const path = p.outputs?.[output.node] || '';
        outputs[output.node] = { dir: dirOf(path), name: path.split('/').pop(), dirTouched: true };
    }
    Object.assign(ST, {
        doc: p.graph, graphId: p.graph_id || null, name: p.graph_name || 'Untitled graph',
        compiled, inputs, outputs, params: { ...(p.param_values || {}) },
    });
    $('sGraph').querySelectorAll('[data-previous-run]').forEach(option => option.remove());
    const option = el('option', { value: `previous:${item.job.id}`, 'data-previous-run': '' }, `${ST.name} (previous run)`);
    $('sGraph').append(option);
    $('sGraph').value = option.value;
    $('sOverwrite').checked = Boolean(p.overwrite);
    $('sInfo').replaceChildren(`Previous ${ST.name} run. `, el('a', { target: '_blank', rel: 'noopener', href: '/studio' }, 'Open in ffstudio'));
    renderStudio();
}

// ---------------------------------------------------------------- dialog
function setMessage(text, isError = false) {
    $('formMsg').className = isError ? 'msg error' : 'msg';
    $('formMsg').textContent = text;
}

const isOpen = () => overlay != null && !overlay.classList.contains('jf-hidden');
const pickerOpen = () => document.querySelector('.fp-modal:not(.fp-hidden)') != null;

// Capture phase: Escape closes only this dialog, and no key reaches the shortcuts of the page behind it (a video
// player, for instance) even when nothing in the dialog has the focus. A folder picker on top handles its own keys.
function onKey(event) {
    if (!isOpen() || pickerOpen()) return;
    if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close();
    } else if (!overlay.contains(event.target)) {
        event.stopPropagation();
    }
}

function build() {
    if (overlay) return;
    document.head.append(el('style', {}, CSS));
    overlay = el('div', {
        class: 'ui jf-overlay jf-hidden', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'jf-title', tabindex: '-1',
        onkeydown: (event) => event.stopPropagation(),
        onmousedown: (event) => { if (event.target === overlay) close(); },
    }, el('div', { class: 'jf-box' },
        el('div', { class: 'jf-head' },
            el('div', {}, el('h2', { id: 'jf-title' }), el('p', { id: 'jf-subject', class: 'target muted' })),
            el('button', { type: 'button', class: 'btn-ghost btn-icon', 'aria-label': 'Close', onclick: () => close() },
                el('i', { class: 'fas fa-xmark', 'aria-hidden': 'true' })))));
    overlay.firstElementChild.insertAdjacentHTML('beforeend', FORM);
    document.body.append(overlay);
    clipForm = ClipForm.create();
    $('compilationHost').append(clipForm.node);
    overlay.querySelectorAll('[data-pick]').forEach(b => b.addEventListener('click', () => openPicker(b.dataset.pick)));
    for (const id of ['kind', 'thumbs', 'dryRun', 'tMode', 'tEmbed', 'fAlgorithm', 'fCacheEnabled', 'fOverlayEnabled', 'fParticlesEnabled', 'mMode']) {
        $(id).addEventListener('change', updateForm);
    }
    $('sGraph').addEventListener('change', chooseGraph);
    $('jobForm').addEventListener('submit', submitJob);
    $('cancelBtn').addEventListener('click', close);
    document.addEventListener('keydown', onKey, true);
}

function reset() {
    $('jobForm').reset();
    galleryFolder = null;
    clipForm.reset();
    overlay.querySelectorAll('[data-rerun-only]').forEach(option => { option.hidden = true; });
    ++ST.seq;
    ST.listed = false;  // graphs may have been saved since the last time
    studioReset();
    $('sGraph').querySelectorAll('[data-previous-run]').forEach(option => option.remove());
    $('sInfo').replaceChildren('Graphs are built and saved in ', el('a', { target: '_blank', rel: 'noopener', href: '/studio' }, 'ffstudio'), '.');
    if (options.path) {
        $('path').value = options.path;
        $('dest').value = options.path === '.' ? '' : options.path;
    }
}

// Read on every open, since libraries and settings can change in Admin meanwhile.
async function loadConfig() {
    try {
        const cfg = await getJson('/api/job-config');
        copyRoots = cfg.copy_source_roots;
        $('fCacheDir').placeholder = cfg.flow_cache_path || '';
        $('workerOff').classList.toggle('jf-hidden', cfg.worker_enabled);
        pickerRoots = await FolderPicker.loadRoots();
    } catch (e) { /* the form works without it, only with fewer suggestions */ }
}

// Shows an empty form for `kind`, then fills it in with `prefill` once the server configuration is known.
async function show(kind, opts, prefill) {
    build();
    if (!isOpen()) opener = document.activeElement;
    options = opts;
    const current = ++session;
    reset();
    const option = [...$('kind').options].find(o => o.value === kind);
    if (option) { option.hidden = false; option.selected = true; }
    overlay.querySelector('[data-task]').classList.toggle('jf-hidden', Boolean(opts.title));
    $('title').textContent = opts.title || 'New job';
    $('subject').textContent = opts.title ? (opts.subject || opts.videoRel || opts.video || '') : '';
    setMessage('');
    updateForm();
    overlay.classList.remove('jf-hidden');
    overlay.scrollTop = 0;
    overlay.focus();
    $('submitBtn').disabled = true;
    try {
        await loadConfig();
        if (current !== session) return;
        if (kind && !option) throw new Error(`This kind of job can't be started here: ${kind}`);
        await prefill();
    } catch (e) {
        if (current === session) setMessage(e.message, true);
    } finally {
        if (current === session) {
            updateForm();
            $('submitBtn').disabled = false;
        }
    }
}

function close() {
    if (!isOpen()) return;
    ++session;
    overlay.classList.add('jf-hidden');
    document.activeElement?.blur();  // a hidden dialog must not keep swallowing keys
    if (opener?.isConnected) opener.focus();
    opener = null;
}

function open(opts = {}) {
    return show(opts.kind || 'reindex', opts, async () => {
        const video = opts.video || (opts.videoRel ? FolderPicker.absolutePath(pickerRoots, opts.videoRel) : null);
        if (opts.kind === 'studio') {
            if (opts.graphId) await selectStudioGraph(opts.graphId, opts.videoRel);
        } else if (opts.kind === 'transcribe') {
            $('tEmbed').checked = Boolean(opts.embed);
            if (video) $('tVideo').value = video;
        } else if (opts.kind === 'optical_flow' && video) {
            setFlowVideo(video, opts.videoRel ?? null);
        }
    });
}

function runAgain(item, opts = {}) {
    return show(item.kind, opts, async () => {
        if (item.kind === 'studio') await prefillStudioJob(item);
        else prefillMediaJob(item);
    });
}

return { open, runAgain, close };
})();
