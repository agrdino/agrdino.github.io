"use strict";

const ui = Object.fromEntries([
  "source-form", "source-url", "count", "split", "startup", "form-error", "download-source", "source-status", "average-duration",
  "export-speed", "export-speed-value", "part-template",
  "download-progress-box", "download-label", "download-percent", "download-progress",
  "cut-progress-box", "cut-label", "cut-percent", "cut-progress",
  "open-settings", "close-settings", "settings-dialog", "settings-form", "settings-status",
  "cache-path", "output-path", "pick-cache", "pick-output", "save-settings", "default-settings", "purge-videos",
  "total", "empty", "result", "segments", "save-status", "video-title", "cut", "cut-status",
].map((id) => [id, document.getElementById(id)]));

const lastJobKey = "yovidtik:local:last-job";
const sessionValues = new Map();
let job = null;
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

function inputVideoUrl() {
  const raw = ui["source-url"].value.trim();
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

function canCut() {
  return job?.status === "ready" && job.url === inputVideoUrl() && job.count === ui.count.valueAsNumber;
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
  const source = job?.url === inputVideoUrl() ? job : null;
  message("source-status", source?.status === "downloaded" ? "Đã có video nguồn. Bạn có thể chia mốc." : "");
  const average = averageDuration(source?.duration_ms, ui.count.valueAsNumber);
  message("average-duration", average ? "Trung bình mỗi phần dài " + average : "");
}

function setOperating(value) {
  operating = value;
  for (const id of ["source-url", "count", "split", "download-source", "export-speed"]) ui[id].disabled = value;
  refreshSourceControls();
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
  if (!window.confirm("Xóa vĩnh viễn video nguồn và tất cả clip do YoVidTik lưu trên máy?")) return;
  settingsBusy = true;
  refreshSettingsControls();
  clearPreviews();
  settingsMessage("Đang dọn video…");
  try {
    const result = await api("/api/settings/purge", { confirm: true });
    job = null;
    ui.total.hidden = true;
    ui.result.hidden = true;
    ui.empty.hidden = false;
    refreshSourceControls();
    message("cut-status", "");
    writeValue(lastJobKey, null);
    const deleted = "Đã xóa " + result.deleted + " tệp.";
    settingsMessage(result.failures ? deleted + " Có " + result.failures + " tệp hoặc thư mục chưa dọn được." : deleted, Boolean(result.failures));
  } catch (error) {
    if (job?.parts.length) renderJob();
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

function createPartCard(part, description, save) {
  const item = ui["part-template"].content.firstElementChild.cloneNode(true);
  const fields = ["title", "download", "preview", "video", "play", "play-icon", "seek", "range", "position", "volume", "volume-icon", "volume-label", "volume-value",
    "speed", "speed-label", "speed-value", "description", "description-label", "status", "tiktok"];
  const dom = Object.fromEntries(fields.map((key) => [key, item.querySelector('[data-part="' + key + '"]')]));
  const name = "phan-" + String(part.number).padStart(2, "0") + ".mp4";
  dom.title.textContent = "Phần " + part.number;
  dom.preview.setAttribute("aria-label", "Xem trước phần " + part.number);
  dom.video.setAttribute("aria-label", "Video xem trước phần " + part.number);
  dom.download.href = "/output/" + job.id + "/" + name;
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
    dom, video: dom.video, number: part.number, jobId: job.id, start: part.start_ms / 1000, end: part.end_ms / 1000,
    frameRequest: null, ready: false, ended: false, disposed: false,
  };
  dom.range.textContent = formatPreviewTime(preview.start) + "-" + formatPreviewTime(preview.end);
  setPreviewPosition(preview, preview.start);
  setPreviewControls(preview);
  wirePreview(preview);
  yoVidTikTikTok.bindClip(dom.tiktok, job.id, part.number, () => {
    activePreview?.video.pause();
    return dom.description.value;
  });
  return { item, preview, download: dom.download, tiktok: dom.tiktok };
}

function renderParts() {
  const view = job.id + ":" + job.count;
  if (displayed === view) return;
  displayed = view;
  const videoId = new URL(job.url).searchParams.get("v");
  const key = "yovidtik:notes:v2:" + videoId + ":" + job.count;
  const existing = readValue(key);
  const notes = Array.isArray(existing) ? existing : [];

  segmentControls = job.parts.map((part, index) => {
    const description = typeof notes[index] === "string" ? notes[index] : "";
    return createPartCard(part, description, (value) => {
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

function renderJob() {
  const hasParts = job.parts.length > 0;
  ui.result.hidden = !hasParts;
  ui.empty.hidden = hasParts;
  ui.total.hidden = !hasParts;
  ui.total.textContent = job.count + " phần";
  ui["video-title"].textContent = job.title;
  showProgress("download", job.status === "downloading", job.progress, job.progress_label || "Đang tải video nguồn…");
  showProgress("cut", job.status === "cutting", job.progress, job.progress_label || "Đang cắt video…");
  message("form-error", job.error);
  if (hasParts) {
    renderParts();
    for (const control of segmentControls) {
      control.download.hidden = job.status !== "done";
      control.tiktok.hidden = job.status !== "done";
    }
  }
  refreshSourceControls();
  const output = job.output_path || (job.output_root ? job.output_root + "\\" + job.id : "output/" + job.id);
  message("cut-status", job.status === "done" ? "Đã lưu " + job.count + " video trong " + output : "");
}

function assignJob(next) {
  if (next.id !== job?.id || next.count !== job?.count) {
    clearPreviews();
  }
  job = next;
  renderJob();
}

async function followJob() {
  while (job.status === "downloading" || job.status === "cutting") {
    await new Promise((resolve) => setTimeout(resolve, 750));
    assignJob(await api("/api/jobs/" + job.id));
  }
}

async function begin(mode) {
  if (operating || !ui["source-url"].reportValidity() || (mode === "split" && !ui.count.reportValidity())) return;
  const url = inputVideoUrl();
  if (!url) {
    message("form-error", "Hãy nhập link hợp lệ của một video YouTube.");
    ui["source-url"].focus();
    return;
  }
  const payload = { mode, url, count: ui.count.valueAsNumber };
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

async function runCut() {
  if (operating || !canCut()) return;
  setOperating(true);
  message("form-error", "");
  showProgress("cut", true, 0, "Đang chuẩn bị cắt…");
  try {
    assignJob(await api("/api/jobs/" + job.id + "/cut", { speed: Number(ui["export-speed"].value) }));
    await followJob();
  } catch (error) {
    showProgress("cut", false);
    message("form-error", error.message);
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
    ui["source-url"].value = previous.url;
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
ui.cut.addEventListener("click", () => void runCut());
ui["download-source"].addEventListener("click", () => void begin("download"));
ui["source-url"].addEventListener("input", refreshSourceControls);
ui.count.addEventListener("input", refreshSourceControls);
ui["export-speed"].addEventListener("input", () => tuneSlider(ui["export-speed"], ui["export-speed-value"], speedLabel(ui["export-speed"].value)));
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
  ui["open-settings"].disabled = true;
  ui.startup.hidden = false;
} else {
  yoVidTikTikTok.init();
  void restoreJob();
}
