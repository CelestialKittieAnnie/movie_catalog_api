/* Shared Movie Video Player, Book Page-Flipper Reader, and XHR upload helpers */
(function () {
  "use strict";

  const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));

  function formatTime(secs) {
    const s = Math.max(0, Math.floor(Number(secs) || 0));
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    const pad = n => String(n).padStart(2, "0");
    return hrs > 0 ? `${hrs}:${pad(mins)}:${pad(rem)}` : `${mins}:${pad(rem)}`;
  }

  function xhrUpload(endpoint, fieldName, file, onProgress, onStatus) {
    return new Promise(resolve => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", endpoint);
      xhr.upload.addEventListener("progress", evt => {
        if (evt.lengthComputable && onProgress) {
          onProgress(Math.round((evt.loaded / evt.total) * 100), evt.loaded >= evt.total);
        }
      });
      xhr.addEventListener("load", () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch (_) {}
        const ok = xhr.status >= 200 && xhr.status < 300;
        if (onStatus) onStatus("POST", endpoint, xhr.status, ok);
        resolve({ ok, data });
      });
      xhr.addEventListener("error", () => {
        if (onStatus) onStatus("POST", endpoint, 0, false);
        resolve({ ok: false, data: { message: "Network error during upload." } });
      });
      const fd = new FormData();
      fd.append(fieldName, file);
      xhr.send(fd);
    });
  }

  let modalsInjected = false;
  function ensureModals() {
    if (modalsInjected) return;
    modalsInjected = true;
    const tpl = document.createElement("div");
    tpl.innerHTML = `
      <div id="movie-player-modal" class="modal-backdrop" hidden>
        <div id="movie-player-dialog" class="modal-dialog player-dialog" role="dialog" aria-modal="true" aria-labelledby="movie-player-title">
          <div class="modal-head">
            <div class="toolbar">
              <h3 id="movie-player-title">Playing Movie</h3>
              <span id="movie-player-resume-badge" class="badge star-badge" hidden></span>
            </div>
            <button type="button" class="modal-close" data-close-media-modal="movie-player" aria-label="Close">&times;</button>
          </div>
          <div class="player-stage">
            <video id="movie-video-el" controls playsinline preload="metadata"></video>
            <div id="movie-loading-overlay" class="media-loading-overlay" role="status" aria-live="polite">
              <span class="media-loading-spinner" aria-hidden="true"></span>
              <span id="movie-loading-label">Loading movie…</span>
            </div>
          </div>
          <div class="player-controls">
            <div class="toolbar">
              <button id="movie-loading-btn" type="button" class="secondary small media-loading-button" disabled hidden>Loading Movie…</button>
              <button id="movie-player-restart-btn" type="button" class="secondary small">↺ Restart 0:00</button>
              <button id="movie-player-finish-btn" type="button" class="secondary small">✓ Mark Finished</button>
            </div>
            <div class="toolbar">
              <button id="movie-player-fullscreen-btn" type="button">⛶ Fullscreen</button>
            </div>
          </div>
        </div>
      </div>

      <div id="book-reader-modal" class="modal-backdrop" hidden>
        <div id="book-reader-dialog" class="modal-dialog reader-dialog" role="dialog" aria-modal="true" aria-labelledby="book-reader-title">
          <div class="modal-head">
            <div class="toolbar">
              <h3 id="book-reader-title">Book Reader</h3>
              <span id="book-reader-format-badge" class="badge col-badge" hidden></span>
              <span id="book-reader-resume-badge" class="badge star-badge" hidden></span>
            </div>

            <div id="embedded-item-modal" class="modal-backdrop" hidden>
              <div id="embedded-item-dialog" class="modal-dialog embedded-item-dialog" role="dialog" aria-modal="true" aria-labelledby="embedded-item-title">
                <div class="modal-head">
                  <h3 id="embedded-item-title">Web Media</h3>
                  <button type="button" class="modal-close" data-close-media-modal="embedded-item" aria-label="Close">&times;</button>
                </div>
                <iframe id="embedded-item-frame" title="Embedded web media" referrerpolicy="strict-origin-when-cross-origin" allow="fullscreen; picture-in-picture"></iframe>
              </div>
            </div>
            <div class="toolbar">
              <button id="book-font-dec-btn" type="button" class="secondary small" hidden>A-</button>
              <button id="book-font-inc-btn" type="button" class="secondary small" hidden>A+</button>
              <button id="book-spread-btn" type="button" class="secondary small">2-Page Spread</button>
              <button id="book-fit-btn" type="button" class="secondary small">Fit Height</button>
              <button id="book-fullscreen-btn" type="button" class="small">⛶ Fullscreen</button>
              <button type="button" class="modal-close" data-close-media-modal="book-reader" aria-label="Close">&times;</button>
            </div>
          </div>
          <div id="book-reader-stage" class="reader-stage">
            <button id="book-prev-btn" type="button" class="reader-nav-btn reader-prev-float" aria-label="Previous Page">‹</button>
            <div id="book-reader-pages" class="reader-pages fit-height"></div>
            <button id="book-next-btn" type="button" class="reader-nav-btn reader-next-float" aria-label="Next Page">›</button>
          </div>
          <div class="reader-foot">
            <div class="toolbar">
              <button id="book-restart-btn" type="button" class="secondary small">↺ Page 1</button>
              <button id="book-finish-btn" type="button" class="secondary small">✓ Finish Book</button>
            </div>
            <div class="reader-slider-wrap">
              <input id="book-reader-slider" type="range" min="1" max="1" value="1" aria-label="Page slider">
              <span class="meta">Page</span>
              <input id="book-page-input" class="page-num-input" type="number" min="1" value="1" aria-label="Page number">
              <span id="book-total-label" class="meta">/ 1</span>
            </div>
          </div>
        </div>
      </div>
    `;
    while (tpl.firstElementChild) {
      document.body.appendChild(tpl.firstElementChild);
    }
    bindMoviePlayerEvents();
    bindBookReaderEvents();
    bindEmbeddedItemEvents();
  }

  // --- Movie Video Player State & Events ---
  const mState = {
    movie: null,
    pendingSeekTime: null,
    lastSavedAtMs: 0,
    onChange: null,
    onStatus: null,
    startedWatching: false,
    retryCount: 0
  };

  let movieConnectionFailureTimer = null;

  function showMovieLoading(label) {
    const overlay = document.getElementById("movie-loading-overlay");
    const loadingLabel = document.getElementById("movie-loading-label");
    const loadingButton = document.getElementById("movie-loading-btn");
    if (!overlay || !loadingLabel) return;
    loadingLabel.textContent = label || "Loading movie…";
    overlay.hidden = false;
    if (loadingButton) {
      loadingButton.textContent = label || "Loading Movie…";
      loadingButton.hidden = false;
    }
  }

  function hideMovieLoading() {
    const overlay = document.getElementById("movie-loading-overlay");
    if (overlay) overlay.hidden = true;
    const loadingButton = document.getElementById("movie-loading-btn");
    if (loadingButton) loadingButton.hidden = true;
  }

  function clearMovieConnectionFailureTimer() {
    if (movieConnectionFailureTimer !== null) {
      window.clearTimeout(movieConnectionFailureTimer);
      movieConnectionFailureTimer = null;
    }
  }

  function verifyMovieConnectionFailure(videoEl) {
    clearMovieConnectionFailureTimer();
    movieConnectionFailureTimer = window.setTimeout(() => {
      movieConnectionFailureTimer = null;
      const errorCode = videoEl.error ? videoEl.error.code : 0;
      const isStillBlocked = (
        errorCode === MediaError.MEDIA_ERR_NETWORK &&
        !videoEl.paused &&
        !videoEl.ended &&
        videoEl.readyState < HTMLMediaElement.HAVE_FUTURE_DATA
      );
      if (isStillBlocked) {
        showMovieLoading("Connection problem. Reconnecting to movie…");
      }
    }, 1200);
  }

  function sendMovieProgress(movieId, payload, useBeacon) {
    if (!movieId) return Promise.resolve(null);
    const url = `/api/movies/${movieId}/progress`;
    const body = JSON.stringify(payload);
    if (useBeacon && navigator.sendBeacon) {
      try {
        navigator.sendBeacon(url, new Blob([body], { type: "application/json" }));
      } catch (_) {}
    }
    return fetch(url, {
      method: "PATCH",
      headers: {"Content-Type": "application/json"},
      body,
      keepalive: Boolean(useBeacon)
    })
      .then(async res => {
        const data = await res.json().catch(() => null);
        if (mState.onStatus) mState.onStatus("PATCH", url, res.status, res.ok);
        return data;
      })
      .catch(() => null);
  }

  function buildMovieProgressPayload(overrideTime, finishedFlag) {
    const videoEl = document.getElementById("movie-video-el");
    const pos = overrideTime != null ? overrideTime : (videoEl.currentTime || 0);
    const dur = Number.isFinite(videoEl.duration) && videoEl.duration > 0 ? videoEl.duration : null;
    const payload = { position_seconds: Math.round(pos * 100) / 100 };
    if (dur !== null) payload.duration_seconds = Math.round(dur * 100) / 100;
    if (finishedFlag !== undefined) payload.finished = Boolean(finishedFlag);
    return payload;
  }

  function applyMovieResumeSeek() {
    const videoEl = document.getElementById("movie-video-el");
    if (!mState.movie || mState.pendingSeekTime === null) return;
    if (!Number.isFinite(videoEl.duration) || videoEl.duration <= 0) return;
    const safeMax = videoEl.duration > 1 ? videoEl.duration - 0.5 : videoEl.duration;
    const target = Math.min(mState.pendingSeekTime, Math.max(0, safeMax));
    if (Math.abs((videoEl.currentTime || 0) - target) > 0.75) {
      try { videoEl.currentTime = target; } catch (_) {}
    } else {
      mState.pendingSeekTime = null;
    }
  }

  async function closeMoviePlayer(markFinished) {
    const modal = document.getElementById("movie-player-modal");
    if (!modal || modal.hidden) return;
    const videoEl = document.getElementById("movie-video-el");
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    }
    const closingMovie = mState.movie;
    const curTime = mState.pendingSeekTime !== null ? mState.pendingSeekTime : (videoEl.currentTime || 0);
    const wasEnded = Boolean(videoEl.ended) || markFinished === true;

    videoEl.pause();
    clearMovieConnectionFailureTimer();
    videoEl.removeAttribute("src");
    videoEl.load();
    modal.hidden = true;
    mState.movie = null;
    mState.pendingSeekTime = null;

    if (closingMovie) {
      const payload = buildMovieProgressPayload(wasEnded ? 0 : curTime, wasEnded);
      await sendMovieProgress(closingMovie.id, payload, false);
      if (mState.onChange) mState.onChange();
    }
  }

  function bindMoviePlayerEvents() {
    const modal = document.getElementById("movie-player-modal");
    const videoEl = document.getElementById("movie-video-el");

    modal.querySelector("[data-close-media-modal='movie-player']").addEventListener("click", () => closeMoviePlayer(false));
    modal.addEventListener("click", e => {
      if (e.target === modal) closeMoviePlayer(false);
    });

    videoEl.addEventListener("loadedmetadata", () => {
      if (!mState.movie) return;
      applyMovieResumeSeek();
      if (mState.pendingSeekTime === null) {
        videoEl.muted = false;
        videoEl.play().catch(error => {
          if (mState.onStatus) mState.onStatus("PLAY", videoEl.src, error.name || "PLAY_FAILED", false);
        });
      }
    });

    videoEl.addEventListener("canplay", () => {
      if (!mState.movie || mState.pendingSeekTime === null) return;
      applyMovieResumeSeek();
    });

    videoEl.addEventListener("playing", () => {
      clearMovieConnectionFailureTimer();
      hideMovieLoading();
    });
    videoEl.addEventListener("timeupdate", () => {
      if (!mState.movie || mState.pendingSeekTime !== null) return;
      clearMovieConnectionFailureTimer();
      hideMovieLoading();
      const now = Date.now();
      if (now - mState.lastSavedAtMs >= 1000) {
        mState.lastSavedAtMs = now;
        const payload = buildMovieProgressPayload(undefined, false);
        sendMovieProgress(mState.movie.id, payload, false).then(updated => {
          if (updated && !mState.startedWatching && updated.is_currently_watching) {
            mState.startedWatching = true;
            if (mState.onChange) mState.onChange();
          }
        });
      }
    });

    videoEl.addEventListener("pause", () => {
      clearMovieConnectionFailureTimer();
      hideMovieLoading();
      if (!mState.movie || mState.pendingSeekTime !== null || videoEl.ended) return;
      sendMovieProgress(mState.movie.id, buildMovieProgressPayload(undefined, false), false).then(() => {
        if (mState.onChange) mState.onChange();
      });
    });

    videoEl.addEventListener("seeked", () => {
      if (!mState.movie) return;
      if (mState.pendingSeekTime !== null) {
        const target = Math.min(mState.pendingSeekTime, Math.max(0, (videoEl.duration || mState.pendingSeekTime) - 0.5));
        if (Math.abs((videoEl.currentTime || 0) - target) <= 2.0) {
          mState.pendingSeekTime = null;
          videoEl.muted = false;
          videoEl.play().catch(error => {
            if (mState.onStatus) mState.onStatus("PLAY", videoEl.src, error.name || "PLAY_FAILED", false);
          });
        }
        return;
      }
      sendMovieProgress(mState.movie.id, buildMovieProgressPayload(undefined, false), false).then(() => {
        if (mState.onChange) mState.onChange();
      });
    });

    videoEl.addEventListener("ended", () => {
      if (!mState.movie) return;
      mState.pendingSeekTime = null;
      const id = mState.movie.id;
      sendMovieProgress(id, buildMovieProgressPayload(0, true), false).then(() => {
        if (mState.onChange) mState.onChange();
      });

      videoEl.addEventListener("error", () => {
        if (!mState.movie) return;
        const code = videoEl.error ? videoEl.error.code : 0;
        if (code !== MediaError.MEDIA_ERR_NETWORK) return;
        verifyMovieConnectionFailure(videoEl);
        if (mState.onStatus) mState.onStatus("MEDIA", videoEl.src, `MEDIA_ERROR_${code}`, false);
        if (mState.retryCount < 2 && (code === 2 || code === 3)) {
          mState.retryCount += 1;
          const source = new URL(toMediaProxyUrl(mState.movie.video_url), window.location.origin);
          source.searchParams.set("retry", String(mState.retryCount));
          videoEl.src = source.href;
          videoEl.load();
          videoEl.play().catch(error => {
            if (mState.onStatus) mState.onStatus("PLAY", videoEl.src, error.name || "PLAY_FAILED", false);
          });
        }
      });
    });

    document.getElementById("movie-player-restart-btn").addEventListener("click", () => {
      if (!mState.movie) return;
      mState.pendingSeekTime = null;
      videoEl.currentTime = 0;
      videoEl.play().catch(() => {});
      sendMovieProgress(mState.movie.id, buildMovieProgressPayload(0, false), false);
      document.getElementById("movie-player-resume-badge").hidden = true;
    });

    document.getElementById("movie-player-finish-btn").addEventListener("click", () => {
      closeMoviePlayer(true);
    });

    document.getElementById("movie-player-fullscreen-btn").addEventListener("click", () => {
      if (videoEl.requestFullscreen) videoEl.requestFullscreen().catch(() => {});
      else if (videoEl.webkitRequestFullscreen) videoEl.webkitRequestFullscreen();
    });
  }

  function openMoviePlayer(movie, opts) {
    ensureModals();
    mState.onChange = opts && opts.onChange ? opts.onChange : null;
    mState.onStatus = opts && opts.onStatus ? opts.onStatus : null;
    if (!movie || !movie.video_url) {
      if (opts && opts.onMissingMedia) opts.onMissingMedia(movie);
      return;
    }

    const modal = document.getElementById("movie-player-modal");
    const videoEl = document.getElementById("movie-video-el");
    const resumeBadge = document.getElementById("movie-player-resume-badge");

    mState.movie = movie;
    clearMovieConnectionFailureTimer();
    mState.startedWatching = Boolean(movie.is_currently_watching);
    mState.retryCount = 0;
    const savedPos = Number(movie.last_position_seconds || 0);
    const dur = movie.duration_seconds != null ? Number(movie.duration_seconds) : null;
    const shouldResume = Boolean(movie.in_progress) && savedPos > 0 && (dur === null || savedPos < Math.max(0, dur - 2));
    mState.pendingSeekTime = shouldResume ? savedPos : null;
    mState.lastSavedAtMs = Date.now();

    document.getElementById("movie-player-title").textContent = `${movie.title} (${movie.year})`;
    if (shouldResume) {
      resumeBadge.textContent = `Resumed at ${formatTime(savedPos)}`;
      resumeBadge.hidden = false;
    } else {
      resumeBadge.hidden = true;
    }

    modal.hidden = false;
    showMovieLoading(mState.pendingSeekTime !== null ? "Loading resume point…" : "Loading movie…");
    videoEl.muted = true;
    if (!videoEl.volume || videoEl.volume === 0) videoEl.volume = 1;
    videoEl.src = toMediaProxyUrl(movie.video_url);
    videoEl.load();
    videoEl.play().catch(error => {
      if (mState.onStatus) mState.onStatus("PLAY", videoEl.src, error.name || "PLAY_FAILED", false);
    });
  }

  // --- Book Page-Flipper Reader State & Events ---
  const bState = {
    book: null,
    pages: [],
    currentPage: 1,
    spreadMode: true,
    fitWidth: false,
    fontSizePx: 18,
    hasFlipped: false,
    onChange: null,
    onStatus: null
  };

  function sendBookProgress(bookId, payload, useBeacon) {
    if (!bookId) return Promise.resolve(null);
    const url = `/api/books/${bookId}/progress`;
    const body = JSON.stringify(payload);
    if (useBeacon && navigator.sendBeacon) {
      try {
        navigator.sendBeacon(url, new Blob([body], { type: "application/json" }));
      } catch (_) {}
    }
    return fetch(url, {
      method: "PATCH",
      headers: {"Content-Type": "application/json"},
      body,
      keepalive: Boolean(useBeacon)
    })
      .then(async res => {
        const data = await res.json().catch(() => null);
        if (bState.onStatus) bState.onStatus("PATCH", url, res.status, res.ok);
        return data;
      })
      .catch(() => null);
  }

  function bookStepSize() {
    const cur = bState.pages[bState.currentPage - 1];
    return (bState.spreadMode && cur && cur.type === "image") ? 2 : 1;
  }

  function isBookAtFinalView() {
    const total = bState.pages.length;
    if (!total) return false;
    if (total === 1) return false;
    const shownEnd = Math.min(total, bState.currentPage + bookStepSize() - 1);
    return shownEnd >= total;
  }

  function renderBookPageContent(direction) {
    const pagesEl = document.getElementById("book-reader-pages");
    const pages = bState.pages;
    const total = pages.length;
    if (!total) return;

    const pIdx = Math.max(0, Math.min(total - 1, bState.currentPage - 1));
    bState.currentPage = pIdx + 1;
    const item = pages[pIdx];

    const classes = ["reader-pages", bState.fitWidth ? "fit-width" : "fit-height"];
    if (bState.spreadMode && item.type === "image") classes.push("spread");
    pagesEl.className = classes.join(" ");

    const hasTextPages = pages.some(p => p.type === "text");
    document.getElementById("book-font-dec-btn").hidden = !hasTextPages;
    document.getElementById("book-font-inc-btn").hidden = !hasTextPages;

    if (item.type === "text") {
      pagesEl.innerHTML = `<article class="reader-text-card" style="font-size:${bState.fontSizePx}px">${(item.paragraphs || []).map(p => `<p>${esc(p)}</p>`).join("")}</article>`;
    } else if (bState.spreadMode && pIdx + 1 < total && pages[pIdx + 1].type === "image") {
      pagesEl.innerHTML = `
        <img class="reader-img" src="${esc(item.url)}" alt="Page ${pIdx + 1}">
        <img class="reader-img" src="${esc(pages[pIdx + 1].url)}" alt="Page ${pIdx + 2}">
      `;
    } else {
      pagesEl.innerHTML = `<img class="reader-img" src="${esc(item.url)}" alt="Page ${pIdx + 1}">`;
    }

    if (direction === "next" || direction === "prev") {
      pagesEl.classList.remove("flip-next", "flip-prev");
      void pagesEl.offsetWidth;
      pagesEl.classList.add(direction === "next" ? "flip-next" : "flip-prev");
    }

    const slider = document.getElementById("book-reader-slider");
    const pageInput = document.getElementById("book-page-input");
    slider.max = String(total);
    slider.value = String(bState.currentPage);
    pageInput.max = String(total);
    pageInput.value = String(bState.currentPage);
    document.getElementById("book-total-label").textContent = `/ ${total}`;
    document.getElementById("book-prev-btn").disabled = bState.currentPage <= 1;
    document.getElementById("book-next-btn").disabled = bState.currentPage >= total;

    [pIdx + 1, pIdx + 2].forEach(idx => {
      if (idx < total && pages[idx] && pages[idx].type === "image") {
        const pre = new Image();
        pre.src = pages[idx].url;
      }
    });
  }

  function persistBookPage() {
    if (!bState.book) return;
    const total = bState.pages.length;
    const atEnd = (total >= 2 && isBookAtFinalView());
    const payload = { last_page: atEnd ? total : bState.currentPage, finished: atEnd };
    sendBookProgress(bState.book.id, payload, false).then(updated => {
      if (updated && bState.onChange) bState.onChange();
    });
  }

  function goToBookPage(targetPage, direction) {
    const total = bState.pages.length;
    if (!total) return;
    const clamped = Math.max(1, Math.min(total, targetPage));
    if (clamped === bState.currentPage && direction) return;
    bState.currentPage = clamped;
    bState.hasFlipped = true;
    renderBookPageContent(direction);
    document.getElementById("book-reader-stage").scrollTop = 0;
    persistBookPage();
  }

  function nextBookPage() {
    goToBookPage(bState.currentPage + bookStepSize(), "next");
  }

  function prevBookPage() {
    goToBookPage(bState.currentPage - bookStepSize(), "prev");
  }

  async function closeBookReader(forceFinish) {
    const modal = document.getElementById("book-reader-modal");
    if (!modal || modal.hidden) return;
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    }
    const closingBook = bState.book;
    const total = bState.pages.length;
    const finalPage = bState.currentPage;
    const atEnd = Boolean(forceFinish) || (total >= 2 && isBookAtFinalView()) || (total === 1 && forceFinish === true);

    modal.hidden = true;
    document.getElementById("book-reader-pages").innerHTML = "";
    bState.book = null;
    bState.pages = [];

    if (closingBook) {
      const payload = {
        last_page: atEnd ? Math.max(1, total) : finalPage,
        finished: atEnd
      };
      await sendBookProgress(closingBook.id, payload, false);
      if (bState.onChange) bState.onChange();
    }
  }

  function bindBookReaderEvents() {
    const modal = document.getElementById("book-reader-modal");
    const dialog = document.getElementById("book-reader-dialog");
    const pagesEl = document.getElementById("book-reader-pages");

    modal.querySelector("[data-close-media-modal='book-reader']").addEventListener("click", () => closeBookReader(false));
    modal.addEventListener("click", e => {
      if (e.target === modal) closeBookReader(false);
    });

    document.getElementById("book-prev-btn").addEventListener("click", prevBookPage);
    document.getElementById("book-next-btn").addEventListener("click", nextBookPage);
    document.getElementById("book-reader-slider").addEventListener("input", e => goToBookPage(Number(e.target.value), null));
    document.getElementById("book-page-input").addEventListener("change", e => goToBookPage(Number(e.target.value), null));
    document.getElementById("book-restart-btn").addEventListener("click", () => {
      document.getElementById("book-reader-resume-badge").hidden = true;
      goToBookPage(1, "prev");
    });
    document.getElementById("book-finish-btn").addEventListener("click", () => closeBookReader(true));

    document.getElementById("book-spread-btn").addEventListener("click", () => {
      bState.spreadMode = !bState.spreadMode;
      document.getElementById("book-spread-btn").textContent = bState.spreadMode ? "2-Page Spread" : "Single Page";
      renderBookPageContent(null);
    });

    document.getElementById("book-fit-btn").addEventListener("click", () => {
      bState.fitWidth = !bState.fitWidth;
      document.getElementById("book-fit-btn").textContent = bState.fitWidth ? "Fit Width" : "Fit Height";
      renderBookPageContent(null);
    });

    document.getElementById("book-font-dec-btn").addEventListener("click", () => {
      bState.fontSizePx = Math.max(13, bState.fontSizePx - 2);
      renderBookPageContent(null);
    });

    document.getElementById("book-font-inc-btn").addEventListener("click", () => {
      bState.fontSizePx = Math.min(28, bState.fontSizePx + 2);
      renderBookPageContent(null);
    });

    document.getElementById("book-fullscreen-btn").addEventListener("click", () => {
      if (!document.fullscreenElement) {
        if (dialog.requestFullscreen) dialog.requestFullscreen().catch(() => {});
        else if (dialog.webkitRequestFullscreen) dialog.webkitRequestFullscreen();
      } else {
        document.exitFullscreen().catch(() => {});
      }
    });

    document.addEventListener("fullscreenchange", () => {
      const btn = document.getElementById("book-fullscreen-btn");
      if (btn) btn.textContent = document.fullscreenElement ? "⛶ Exit Fullscreen" : "⛶ Fullscreen";
    });

    pagesEl.addEventListener("click", e => {
      if (e.target.closest(".reader-text-card") && window.getSelection && window.getSelection().toString()) return;
      const rect = document.getElementById("book-reader-stage").getBoundingClientRect();
      if (e.clientX - rect.left < rect.width * 0.35) prevBookPage();
      else nextBookPage();
    });
  }

  function bindEmbeddedItemEvents() {
    const modal = document.getElementById("embedded-item-modal");
    modal.querySelector("[data-close-media-modal='embedded-item']").addEventListener("click", closeEmbeddedItem);
    modal.addEventListener("click", e => {
      if (e.target === modal) closeEmbeddedItem();
    });
  }

  function closeEmbeddedItem() {
    const modal = document.getElementById("embedded-item-modal");
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    document.getElementById("embedded-item-frame").removeAttribute("src");
  }

  function openEmbeddedItem(item, opts) {
    ensureModals();
    const url = item && item.web_url;
    if (!url) {
      if (opts && opts.onMissingMedia) opts.onMissingMedia(item);
      return;
    }
    if (isDirectMediaUrl(url) && item.director) {
      openMoviePlayer({ ...item, video_url: url }, opts);
      return;
    }
    document.getElementById("embedded-item-title").textContent = item.title || "Web Media";
    document.getElementById("embedded-item-frame").src = toEmbeddableUrl(url);
    document.getElementById("embedded-item-modal").hidden = false;
  }

  function isDirectMediaUrl(url) {
    if (!url) return false;
    try {
      const path = new URL(url, window.location.origin).pathname.toLowerCase();
      return /\.(mp4|m4v|mov|webm|ogv|ogg|avi|wmv|flv|ts|mts|m2ts|mpg|mpeg|3gp|vob|divx|f4v)$/.test(path);
    } catch (_) {
      return false;
    }
  }

  function toEmbeddableUrl(url) {
    try {
      const parsed = new URL(url, window.location.origin);
      const host = parsed.hostname.toLowerCase().replace(/^www\./, "");
      if (host === "youtu.be") {
        return `https://www.youtube.com/embed/${parsed.pathname.slice(1).split("/")[0]}`;
      }

      if (host === "youtube.com" || host === "m.youtube.com") {
        if (parsed.pathname === "/watch") {
          const videoId = parsed.searchParams.get("v");
          if (videoId) return `https://www.youtube.com/embed/${videoId}`;
        }
      }

      if (host === "vimeo.com") {
        const videoId = parsed.pathname.split("/").filter(Boolean)[0];
        if (videoId && /^\d+$/.test(videoId)) {
          return `https://player.vimeo.com/video/${videoId}`;
        }
      }
      if (host === "drive.google.com") {
        const match = parsed.pathname.match(/\/file\/d\/([^/]+)/);
        if (match) return `https://drive.google.com/file/d/${match[1]}/preview`;
      }
      return parsed.href;
    } catch (_) {
      return url;
    }
  }

  function toMediaProxyUrl(url) {
    if (!isDirectMediaUrl(url)) return url;
    const proxyUrl = new URL("/api/media_proxy", window.location.origin);
    proxyUrl.searchParams.set("url", url);
    return proxyUrl.href;
  }

  async function openBookReader(book, opts) {
    ensureModals();
    bState.onChange = opts && opts.onChange ? opts.onChange : null;
    bState.onStatus = opts && opts.onStatus ? opts.onStatus : null;
    if (!book || !book.file_url) {
      if (opts && opts.onMissingMedia) opts.onMissingMedia(book);
      return;
    }

    const res = await fetch(`/api/books/${book.id}/pages`);
    const data = await res.json().catch(() => null);
    if (bState.onStatus) bState.onStatus("GET", `/api/books/${book.id}/pages`, res.status, res.ok);
    if (!res.ok || !data || !(data.pages || []).length) {
      if (opts && opts.onMissingMedia) opts.onMissingMedia(book);
      return;
    }

    const bk = data.book || book;
    bState.book = bk;
    bState.pages = data.pages;
    bState.hasFlipped = false;

    const total = data.pages.length;
    const saved = Math.max(1, Math.min(total, Number(bk.last_page || 1)));
    const shouldResume = Boolean(bk.in_progress) && saved > 1 && saved < total;
    bState.currentPage = shouldResume ? saved : 1;

    document.getElementById("book-reader-title").textContent = `${bk.title}`;
    const fmtBadge = document.getElementById("book-reader-format-badge");
    if (bk.format) {
      fmtBadge.textContent = bk.format;
      fmtBadge.hidden = false;
    } else {
      fmtBadge.hidden = true;
    }

    const resBadge = document.getElementById("book-reader-resume-badge");
    if (shouldResume) {
      resBadge.textContent = `Resumed p.${bState.currentPage}`;
      resBadge.hidden = false;
    } else {
      resBadge.hidden = true;
    }

    document.getElementById("book-reader-modal").hidden = false;
    renderBookPageContent(null);
    const opened = await sendBookProgress(
      bk.id,
      { opened: true, last_page: bState.currentPage, finished: false },
      false
    );
    if (opened && bState.onChange) bState.onChange();
  }

  // Global keyboard & tab-hide lifecycle for active media modals
  document.addEventListener("keydown", e => {
    const embeddedModal = document.getElementById("embedded-item-modal");
    if (embeddedModal && !embeddedModal.hidden) {
      if (e.key === "Escape") {
        e.stopImmediatePropagation();
        closeEmbeddedItem();
      }
      return;
    }
    const playerModal = document.getElementById("movie-player-modal");
    if (playerModal && !playerModal.hidden) {
      if (e.key === "Escape" && !document.fullscreenElement) {
        e.stopImmediatePropagation();
        closeMoviePlayer(false);
      } else if ((e.key === "f" || e.key === "F") && !e.target.matches("input,textarea")) {
        document.getElementById("movie-player-fullscreen-btn").click();
      }
      return;
    }
    const readerModal = document.getElementById("book-reader-modal");
    if (readerModal && !readerModal.hidden) {
      if (e.target.tagName === "INPUT") return;
      if (e.key === "ArrowRight" || e.key === "PageDown" || e.key === " ") {
        e.preventDefault();
        nextBookPage();
      } else if (e.key === "ArrowLeft" || e.key === "PageUp") {
        e.preventDefault();
        prevBookPage();
      } else if (e.key === "f" || e.key === "F") {
        document.getElementById("book-fullscreen-btn").click();
      } else if (e.key === "Escape" && !document.fullscreenElement) {
        e.stopImmediatePropagation();
        closeBookReader(false);
      }
    }
  }, true);

  function flushAllOnHide() {
    const playerModal = document.getElementById("movie-player-modal");
    if (playerModal && !playerModal.hidden && mState.movie && mState.pendingSeekTime === null) {
      sendMovieProgress(mState.movie.id, buildMovieProgressPayload(undefined, false), true);
    }
    const readerModal = document.getElementById("book-reader-modal");
    if (readerModal && !readerModal.hidden && bState.book) {
      const total = bState.pages.length;
      const atEnd = (total >= 2 && isBookAtFinalView());
      sendBookProgress(
        bState.book.id,
        { last_page: atEnd ? total : bState.currentPage, finished: atEnd },
        true
      );
    }
  }

  window.addEventListener("pagehide", flushAllOnHide);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flushAllOnHide();
  });

  async function uploadAndAttachComicVolume(seriesId, file, onProgress, onStatus) {
    const up = await xhrUpload(`/api/comics/${seriesId}/upload`, "comic", file, onProgress, onStatus);
    if (!up.ok || !up.data || !up.data.file_url) {
      return { ok: false, message: (up.data && up.data.message) || "Comic upload failed." };
    }
    let nextVol = 1;
    try {
      const detRes = await fetch(`/api/comics/${seriesId}/detail`);
      const detData = await detRes.json().catch(() => null);
      if (detRes.ok && detData && Array.isArray(detData.volumes)) {
        nextVol = detData.volumes.reduce((m, v) => Math.max(m, v.volume_number || 0), 0) + 1;
      }
    } catch (_) {}

    const baseTitle = file.name.replace(/\.[^.]+$/, "").trim() || `Volume ${nextVol}`;
    const volBody = {
      volume_number: nextVol,
      title: baseTitle,
      read: false,
      cover_url: up.data.auto_cover_url || null,
      file_url: up.data.file_url,
      original_file_path: up.data.original_file_path || null,
      format: up.data.format || null,
      total_pages: up.data.total_pages || 0,
      pages: up.data.pages || []
    };
    const volRes = await fetch(`/api/comics/${seriesId}/volumes`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(volBody)
    });
    const volData = await volRes.json().catch(() => null);
    if (onStatus) onStatus("POST", `/api/comics/${seriesId}/volumes`, volRes.status, volRes.ok);
    if (!volRes.ok) {
      return { ok: false, message: (volData && volData.message) || "Failed to save comic volume." };
    }
    return { ok: true, uploadData: up.data, volumeData: volData };
  }

  window.CatalogMediaTools = {
    formatTime,
    uploadMovieVideo(file, onProgress, onStatus) {
      return xhrUpload("/api/movies/upload_video", "video", file, onProgress, onStatus);
    },
    uploadBookFile(file, onProgress, onStatus) {
      return xhrUpload("/api/books/upload_book", "book", file, onProgress, onStatus);
    },
    uploadComicFile(seriesId, file, onProgress, onStatus) {
      return xhrUpload(`/api/comics/${seriesId}/upload`, "comic", file, onProgress, onStatus);
    },
    uploadAndAttachComicVolume,
    openMoviePlayer,
    openBookReader,
    openEmbeddedItem,
    isDirectMediaUrl,
    toMediaProxyUrl
  };
})();
