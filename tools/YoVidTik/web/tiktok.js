"use strict";

const yoVidTikTikTok = (() => {
  const elements = {};
  const privacyLabels = {
    PUBLIC_TO_EVERYONE: "Công khai",
    MUTUAL_FOLLOW_FRIENDS: "Bạn bè",
    FOLLOWER_OF_CREATOR: "Người theo dõi",
    SELF_ONLY: "Chỉ mình tôi",
  };
  const statusLabels = {
    SENDING: "Đang gửi clip sang TikTok…",
    CHECK_REQUIRED: "Cần kiểm tra lại kết quả trên TikTok.",
    PROCESSING_UPLOAD: "TikTok đang xử lý clip. Việc này có thể mất vài phút.",
    PROCESSING_DOWNLOAD: "TikTok đang xử lý clip. Việc này có thể mất vài phút.",
    SEND_TO_USER_INBOX: "TikTok đã gửi thông báo vào Hộp thư.",
    PUBLISH_COMPLETE: "Clip đã được đăng trên TikTok.",
    FAILED: "Gửi clip thất bại.",
  };
  let account = {};
  let clip = null;
  let ticket = "";
  let version = 0;
  let timer;
  let working = false;

  function showMessage(element, text) {
    element.textContent = text;
    element.hidden = !text;
  }

  function updateAccount(next) {
    account = next;
    elements.connect.hidden = Boolean(next.connected);
    elements.account.hidden = !next.connected;
    if (!next.connected) elements.account.open = false;
    showMessage(elements.name, next.connected ? next.name : "");
  }

  async function changeAccount(connect) {
    elements.connect.disabled = true;
    elements.disconnect.disabled = true;
    showMessage(elements["account-status"], "");
    try {
      if (connect) {
        const result = await api("/api/tiktok/connect", {});
        location.assign(result.url);
      } else {
        updateAccount(await api("/api/tiktok/disconnect", {}));
        showMessage(elements["account-status"], "Đã ngắt kết nối TikTok.");
      }
    } catch (error) {
      showMessage(elements["account-status"], error.message);
    } finally {
      elements.connect.disabled = false;
      elements.disconnect.disabled = false;
      if (!connect && !account.connected) elements.connect.focus();
    }
  }

  function init() {
    const names = [
      "connect", "disconnect", "account", "name", "account-status", "dialog", "title", "close", "form", "mode", "preview", "target",
      "options", "direct-fields", "caption", "privacy", "comments", "duet", "stitch", "commercial", "commercial-fields",
      "own-brand", "branded", "brand-hint", "brand-policy", "aigc", "draft-hint", "consent", "send", "status", "progress",
      "inbox", "post-link", "refresh", "retry",
    ];
    for (const name of names) elements[name] = document.getElementById("tiktok-" + name);

    elements.connect.addEventListener("click", () => void changeAccount(true));
    elements.disconnect.addEventListener("click", () => void changeAccount(false));
    document.addEventListener("click", (event) => {
      if (!elements.account.contains(event.target)) elements.account.open = false;
    });
    elements.account.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !elements.account.open) return;
      elements.account.open = false;
      elements.account.querySelector("summary").focus();
    });
    elements.close.addEventListener("click", () => elements.dialog.close());
    elements.mode.addEventListener("change", () => void prepare());
    elements.form.addEventListener("submit", (event) => {
      event.preventDefault();
      void send();
    });
    elements.form.addEventListener("input", updateConsent);
    elements.refresh.addEventListener("click", () => void checkStatus(version));
    elements.retry.addEventListener("click", () => void prepare(true));
    elements.dialog.addEventListener("close", () => {
      version++;
      clearTimeout(timer);
      elements.preview.pause();
      elements.preview.removeAttribute("src");
      elements.preview.load();
      clip = null;
    });

    const url = new URL(location.href);
    const callback = url.searchParams.get("tiktok");
    if (callback) {
      const message = callback === "connected" ? "Đã kết nối tài khoản TikTok." : url.searchParams.get("message") || "Chưa kết nối được TikTok.";
      showMessage(elements["account-status"], message);
      url.searchParams.delete("tiktok");
      url.searchParams.delete("message");
      history.replaceState(history.state, "", url);
    }
    void api("/api/tiktok/account").then(updateAccount).catch(() => {});
  }

  function option(value, label) {
    const result = document.createElement("option");
    result.value = value;
    result.textContent = label;
    return result;
  }

  function bindClip(button, jobId, number, caption) {
    button.setAttribute("aria-label", "Đăng phần " + number + " lên TikTok");
    button.addEventListener("click", () => void open(jobId, number, caption()));
  }

  async function open(jobId, number, caption) {
    try {
      updateAccount(await api("/api/tiktok/account"));
    } catch (error) {
      showMessage(elements["account-status"], error.message);
      return;
    }
    if (!account.connected) {
      const message = account.configured ? "Hãy bấm Login để kết nối TikTok trước." : "Hãy cấu hình Client key và Client secret TikTok theo README.";
      showMessage(elements["account-status"], message);
      elements.connect.focus();
      return;
    }
    const modes = [];
    if (account.scopes.includes("video.upload")) modes.push(option("draft", "Gửi bản nháp"));
    if (account.scopes.includes("video.publish")) modes.push(option("direct", "Đăng trực tiếp"));
    if (!modes.length) {
      showMessage(elements["account-status"], "Tài khoản chưa cấp quyền gửi bản nháp hoặc đăng trực tiếp. Hãy ngắt kết nối rồi cấp quyền lại.");
      return;
    }
    if (elements.dialog.open) return;
    clip = { jobId, number, caption };
    elements.mode.replaceChildren(...modes);
    elements.title.textContent = "Chia sẻ phần " + number + " lên TikTok";
    const filename = "phan-" + String(number).padStart(2, "0") + ".mp4";
    elements.preview.src = "/output/" + jobId + "/" + filename + "?preview=1";
    elements.dialog.showModal();
    await prepare();
  }

  function path(action) {
    return "/api/tiktok/clip/" + clip.jobId + "/" + clip.number + "/" + action;
  }

  function setWorking(value) {
    working = value;
    elements.mode.disabled = value;
    elements.refresh.disabled = value;
    elements.retry.disabled = value;
    updateConsent();
  }

  function updateConsent() {
    const direct = elements.mode.value === "direct";
    const commercial = direct && elements.commercial.checked;
    const brandsAllowed = ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS"].includes(elements.privacy.value);
    elements["commercial-fields"].hidden = !commercial;
    elements.branded.disabled = !brandsAllowed;
    if (!commercial) elements["own-brand"].checked = false;
    if (!commercial || !brandsAllowed) elements.branded.checked = false;
    const isBranded = commercial && elements.branded.checked;
    const hasBrand = commercial && elements["own-brand"].checked;
    elements["brand-policy"].hidden = !isBranded;
    for (const choice of elements.privacy.options) {
      choice.disabled = !choice.value || (isBranded && !["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS"].includes(choice.value));
    }
    let brandHint = "";
    if (commercial && !brandsAllowed) brandHint = "Hợp tác có trả phí cần chế độ Công khai hoặc Bạn bè.";
    if (hasBrand) brandHint = "TikTok sẽ gắn nhãn Nội dung quảng bá.";
    if (isBranded) brandHint = "TikTok sẽ gắn nhãn Hợp tác có trả phí.";
    showMessage(elements["brand-hint"], brandHint);
    elements.send.disabled = working || !ticket || !elements.consent.checked || (direct && !elements.privacy.value) || (commercial && !(isBranded || hasBrand));
  }

  async function prepare(retry = false) {
    clearTimeout(timer);
    const current = ++version;
    const mode = elements.mode.value;
    ticket = "";
    elements.options.hidden = true;
    elements.target.hidden = true;
    elements.progress.hidden = true;
    elements.inbox.hidden = true;
    elements["post-link"].hidden = true;
    elements.refresh.hidden = true;
    elements.retry.hidden = true;
    elements.consent.checked = false;
    setWorking(true);
    showMessage(elements.status, "Đang kiểm tra clip và tài khoản TikTok…");
    try {
      const response = await api(path("prepare"), { mode });
      if (current !== version) return;
      if (response.post?.status && !(retry && response.post.status === "FAILED")) {
        renderStatus(response.post, current);
        return;
      }
      ticket = response.ticket;
      const direct = mode === "direct";
      const sandbox = direct && !account.public_posts;
      showMessage(elements.target, "Tài khoản nhận clip: " + response.creator.name + (sandbox ? " · Chế độ thử chỉ đăng Chỉ mình tôi." : ""));
      elements.caption.value = clip.caption;
      elements.privacy.replaceChildren(option("", "Chọn quyền riêng tư"));
      for (const value of response.creator.privacy_levels || []) elements.privacy.add(option(value, privacyLabels[value]));
      elements.privacy.value = "";
      for (const [name, key] of [["comments", "comment_disabled"], ["duet", "duet_disabled"], ["stitch", "stitch_disabled"]]) {
        elements[name].checked = false;
        elements[name].disabled = Boolean(response.creator[key]);
      }
      for (const name of ["commercial", "own-brand", "branded", "aigc"]) elements[name].checked = false;
      elements["direct-fields"].hidden = !direct;
      elements["draft-hint"].hidden = direct;
      elements.send.textContent = direct ? "Xác nhận đăng trực tiếp" : "Gửi bản nháp sang TikTok";
      elements.options.hidden = false;
      showMessage(elements.status, "");
    } catch (error) {
      if (current !== version) return;
      showMessage(elements.status, error.message);
      elements.retry.hidden = false;
    } finally {
      if (current === version) setWorking(false);
    }
  }

  async function send() {
    if (elements.send.disabled) return;
    const current = version;
    const mode = elements.mode.value;
    setWorking(true);
    try {
      const response = await api(path("send"), {
        ticket, mode, consent: elements.consent.checked, caption: elements.caption.value,
        privacy_level: elements.privacy.value, comments: elements.comments.checked, duet: elements.duet.checked,
        stitch: elements.stitch.checked, commercial: elements.commercial.checked, own_brand: elements["own-brand"].checked,
        branded: elements.branded.checked, aigc: elements.aigc.checked,
      });
      if (current !== version) return;
      ticket = "";
      elements.options.hidden = true;
      renderStatus(response, current);
    } catch (error) {
      if (current === version) showMessage(elements.status, error.message);
    } finally {
      if (current === version) setWorking(false);
    }
  }

  function renderStatus(record, current) {
    const state = record.status;
    showMessage(elements.status, [statusLabels[state] || "Chưa có trạng thái TikTok.", record.message].filter(Boolean).join(" "));
    elements.inbox.hidden = state !== "SEND_TO_USER_INBOX";
    elements["post-link"].hidden = !record.post_url;
    if (record.post_url) elements["post-link"].href = record.post_url;
    elements.progress.hidden = state !== "SENDING";
    if (state === "SENDING" && record.size) elements.progress.value = Math.min(100, 100 * record.uploaded_bytes / record.size);
    elements.retry.hidden = state !== "FAILED";
    elements.refresh.hidden = ["FAILED", "PUBLISH_COMPLETE", "SENDING"].includes(state);
    clearTimeout(timer);
    if (state && !["FAILED", "PUBLISH_COMPLETE", "CHECK_REQUIRED"].includes(state)) {
      const delay = state === "SEND_TO_USER_INBOX" ? 15000 : state === "SENDING" ? 1000 : 5500;
      timer = setTimeout(() => void checkStatus(current), delay);
    }
  }

  async function checkStatus(current) {
    if (!clip || current !== version) return;
    clearTimeout(timer);
    elements.refresh.disabled = true;
    try {
      const response = await api(path("status"), { mode: elements.mode.value });
      if (current === version) renderStatus(response, current);
    } catch (error) {
      if (current !== version) return;
      showMessage(elements.status, error.message);
      elements.refresh.hidden = false;
    } finally {
      if (current === version) elements.refresh.disabled = false;
    }
  }

  return { init, bindClip };
})();
