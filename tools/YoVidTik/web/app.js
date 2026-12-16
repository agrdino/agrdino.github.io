"use strict";

const ui = Object.fromEntries([
  "source-form", "source-url", "pick-source", "count", "split", "startup", "form-error", "download-source", "source-status", "average-duration",
  "export-speed", "export-speed-value", "part-template",
  "download-progress-box", "download-label", "download-percent", "download-progress",
  "cut-progress-box", "cut-label", "cut-percent", "cut-progress",
  "workflow-tabs", "youtube-tab", "merge-tab", "youtube-workspace", "merge-workspace", "results-panel", "empty-hint",
  "media-form", "merge-url", "pick-audio", "extract-audio", "download-audio", "audio-preview", "local-video-path", "pick-video",
  "merge-audio", "download-merged", "merge-basis", "merge-basis-hint", "merge-count", "merge-warning", "media-status", "media-error",
  "merge-speed", "merge-speed-value", "merge-cut", "merge-cut-status", "merge-cut-progress-box", "merge-cut-label", "merge-cut-percent", "merge-cut-progress",
  "media-progress-box", "media-label", "media-percent", "media-progress",
  "open-settings", "close-settings", "settings-dialog", "settings-form", "settings-status",
  "cache-path", "output-path", "pick-cache", "pick-output", "save-settings", "default-settings", "purge-videos",
  "total", "empty", "result", "segments", "save-status", "video-title", "cut", "cut-status",
].map((id) => [id, document.getElementById(id)]));

const lastJobKey = "yovidtik:local:last-job";
const lastMediaKey = "yovidtik:local:last-media";
const lastWorkflowKey = "yovidtik:local:workflow";
const sessionValues = new Map();
let job = null;
const mediaJobs = { audio: null, merge: null };
let mergePath = "";
let activeWorkflow = "youtube";
let displayed = null;
let segmentControls = [];
let operating = false;
let activePreview = null;
const observedPreviews = new WeakMap();
const previewObserver = typeof IntersectionObserver === "function" ? new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    const preview = observedPreviews.get(entry.target);
    if (preview) loadPreview(preview);
  }
}, { rootMargin: "120px 0px" }) : null;
let settings = null;
let settingsBusy = false;

function readValue(key) {
  if (sessionValues.has(key)) return sessionValues.get(key);
  try { return JSON.parse(localStorage.getItem(key) || "null"); }
  catch { return null; }
}

function writeValue(key, value) {
  sessionValues.set(key, value);
  try {
    localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

async function api(path, payload) {
  const options = payload === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  };
  let response;
  try { response = await fetch(path, options); }
  catch { throw new Error("Mất kết nối với máy chủ cục bộ. Hãy kiểm tra YoVidTik và thử lại."); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || "Máy chủ không xử lý được yêu cầu này.");
    error.code = data.code;
    throw error;
  }
  return data;
}

function message(id, text) {
  ui[id].textContent = text;
  ui[id].hidden = !text;
}

function youtubeVideoUrl(raw) {
  if (!raw) return "";
  try {
    const link = new URL(raw.includes("://") ? raw : "https://" + raw);
    if (!["http:", "https:"].includes(link.protocol) || link.username || link.password || link.port) return "";
    const pieces = link.pathname.split("/").filter(Boolean);
    let id = "";
    if (link.hostname === "youtu.be" && pieces.length === 1) id = pieces[0];
    if (["youtube.com", "www.youtube.com", "m.youtube.com"].includes(link.hostname)) {
      if (pieces.length === 1 && pieces[0] === "watch") id = link.searchParams.get("v") || "";
      if (pieces.length === 2 && ["shorts", "live", "embed"].includes(pieces[0])) id = pieces[1];
    }
    return /^[A-Za-z0-9_-]{11}$/.test(id) ? "https://www.youtube.com/watch?v=" + id : "";
  } catch {
    return "";
  }
}

function inputSource(id = "source-url") {
  const raw = ui[id].value.trim();
  return youtubeVideoUrl(raw) || raw;
}

function matchingVideo() {
  return job && (job.source ?? job.url) === inputSource() ? job : null;
}

function canCut() {
  return matchingVideo()?.status === "ready" && job.count === ui.count.valueAsNumber;
}

function averageDuration(durationMs, count) {
  if (!Number.isFinite(durationMs) || durationMs <= 0 || !Number.isInteger(count) || count < 1 || count > 20) return "";
  const seconds = durationMs / count / 1000;
  if (seconds < 1) return "dưới 00:01";
  const rounded = Math.round(seconds);
  const minutes = String(Math.floor(rounded / 60)).padStart(2, "0");
  return minutes + ":" + String(rounded % 60).padStart(2, "0");
}

function refreshSourceControls() {
  ui.cut.disabled = operating || !canCut();
  const source = matchingVideo();
  message("source-status", source?.status === "downloaded" ? "Đã có video nguồn. Bạn có thể chia mốc." : "");
  const average = averageDuration(source?.duration_ms, ui.count.valueAsNumber);
  message("average-duration", average ? "Trung bình mỗi phần dài " + average : "");
  showOutput("cut-status", source);
  if (activeWorkflow === "youtube") renderResults(source);
}

function setOperating(value) {
  operating = value;
  for (const id of [
    "source-url", "pick-source", "count", "split", "download-source", "export-speed",
    "merge-url", "pick-audio", "local-video-path", "pick-video", "merge-basis", "merge-count", "merge-speed",
  ]) ui[id].disabled = value;
  refreshSourceControls();
  refreshMediaControls();
  refreshSettingsControls();
}

function tuneSlider(slider, output, label) {
  output.textContent = label;
  slider.setAttribute("aria-valuetext", label);
}

function speedLabel(value) {
  return Number(value).toLocaleString("vi-VN", { maximumFractionDigits: 2 }) + "×";
}

function applyPreviewAdjustments(preview) {
  const { dom, video } = preview;
  const volume = Number(dom.volume.value);
  const speed = Number(dom.speed.value);
  video.volume = volume;
  video.defaultPlaybackRate = speed;
  video.playbackRate = speed;
  dom["volume-icon"].setAttribute("href", volume ? "#i-volume" : "#i-mute");
  tuneSlider(dom.volume, dom["volume-value"], Math.round(volume * 100) + "%");
  tuneSlider(dom.speed, dom["speed-value"], speedLabel(speed));
}

function showProgress(kind, visible, progress, label) {
  ui[kind + "-progress-box"].hidden = !visible;
  if (!visible) return;
  const bar = ui[kind + "-progress"];
  const known = Number.isFinite(progress);
  if (known) bar.value = progress;
  else bar.removeAttribute("value");
  ui[kind + "-label"].textContent = label;
  ui[kind + "-percent"].textContent = known ? progress + "%" : "";
}

function matchingMedia(kind) {
  const current = mediaJobs[kind];
  return current && (current.source ?? current.url) === inputSource("merge-url") ? current : null;
}

function preparedMerge() {
  const merge = matchingMedia("merge");
  if (!merge?.basis || merge.basis !== ui["merge-basis"].value || merge.audio_id !== matchingMedia("audio")?.id) return null;
  return (merge.video_source ?? mergePath) === inputSource("local-video-path") ? merge : null;
}

function warningText(adjustment, part) {
  if (!adjustment) return "";
  const { kind, from_ms: from } = adjustment;
  if (kind === "audio_cut") return "Âm thanh dư sau mốc kết thúc đã được cắt.";
  if (kind === "video_cut") return "Hình ảnh dư sau mốc kết thúc đã được cắt.";
  const effect = kind === "audio_pad" ? "Âm thanh im lặng" : "Hình ảnh chuyển sang màu đen";
  if (part && part.start_ms >= from) return kind === "audio_pad" ? "Phần này im lặng toàn bộ." : "Phần này có màn hình đen toàn bộ.";
  const start = formatTiming(from - (part?.start_ms ?? 0));
  return effect + " từ " + start + (part ? " trong phần này." : " đến hết video.");
}

function refreshMediaControls() {
  const audio = matchingMedia("audio");
  const merge = matchingMedia("merge");
  const prepared = preparedMerge();
  const running = [audio, merge].find((item) => item?.status === "processing");
  ui["extract-audio"].disabled = operating;
  ui["merge-audio"].disabled = operating;
  ui["merge-cut"].disabled = operating || prepared?.status !== "ready" || prepared.count !== ui["merge-count"].valueAsNumber;
  const audioUrl = audio?.status === "exported" ? "/output/" + audio.id + "/am-thanh.m4a" : "";
  const player = ui["audio-preview"];
  player.hidden = ui["download-audio"].hidden = !audioUrl;
  if (audioUrl) {
    ui["download-audio"].href = audioUrl;
    if (player.getAttribute("src") !== audioUrl + "?preview=1") player.src = audioUrl + "?preview=1";
  } else if (player.hasAttribute("src")) {
    ui["download-audio"].removeAttribute("href");
    player.removeAttribute("src");
    player.load();
  }
  ui["download-merged"].hidden = merge?.status !== "exported";
  if (merge?.status === "exported") ui["download-merged"].href = "/output/" + merge.id + "/video-ghep-am-thanh.mp4";
  message("merge-basis-hint", ui["merge-basis"].value === "audio"
    ? "Hình ảnh dư sẽ bị cắt. Nếu video ngắn hơn, phần cuối sẽ có màn hình đen."
    : "Âm thanh dư sẽ bị cắt. Nếu âm thanh ngắn hơn, phần cuối sẽ im lặng.");
  message("merge-warning", prepared?.adjustment ? "Video " + formatTiming(prepared.video_ms) + " · Âm thanh "
    + formatTiming(prepared.audio_ms) + ". " + warningText(prepared.adjustment) : "");
  showProgress("media", Boolean(running), running?.progress, running?.progress_label);
  showProgress("merge-cut", prepared?.status === "cutting", prepared?.progress, prepared?.progress_label || "Đang xuất video…");
  showOutput("merge-cut-status", prepared);
  if (activeWorkflow === "merge") renderResults(prepared);
}

function assignMediaJob(next) {
  mediaJobs[next.kind] = next;
  refreshMediaControls();
  if (next.error && matchingMedia(next.kind)) message("media-error", next.error);
}

function rememberMedia() {
  writeValue(lastMediaKey, { audio: mediaJobs.audio?.id, merge: mediaJobs.merge?.id, path: mergePath });
}

async function extractAudio(source, audioId) {
  const next = await api("/api/media", { kind: "audio", source, audio_id: audioId });
  assignMediaJob(next);
  rememberMedia();
  return followJob(next, assignMediaJob);
}

async function runMedia(kind) {
  if (operating || !ui["merge-url"].reportValidity()) return;
  const source = inputSource("merge-url");
  if (!source) {
    message("media-error", "Hãy nhập link YouTube hoặc đường dẫn tệp lấy âm thanh.");
    ui["merge-url"].focus();
    return;
  }
  const videoSource = inputSource("local-video-path");
  if (kind === "merge" && !videoSource) {
    message("media-error", "Hãy nhập link YouTube hoặc chọn video trên máy.");
    ui["local-video-path"].focus();
    return;
  }
  const count = ui["merge-count"].valueAsNumber;
  setOperating(true);
  message("media-error", "");
  showProgress("media", true, null, "Đang chuẩn bị…");
  try {
    if (kind === "audio") {
      await extractAudio(source);
      return;
    }
    const audio = await extractAudio(source, matchingMedia("audio")?.id);
    if (audio.status !== "exported") return;
    const prepared = preparedMerge();
    const resplit = prepared?.count !== count && ["downloaded", "ready", "done"].includes(prepared?.status);
    let next;
    if (resplit) {
      try {
        next = await api("/api/jobs/" + prepared.id + "/split", { count });
      } catch (error) {
        if (error.code !== "source_changed") throw error;
      }
    }
    next ??= await api("/api/media", { kind, source, count, video_source: videoSource, basis: ui["merge-basis"].value, audio_id: audio.id });
    mergePath = videoSource;
    assignMediaJob(next);
    rememberMedia();
    await followJob(next, assignMediaJob);
  } catch (error) {
    message("media-error", error.message);
    showProgress("media", false);
  } finally {
    setOperating(false);
  }
}

async function pickMediaFile(inputId, buttonId, kind) {
  if (operating) return;
  const isCut = inputId === "source-url";
  const errorId = isCut ? "form-error" : "media-error";
  setOperating(true);
  message(errorId, "");
  if (!isCut) message("media-status", "Hãy chọn tệp trong hộp thoại Windows.");
  try {
    const raw = ui[inputId].value.trim();
    const data = await api("/api/media/pick", { kind, path: youtubeVideoUrl(raw) ? "" : raw });
    if (data.path) ui[inputId].value = data.path;
  } catch (error) {
    message(errorId, error.message);
  } finally {
    if (!isCut) message("media-status", "");
    setOperating(false);
    if (activeWorkflow === (isCut ? "youtube" : "merge")) ui[buttonId].focus();
  }
}

async function restoreMedia() {
  const saved = readValue(lastMediaKey);
  if (!saved) return;
  mergePath = typeof saved.path === "string" ? saved.path : "";
  ui["local-video-path"].value = mergePath;
  setOperating(true);
  try {
    for (const kind of ["audio", "merge"]) {
      const id = saved[kind];
      if (typeof id !== "string" || !/^[a-f0-9]{16}$/.test(id)) continue;
      const previous = await api("/api/jobs/" + id).catch(() => null);
      if (previous?.kind !== kind) continue;
      if (!ui["merge-url"].value) ui["merge-url"].value = previous.source ?? previous.url;
      if (previous.video_source) ui["local-video-path"].value = previous.video_source;
      if (previous.basis) ui["merge-basis"].value = previous.basis;
      if (previous.count && kind === "merge") ui["merge-count"].value = previous.count;
      assignMediaJob(previous);
      await followJob(previous, assignMediaJob);
    }
  } catch (error) {
    message("media-error", error.message);
  } finally {
    setOperating(false);
  }
}

function refreshSettingsControls() {
  const enabled = !settingsBusy && Boolean(settings);
  for (const id of ["cache-path", "output-path", "pick-cache", "pick-output", "default-settings"]) {
    ui[id].disabled = !enabled;
  }
  ui["save-settings"].disabled = !enabled || operating;
  ui["purge-videos"].disabled = !enabled || operating;
}

function settingsMessage(text, error = false) {
  message("settings-status", text);
  ui["settings-status"].classList.toggle("error", error);
}

function paths(cache, output) {
  ui["cache-path"].value = cache;
  ui["output-path"].value = output;
}

async function openSettings() {
  if (settingsBusy) return;
  ui["settings-dialog"].showModal();
  settingsBusy = true;
  refreshSettingsControls();
  settingsMessage("Đang đọc cài đặt…");
  try {
    settings = await api("/api/settings");
    paths(settings.cache, settings.output);
    settingsMessage("");
  } catch (error) {
    settings = null;
    settingsMessage(error.message, true);
  } finally {
    settingsBusy = false;
    refreshSettingsControls();
  }
}

async function pick(kind) {
  if (settingsBusy || !settings) return;
  settingsBusy = true;
  refreshSettingsControls();
  settingsMessage("Hãy chọn thư mục trong hộp thoại Windows.");
  try {
    const data = await api("/api/settings/pick", { kind });
    if (data.path) ui[kind + "-path"].value = data.path;
    settingsMessage("");
  } catch (error) {
    settingsMessage(error.message, true);
  } finally {
    settingsBusy = false;
    refreshSettingsControls();
  }
}

async function saveSettings(event) {
  event.preventDefault();
  if (settingsBusy || operating || !settings) return;
  const payload = { cache: ui["cache-path"].value, output: ui["output-path"].value };
  settingsBusy = true;
  refreshSettingsControls();
  try {
    settings = await api("/api/settings", payload);
    paths(settings.cache, settings.output);
    settingsMessage("Đã lưu đường dẫn.");
  } catch (error) {
    settingsMessage(error.message, true);
  } finally {
    settingsBusy = false;
    refreshSettingsControls();
  }
}

async function purgeVideos() {
  if (settingsBusy || operating || !settings) return;
  if (!window.confirm("Xóa vĩnh viễn video nguồn, clip và âm thanh do YoVidTik lưu trên máy?")) return;
  settingsBusy = true;
  refreshSettingsControls();
  clearPreviews();
  settingsMessage("Đang dọn video…");
  try {
    const result = await api("/api/settings/purge", { confirm: true });
    job = null;
    mediaJobs.audio = mediaJobs.merge = null;
    mergePath = "";
    renderResults(null);
    refreshSourceControls();
    refreshMediaControls();
    message("cut-status", "");
    message("media-error", "");
    writeValue(lastJobKey, null);
    writeValue(lastMediaKey, null);
    const deleted = "Đã xóa " + result.deleted + " tệp.";
    settingsMessage(result.failures ? deleted + " Có " + result.failures + " tệp hoặc thư mục chưa dọn được." : deleted, Boolean(result.failures));
  } catch (error) {
    renderResults(activeWorkflow === "merge" ? preparedMerge() : job);
    settingsMessage(error.message, true);
  } finally {
    settingsBusy = false;
    refreshSettingsControls();
  }
}

function sourceFragment(preview) {
  return "/source/" + preview.jobId + "#t=" + preview.start.toFixed(3) + "," + preview.end.toFixed(3);
}

function loadPreview(preview) {
  if (preview.disposed) return;
  previewObserver?.unobserve(preview.dom.preview);
  if (!preview.video.hasAttribute("src")) preview.video.src = sourceFragment(preview);
}

function formatPreviewTime(time) {
  const seconds = Math.floor(time);
  const hours = Math.floor(seconds / 3600);
  const parts = [Math.floor(seconds / 60) % 60, seconds % 60];
  if (hours > 0) parts.unshift(hours);
  return parts.map((value) => String(value).padStart(2, "0")).join(":");
}

function formatTiming(milliseconds) {
  const fraction = milliseconds % 1000;
  const seconds = formatPreviewTime(milliseconds / 1000);
  return fraction ? seconds + "." + String(fraction).padStart(3, "0").replace(/0+$/, "") : seconds;
}

function setPreviewPosition(preview, time) {
  const { dom, start, end } = preview;
  const position = Math.max(start, Math.min(end, time));
  dom.seek.value = String(Math.round((position - start) * 1000 / (end - start)));
  const label = formatPreviewTime(position);
  if (dom.position.textContent !== label) {
    dom.position.textContent = label;
    dom.seek.setAttribute("aria-valuetext", label);
  }
}

function setPreviewControls(preview) {
  const { dom, video } = preview;
  dom.seek.disabled = !preview.ready;
  const label = video.paused ? "Phát" : "Tạm dừng";
  dom["play-icon"].setAttribute("href", video.paused ? "#i-play" : "#i-pause");
  dom.play.setAttribute("aria-label", label + " phần " + preview.number);
  dom.play.title = label;
}

function stopFrame(preview) {
  if (preview.frameRequest === null) return;
  if (preview.video.cancelVideoFrameCallback) preview.video.cancelVideoFrameCallback(preview.frameRequest);
  else cancelAnimationFrame(preview.frameRequest);
  preview.frameRequest = null;
}

function guardPlayback(preview, time = preview.video.currentTime) {
  const { start, end, video } = preview;
  if (preview.disposed || !preview.ready || video.seeking) return;
  if (time >= end) {
    preview.ended = true;
    video.pause();
    setPreviewPosition(preview, end);
    if (video.currentTime > end) video.currentTime = Math.max(start, end - 0.001);
    return;
  }
  if (time < start - 0.025) {
    video.currentTime = start;
    return;
  }
  if (!preview.ended) setPreviewPosition(preview, time);
}

function checkFrame(preview) {
  const { video } = preview;
  if (preview.frameRequest !== null || video.paused || !preview.ready || preview.disposed) return;
  if (video.requestVideoFrameCallback) {
    preview.frameRequest = video.requestVideoFrameCallback((_, frame) => {
      preview.frameRequest = null;
      guardPlayback(preview, Math.max(frame.mediaTime, video.currentTime));
      checkFrame(preview);
    });
  } else {
    preview.frameRequest = requestAnimationFrame(() => {
      preview.frameRequest = null;
      guardPlayback(preview);
      checkFrame(preview);
    });
  }
}

function showPreviewStatus(preview, text) {
  preview.dom.status.textContent = text;
  preview.dom.status.hidden = !text;
}

async function togglePlayback(preview) {
  const { video, start, end } = preview;
  if (!video.paused) {
    video.pause();
    return;
  }
  if (activePreview && activePreview !== preview) activePreview.video.pause();
  activePreview = preview;
  loadPreview(preview);
  if (preview.ready && (preview.ended || video.currentTime < start || video.currentTime >= end - 0.035)) {
    video.currentTime = start;
    setPreviewPosition(preview, start);
  }
  preview.ended = false;
  showPreviewStatus(preview, "");
  try { await video.play(); }
  catch (error) {
    if (activePreview === preview) activePreview = null;
    if (!preview.disposed && error.name !== "AbortError") showPreviewStatus(preview, "Không phát được phần xem trước.");
  }
}

function wirePreview(preview) {
  const { dom, video, start, end } = preview;
  video.addEventListener("loadedmetadata", () => {
    if (preview.disposed) return;
    if (Math.abs(video.currentTime - start) > 0.01) video.currentTime = start;
    preview.ready = true;
    applyPreviewAdjustments(preview);
    setPreviewControls(preview);
    checkFrame(preview);
  });
  video.addEventListener("timeupdate", () => guardPlayback(preview));
  video.addEventListener("seeked", () => guardPlayback(preview));
  video.addEventListener("play", () => {
    if (preview.disposed) return;
    ui["audio-preview"].pause();
    if (activePreview && activePreview !== preview) activePreview.video.pause();
    activePreview = preview;
    setPreviewControls(preview);
    checkFrame(preview);
  });
  video.addEventListener("pause", () => {
    if (activePreview === preview) activePreview = null;
    stopFrame(preview);
    if (preview.ready && video.currentTime >= end - 0.035) {
      preview.ended = true;
      setPreviewPosition(preview, end);
    }
    setPreviewControls(preview);
  });
  video.addEventListener("ended", () => {
    preview.ended = true;
    setPreviewPosition(preview, end);
    setPreviewControls(preview);
  });
  video.addEventListener("error", () => {
    if (preview.disposed) return;
    preview.ready = false;
    setPreviewControls(preview);
    showPreviewStatus(preview, "Trình duyệt không phát được phần này.");
  });
  dom.play.addEventListener("click", () => void togglePlayback(preview));
  dom.seek.addEventListener("input", () => {
    if (!preview.ready) return;
    const target = start + (end - start) * Number(dom.seek.value) / 1000;
    preview.ended = target >= end;
    if (preview.ended) video.pause();
    video.currentTime = Math.min(target, Math.max(start, end - 0.035));
    setPreviewPosition(preview, target);
  });
  for (const slider of [dom.volume, dom.speed]) slider.addEventListener("input", () => applyPreviewAdjustments(preview));
}

function clearPreviews() {
  for (const { preview } of segmentControls) {
    preview.disposed = true;
    previewObserver?.unobserve(preview.dom.preview);
    observedPreviews.delete(preview.dom.preview);
    preview.video.pause();
    stopFrame(preview);
    if (preview.video.hasAttribute("src")) {
      preview.video.removeAttribute("src");
      preview.video.load();
    }
  }
  activePreview = null;
  displayed = null;
  segmentControls = [];
  ui.segments.replaceChildren();
}

function createPartCard(current, part, description, save) {
  const item = ui["part-template"].content.firstElementChild.cloneNode(true);
  const fields = ["title", "download", "preview", "video", "play", "play-icon", "seek", "range", "position", "volume", "volume-icon", "volume-label", "volume-value",
    "speed", "speed-label", "speed-value", "description", "description-label", "status", "tiktok", "warning"];
  const dom = Object.fromEntries(fields.map((key) => [key, item.querySelector('[data-part="' + key + '"]')]));
  const name = "phan-" + String(part.number).padStart(2, "0") + ".mp4";
  dom.title.textContent = "Phần " + part.number;
  dom.warning.textContent = warningText(part.adjustment, part);
  dom.warning.hidden = !dom.warning.textContent;
  dom.preview.setAttribute("aria-label", "Xem trước phần " + part.number);
  dom.video.setAttribute("aria-label", "Video xem trước phần " + part.number);
  dom.download.href = "/output/" + current.id + "/" + name;
  dom.download.download = name;
  dom.download.setAttribute("aria-label", "Tải MP4 phần " + part.number);
  for (const key of ["volume", "speed", "description"]) {
    dom[key].id = key + "-" + part.number;
    dom[key + "-label"].htmlFor = dom[key].id;
    if (key !== "description") dom[key + "-value"].setAttribute("for", dom[key].id);
  }
  dom.description.value = description;
  dom["description-label"].textContent = "Mô tả phần " + part.number;
  dom.description.addEventListener("input", () => save(dom.description.value));

  const preview = {
    dom, video: dom.video, number: part.number, jobId: current.id, start: part.start_ms / 1000, end: part.end_ms / 1000,
    frameRequest: null, ready: false, ended: false, disposed: false,
  };
  dom.range.textContent = formatTiming(part.start_ms) + "–" + formatTiming(part.end_ms);
  setPreviewPosition(preview, preview.start);
  setPreviewControls(preview);
  wirePreview(preview);
  yoVidTikTikTok.bindClip(dom.tiktok, current.id, part.number, () => {
    activePreview?.video.pause();
    return dom.description.value;
  });
  return { item, preview, download: dom.download, tiktok: dom.tiktok };
}

function renderParts(current) {
  const view = current.id + ":" + current.count;
  if (displayed === view) return;
  clearPreviews();
  displayed = view;
  let videoId = "file:" + current.source;
  if (current.kind === "merge") videoId = "merge:" + (current.source_id || current.id);
  else if (current.url) videoId = new URL(current.url).searchParams.get("v");
  const key = "yovidtik:notes:v2:" + videoId + ":" + current.count;
  const existing = readValue(key);
  const notes = Array.isArray(existing) ? existing : [];

  segmentControls = current.parts.map((part, index) => {
    const description = typeof notes[index] === "string" ? notes[index] : "";
    return createPartCard(current, part, description, (value) => {
      notes[index] = value;
      const saved = writeValue(key, notes);
      message("save-status", saved ? "Đã lưu mô tả trong trình duyệt." : "Mô tả được giữ đến khi đóng trang.");
    });
  });
  ui.segments.replaceChildren(...segmentControls.map((control) => control.item));
  message("save-status", "");
  for (const { preview } of segmentControls) {
    if (previewObserver) {
      observedPreviews.set(preview.dom.preview, preview);
      previewObserver.observe(preview.dom.preview);
    } else {
      loadPreview(preview);
    }
  }
}

function renderResults(current) {
  const hasParts = Boolean(current?.parts.length);
  ui.result.hidden = !hasParts;
  ui.empty.hidden = hasParts;
  ui.total.hidden = !hasParts;
  ui.total.textContent = hasParts ? current.count + " phần" : "";
  ui["video-title"].textContent = current?.title || "";
  if (hasParts) {
    renderParts(current);
    for (const control of segmentControls) {
      control.download.hidden = current.status !== "done";
      control.tiktok.hidden = current.status !== "done";
    }
  } else if (displayed) {
    clearPreviews();
  }
}

function showOutput(id, current) {
  const output = current?.output_path || (current?.output_root ? current.output_root + "\\" + current.id : "");
  message(id, current?.status === "done" ? "Đã lưu " + current.count + " video trong " + output : "");
}

function selectWorkflow(workflow) {
  if (activeWorkflow !== workflow) clearPreviews();
  activeWorkflow = workflow;
  const isMerge = workflow === "merge";
  if (!isMerge) ui["audio-preview"].pause();
  for (const name of ["youtube", "merge"]) {
    const selected = name === workflow;
    ui[name + "-tab"].setAttribute("aria-selected", String(selected));
    ui[name + "-tab"].tabIndex = selected ? 0 : -1;
    ui[name + "-workspace"].hidden = !selected;
  }
  const workspace = ui[workflow + "-workspace"];
  if (ui["results-panel"].parentElement !== workspace) workspace.append(ui["results-panel"]);
  ui["empty-hint"].textContent = isMerge ? "Bấm Ghép và chia mốc để xem các phần đã ghép." : "Bấm Chia mốc để xem danh sách phần.";
  renderResults(isMerge ? preparedMerge() : matchingVideo());
  writeValue(lastWorkflowKey, workflow);
}

function assignJob(next) {
  job = next;
  showProgress("download", job.status === "downloading", job.progress, job.progress_label || "Đang chuẩn bị video nguồn…");
  showProgress("cut", job.status === "cutting", job.progress, job.progress_label || "Đang cắt video…");
  message("form-error", job.error);
  refreshSourceControls();
}

async function followJob(current = job, apply = assignJob) {
  while (["downloading", "cutting", "processing"].includes(current.status)) {
    await new Promise((resolve) => setTimeout(resolve, 750));
    current = await api("/api/jobs/" + current.id);
    apply(current);
  }
  return current;
}

async function begin(mode) {
  if (operating || !ui["source-url"].reportValidity() || (mode === "split" && !ui.count.reportValidity())) return;
  const source = inputSource();
  if (!source) {
    message("form-error", "Hãy nhập link YouTube hoặc đường dẫn tệp video.");
    ui["source-url"].focus();
    return;
  }
  const payload = { mode, source, count: ui.count.valueAsNumber };
  setOperating(true);
  message("form-error", "");
  if (mode === "download") showProgress("download", true, null, "Đang kiểm tra video nguồn…");
  try {
    let next;
    try {
      next = await api("/api/jobs", payload);
    } catch (error) {
      if (error.code !== "download_required" || mode !== "split") throw error;
      if (!window.confirm("Video nguồn chưa được tải. Tải xuống rồi chia mốc?")) return;
      showProgress("download", true, null, "Đang chuẩn bị tải video…");
      next = await api("/api/jobs", { ...payload, allow_download: true });
    }
    writeValue(lastJobKey, next.id);
    assignJob(next);
    await followJob();
  } catch (error) {
    showProgress("download", false);
    message("form-error", error.message);
  } finally {
    setOperating(false);
  }
}

async function runCut(workflow) {
  const merge = workflow === "merge";
  const current = merge ? preparedMerge() : job;
  if (operating || (merge ? ui["merge-cut"].disabled : !canCut())) return;
  const assign = merge ? assignMediaJob : assignJob;
  const errorId = merge ? "media-error" : "form-error";
  const progressId = merge ? "merge-cut" : "cut";
  const speed = Number(ui[merge ? "merge-speed" : "export-speed"].value);
  setOperating(true);
  message(errorId, "");
  showProgress(progressId, true, 0, "Đang chuẩn bị xuất video…");
  try {
    const next = await api("/api/jobs/" + current.id + "/cut", { speed });
    assign(next);
    await followJob(next, assign);
  } catch (error) {
    showProgress(progressId, false);
    message(errorId, error.message);
  } finally {
    setOperating(false);
  }
}

async function restoreJob() {
  const id = readValue(lastJobKey);
  if (typeof id !== "string" || !/^[a-f0-9]{16}$/.test(id)) return;
  setOperating(true);
  try {
    const previous = await api("/api/jobs/" + id);
    if (!ui["source-url"].value) ui["source-url"].value = previous.source ?? previous.url;
    if (previous.count) ui.count.value = previous.count;
    assignJob(previous);
    await followJob();
  } catch (error) {
    if (job) message("form-error", error.message);
  } finally {
    setOperating(false);
  }
}

ui["source-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  void begin("split");
});
ui.cut.addEventListener("click", () => void runCut("youtube"));
ui["download-source"].addEventListener("click", () => void begin("download"));
ui["pick-source"].addEventListener("click", () => void pickMediaFile("source-url", "pick-source", "video"));
ui["source-url"].addEventListener("input", () => {
  message("form-error", "");
  refreshSourceControls();
});
ui["media-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  void runMedia("merge");
});
ui["extract-audio"].addEventListener("click", () => void runMedia("audio"));
ui["audio-preview"].addEventListener("play", () => activePreview?.video.pause());
ui["pick-audio"].addEventListener("click", () => void pickMediaFile("merge-url", "pick-audio", "audio"));
ui["pick-video"].addEventListener("click", () => void pickMediaFile("local-video-path", "pick-video", "video"));
ui["merge-cut"].addEventListener("click", () => void runCut("merge"));
for (const id of ["merge-url", "local-video-path", "merge-basis", "merge-count"]) {
  ui[id].addEventListener("input", () => {
    message("media-error", "");
    refreshMediaControls();
  });
}
for (const workflow of ["youtube", "merge"]) {
  const tab = ui[workflow + "-tab"];
  tab.addEventListener("click", () => selectWorkflow(workflow));
  tab.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === "Home" || (event.key !== "End" && workflow === "merge") ? "youtube" : "merge";
    selectWorkflow(next);
    ui[next + "-tab"].focus();
  });
}
ui.count.addEventListener("input", refreshSourceControls);
for (const id of ["export-speed", "merge-speed"]) {
  ui[id].addEventListener("input", () => tuneSlider(ui[id], ui[id + "-value"], speedLabel(ui[id].value)));
}
ui["open-settings"].addEventListener("click", () => void openSettings());
ui["close-settings"].addEventListener("click", () => ui["settings-dialog"].close());
ui["settings-form"].addEventListener("submit", (event) => void saveSettings(event));
ui["pick-cache"].addEventListener("click", () => void pick("cache"));
ui["pick-output"].addEventListener("click", () => void pick("output"));
ui["default-settings"].addEventListener("click", () => {
  if (settings) paths(settings.default_cache, settings.default_output);
});
ui["purge-videos"].addEventListener("click", () => void purgeVideos());

document.addEventListener("visibilitychange", () => {
  if (document.hidden) activePreview?.video.pause();
});

if (location.protocol === "file:") {
  ui["source-form"].hidden = true;
  ui["workflow-tabs"].hidden = true;
  ui["results-panel"].hidden = true;
  ui["open-settings"].disabled = true;
  ui.startup.hidden = false;
} else {
  yoVidTikTikTok.init();
  selectWorkflow(readValue(lastWorkflowKey) === "merge" ? "merge" : "youtube");
  void restoreJob().then(restoreMedia);
}
