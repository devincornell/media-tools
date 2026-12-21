(function () {
    'use strict';

    const ENDPOINT = '/api/telemetry/events';
    const QUEUE_KEY = 'mediatools.telemetry.queue';
    const VIEWER_KEY = 'mediatools.telemetry.viewer';
    const HEARTBEAT_MS = 15000;
    const MAX_QUEUE = 500;

    function id() {
        if (window.crypto && typeof window.crypto.randomUUID === 'function') {
            return window.crypto.randomUUID();
        }
        return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
    }

    function storedValue(key, fallback) {
        try {
            const existing = localStorage.getItem(key);
            if (existing) return existing;
            localStorage.setItem(key, fallback);
            return fallback;
        } catch (error) {
            if (error.name !== 'SecurityError') console.warn('Telemetry storage unavailable:', error);
            return fallback;
        }
    }

    function finite(value) {
        return Number.isFinite(value) ? value : 0;
    }

    function duration(video) {
        return Number.isFinite(video.duration) ? video.duration : null;
    }

    class VideoTelemetryTracker {
        constructor() {
            this.viewerId = storedValue(VIEWER_KEY, id());
            this.states = new WeakMap();
            this.queue = this.loadQueue();
            this.sending = false;
            this.allStates = new Set();
            window.addEventListener('pagehide', () => this.endAll(true));
            document.addEventListener('visibilitychange', () => {
                if (document.visibilityState === 'hidden') this.flushAll('progress');
            });
            document.addEventListener('fullscreenchange', () => {
                for (const state of this.allStates) {
                    if (state.active) this.emit(state, 'fullscreenchange');
                }
            });
            window.setInterval(() => this.flushAll('progress'), HEARTBEAT_MS);
            this.drain();
        }

        loadQueue() {
            try {
                const value = JSON.parse(localStorage.getItem(QUEUE_KEY) || '[]');
                return Array.isArray(value) ? value.slice(-MAX_QUEUE) : [];
            } catch (error) {
                console.warn('Telemetry queue could not be restored:', error);
                return [];
            }
        }

        saveQueue() {
            try {
                localStorage.setItem(QUEUE_KEY, JSON.stringify(this.queue.slice(-MAX_QUEUE)));
            } catch (error) {
                if (error.name !== 'QuotaExceededError' && error.name !== 'SecurityError') {
                    console.warn('Telemetry queue could not be saved:', error);
                }
            }
        }

        attach(video) {
            let state = this.states.get(video);
            if (state) return state;
            state = {
                video,
                active: false,
                metadata: null,
                sessionId: null,
                anchorAt: null,
                lastPosition: 0,
            };
            this.states.set(video, state);
            this.allStates.add(state);

            video.addEventListener('play', () => {
                if (!state.active) return;
                state.anchorAt = performance.now();
                this.emit(state, 'play');
            });
            video.addEventListener('pause', () => {
                if (!state.active) return;
                const delta = this.captureWatchTime(state);
                this.emit(state, 'pause', delta);
            });
            video.addEventListener('ended', () => {
                if (!state.active) return;
                const delta = this.captureWatchTime(state);
                this.emit(state, 'ended', delta);
            });
            video.addEventListener('seeked', () => {
                if (state.active) this.emit(state, 'seeked');
            });
            video.addEventListener('ratechange', () => {
                if (state.active) this.emit(state, 'ratechange');
            });
            video.addEventListener('volumechange', () => {
                if (state.active) this.emit(state, 'volumechange');
            });
            video.addEventListener('error', () => {
                if (!state.active) return;
                const code = video.error ? video.error.code : null;
                this.emit(state, 'error', 0, code ? `Media error code ${code}` : 'Unknown media error');
            });
            return state;
        }

        start(video, metadata) {
            if (!video || !metadata || !metadata.path) return;
            const state = this.attach(video);
            if (
                state.active &&
                state.metadata.path === metadata.path &&
                state.metadata.player === metadata.player
            ) return;

            this.end(video);
            state.metadata = {
                path: metadata.path.replace(/^\/?video\//, ''),
                title: metadata.title || null,
                player: metadata.player,
            };
            state.sessionId = id();
            state.active = true;
            state.anchorAt = video.paused ? null : performance.now();
            state.lastPosition = finite(video.currentTime);
        }

        end(video) {
            const state = this.states.get(video);
            if (!state || !state.active) return;
            const delta = this.captureWatchTime(state);
            this.emit(state, 'session_end', delta);
            state.active = false;
            state.anchorAt = null;
            state.sessionId = null;
            state.metadata = null;
        }

        endAll(beacon) {
            for (const state of this.allStates) this.end(state.video);
            if (beacon) this.sendQueuedWithBeacon();
        }

        captureWatchTime(state) {
            if (state.anchorAt === null) return 0;
            const delta = Math.max(0, (performance.now() - state.anchorAt) / 1000);
            state.anchorAt = state.video.paused || state.video.ended ? null : performance.now();
            state.lastPosition = finite(state.video.currentTime);
            return Math.min(delta, 3600);
        }

        flushAll(eventType) {
            for (const state of this.allStates) {
                if (!state.active || state.video.paused || state.video.ended) continue;
                this.emit(state, eventType, this.captureWatchTime(state));
            }
        }

        emit(state, eventType, watchDelta = 0, errorMessage = null) {
            if (!state.active || !state.metadata || !state.sessionId) return;
            const video = state.video;
            const event = {
                event_id: id(),
                session_id: state.sessionId,
                viewer_id: this.viewerId,
                video_path: state.metadata.path,
                video_title: state.metadata.title,
                player: state.metadata.player,
                event_type: eventType,
                occurred_at: new Date().toISOString(),
                watch_delta_seconds: Math.max(0, finite(watchDelta)),
                position_seconds: Math.max(0, finite(video.currentTime)),
                media_duration_seconds: duration(video),
                playback_rate: Math.max(0.01, finite(video.playbackRate) || 1),
                volume: Math.max(0, Math.min(1, finite(video.volume))),
                muted: Boolean(video.muted),
                fullscreen: document.fullscreenElement === video,
                viewport_width: window.innerWidth,
                viewport_height: window.innerHeight,
                error_message: errorMessage,
            };
            this.queue.push(event);
            if (this.queue.length > MAX_QUEUE) this.queue.splice(0, this.queue.length - MAX_QUEUE);
            this.saveQueue();
            this.drain();
        }

        async drain() {
            if (this.sending || this.queue.length === 0 || !navigator.onLine) return;
            this.sending = true;
            try {
                while (this.queue.length && navigator.onLine) {
                    const event = this.queue[0];
                    const response = await fetch(ENDPOINT, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(event),
                        keepalive: true,
                    });
                    if (!response.ok) {
                        if (response.status >= 400 && response.status < 500) {
                            console.error('Telemetry event rejected:', response.status, event.event_type);
                            this.queue.shift();
                            this.saveQueue();
                            continue;
                        }
                        return;
                    }
                    this.queue.shift();
                    this.saveQueue();
                }
            } catch (error) {
                console.warn('Telemetry delivery deferred:', error);
            } finally {
                this.sending = false;
            }
        }

        sendQueuedWithBeacon() {
            for (const event of this.queue) {
                const blob = new Blob([JSON.stringify(event)], { type: 'application/json' });
                navigator.sendBeacon(ENDPOINT, blob);
            }
        }
    }

    window.VideoTelemetry = new VideoTelemetryTracker();
    window.addEventListener('online', () => window.VideoTelemetry.drain());
    window.addEventListener('pageshow', () => window.VideoTelemetry.drain());
}());
