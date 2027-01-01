(() => {
    const SKIP_SECONDS = 10;
    const DRAG_THRESHOLD = 8;
    const CONTROL_BAND = 52;

    function clock(seconds) {
        const safe = Math.max(0, Number.isFinite(seconds) ? seconds : 0);
        const hours = Math.floor(safe / 3600);
        const minutes = Math.floor((safe % 3600) / 60);
        const remaining = Math.floor(safe % 60);
        const body = `${hours ? `${hours}:` : ''}${String(minutes).padStart(2, '0')}:${String(remaining).padStart(2, '0')}`;
        return body;
    }

    function seekBy(video, seconds, feedback = true) {
        if (!video || !Number.isFinite(video.duration) || video.duration <= 0) return null;
        const next = Math.min(video.duration, Math.max(0, video.currentTime + seconds));
        video.currentTime = next;
        if (feedback) {
            const direction = seconds < 0 ? '-' : '+';
            showFeedback(video, `${direction}${Math.round(Math.abs(seconds) * 10) / 10}s`);
        }
        return next;
    }

    function hostFor(video) {
        const host = video.parentElement;
        if (host) host.classList.add('video-seek-host');
        return host;
    }

    function showFeedback(video, text) {
        const host = hostFor(video);
        if (!host) return;
        let feedback = host.querySelector(':scope > .video-seek-feedback');
        if (!feedback) {
            feedback = document.createElement('div');
            feedback.className = 'video-seek-feedback';
            feedback.setAttribute('aria-hidden', 'true');
            host.append(feedback);
        }
        feedback.textContent = text;
        feedback.classList.remove('visible');
        requestAnimationFrame(() => feedback.classList.add('visible'));
        clearTimeout(feedback.hideTimer);
        feedback.hideTimer = setTimeout(() => feedback.classList.remove('visible'), 700);
    }

    function attach(video) {
        if (!video || video.dataset.seekAttached === 'true') return video;
        video.dataset.seekAttached = 'true';
        video.classList.add('video-seekable');
        hostFor(video);

        let gesture = null;
        let suppressClick = false;

        const isControlBand = event => {
            const rect = video.getBoundingClientRect();
            return event.clientY - rect.top > rect.height - CONTROL_BAND;
        };

        video.addEventListener('pointerdown', event => {
            if (!event.isPrimary || (event.pointerType === 'mouse' && event.button !== 0) || isControlBand(event)) return;
            gesture = {
                id: event.pointerId,
                x: event.clientX,
                y: event.clientY,
                time: video.currentTime,
                width: video.getBoundingClientRect().width,
                moved: false,
            };
        });

        video.addEventListener('pointermove', event => {
            if (!gesture || event.pointerId !== gesture.id || !Number.isFinite(video.duration)) return;
            const deltaX = event.clientX - gesture.x;
            const deltaY = event.clientY - gesture.y;
            if (!gesture.moved) {
                if (Math.abs(deltaX) <= DRAG_THRESHOLD || Math.abs(deltaX) <= Math.abs(deltaY)) return;
                gesture.moved = true;
                video.setPointerCapture(event.pointerId);
                video.classList.add('seeking');
            }
            event.preventDefault();
            const secondsPerPixel = Math.min(1, Math.max(0.1, video.duration / gesture.width));
            video.currentTime = Math.min(video.duration, Math.max(0, gesture.time + deltaX * secondsPerPixel));
            showFeedback(video, clock(video.currentTime));
        }, { passive: false });

        const finish = event => {
            if (!gesture || event.pointerId !== gesture.id) return;
            if (gesture.moved) {
                suppressClick = true;
                video.classList.remove('seeking');
                setTimeout(() => { suppressClick = false; }, 0);
                if (video.hasPointerCapture(event.pointerId)) video.releasePointerCapture(event.pointerId);
            }
            gesture = null;
        };
        video.addEventListener('pointerup', finish);
        video.addEventListener('pointercancel', finish);

        video.addEventListener('click', event => {
            if (!suppressClick) return;
            event.preventDefault();
            event.stopImmediatePropagation();
        }, true);

        video.addEventListener('dblclick', event => {
            if (isControlBand(event)) return;
            event.preventDefault();
            const rect = video.getBoundingClientRect();
            const direction = event.clientX - rect.left < rect.width / 2 ? -1 : 1;
            seekBy(video, direction * SKIP_SECONDS);
        });

        return video;
    }

    window.VideoSeek = Object.freeze({ attach, seekBy, SKIP_SECONDS });
})();
