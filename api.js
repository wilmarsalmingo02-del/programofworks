(function () {
  class ApiError extends Error {
    constructor(message, status) {
      super(message);
      this.name = "ApiError";
      this.status = status;
    }
  }

  async function request(path, options) {
    const settings = options || {};
    const headers = new Headers(settings.headers || {});
    if (settings.body !== undefined && !(settings.body instanceof FormData)) {
      headers.set("Content-Type", "application/json");
    }

    const response = await fetch(path, {
      ...settings,
      headers,
      credentials: "same-origin"
    });
    let payload = {};
    try {
      payload = await response.json();
    } catch (error) {
      if (response.ok) {
        throw new Error("The server returned an invalid response.");
      }
    }

    if (!response.ok) {
      throw new ApiError(payload.error || `Request failed (${response.status}).`, response.status);
    }
    return payload;
  }

  async function session() {
    try {
      const result = await request("/api/session");
      return result.user;
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return null;
      throw error;
    }
  }

  function showFlash(element) {
    const message = sessionStorage.getItem("portal-message");
    if (!message) return;
    sessionStorage.removeItem("portal-message");
    if (element) element.textContent = message;
  }

  async function requireRole(role) {
    const user = await session();
    if (!user || (role && user.role !== role)) {
      if (user) {
        sessionStorage.setItem(
          "portal-message",
          role === "admin"
            ? "Only the admin account can review or view all departments' decisions."
            : "This page is only available to department accounts."
        );
      }
      window.location.replace("index.html");
      return null;
    }
    return user;
  }

  function bindLogout(statusElement) {
    const button = document.querySelector("#logout-button");
    if (!button) return;
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await request("/api/logout", { method: "POST", body: "{}" });
        sessionStorage.setItem("portal-message", "You have been signed out.");
        window.location.replace("index.html");
      } catch (error) {
        if (statusElement) statusElement.textContent = error.message;
        button.disabled = false;
      }
    });
  }

  function formatDate(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    const [year, month, day] = value.split("-").map(Number);
    return new Date(year, month - 1, day).toLocaleDateString();
  }

  function formatFileSize(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function createAttachmentLinks(attachments) {
    if (!Array.isArray(attachments) || attachments.length === 0) return null;
    const container = document.createElement("div");
    container.className = "entry-attachments";
    const header = document.createElement("div");
    header.className = "attachments-heading";
    const label = document.createElement("strong");
    label.textContent = "Attachments";
    const count = document.createElement("span");
    count.textContent = `${attachments.length} ${attachments.length === 1 ? "file" : "files"}`;
    header.append(label, count);
    const list = document.createElement("div");
    list.className = "attachment-grid";
    attachments.forEach((attachment) => {
      const id = Number(attachment.id);
      const size = Number(attachment.size);
      if (
        !Number.isSafeInteger(id) ||
        id < 1 ||
        !Number.isFinite(size) ||
        size < 0 ||
        typeof attachment.name !== "string"
      ) return;
      const item = document.createElement("article");
      item.className = "attachment-card";
      const extension = attachment.name.includes(".")
        ? attachment.name.split(".").pop().toUpperCase()
        : "FILE";
      const mimeType = typeof attachment.mime_type === "string" ? attachment.mime_type : "";
      const url = `/api/attachments/${id}`;
      const extensionLower = extension.toLowerCase();
      const previewable = mimeType === "application/pdf" ||
        mimeType === "image/jpeg" ||
        mimeType === "image/png" ||
        extensionLower === "pdf" ||
        extensionLower === "jpg" ||
        extensionLower === "jpeg" ||
        extensionLower === "png";

      const preview = document.createElement("button");
      preview.type = "button";
      preview.className = "attachment-preview";
      preview.setAttribute("aria-label", `Preview ${attachment.name}`);
      if (mimeType === "image/jpeg" || mimeType === "image/png") {
        const image = document.createElement("img");
        image.src = url;
        image.alt = "";
        image.loading = "lazy";
        preview.append(image);
      } else {
        const icon = document.createElement("span");
        icon.className = "attachment-file-icon";
        icon.textContent = extension === "PDF" ? "PDF" : extension.slice(0, 4);
        preview.append(icon);
      }

      const details = document.createElement("div");
      details.className = "attachment-details";
      const name = document.createElement("strong");
      name.className = "attachment-name";
      name.textContent = attachment.name;
      name.title = attachment.name;
      const meta = document.createElement("span");
      meta.className = "attachment-meta";
      meta.textContent = `${extension} · ${formatFileSize(size)}`;
      details.append(name, meta);

      const actions = document.createElement("div");
      actions.className = "attachment-actions";
      const previewButton = document.createElement("button");
      previewButton.type = "button";
      previewButton.className = "attachment-open";
      previewButton.textContent = previewable ? "Preview" : "Open";
      previewButton.addEventListener("click", () => openAttachmentPreview(attachment, url));
      const download = document.createElement("a");
      download.className = "attachment-download";
      download.href = `${url}?download=1`;
      download.textContent = "Download";
      actions.append(previewButton, download);
      item.append(preview, details, actions);
      preview.addEventListener("click", () => openAttachmentPreview(attachment, url));
      list.append(item);
    });
    if (list.childElementCount === 0) return null;
    container.append(header, list);
    return container;
  }

  function openAttachmentPreview(attachment, url) {
    let dialog = document.querySelector("#attachment-preview-dialog");
    if (!dialog) {
      dialog = document.createElement("dialog");
      dialog.id = "attachment-preview-dialog";
      dialog.className = "attachment-preview-dialog";
      dialog.innerHTML = `
        <div class="attachment-dialog-header">
          <div>
            <strong id="attachment-dialog-name"></strong>
            <span id="attachment-dialog-meta"></span>
          </div>
          <button type="button" class="attachment-dialog-close" aria-label="Close preview">Close</button>
        </div>
        <div class="attachment-dialog-content"></div>
        <div class="attachment-dialog-actions">
          <a class="attachment-dialog-open" target="_blank" rel="noopener">Open in new tab</a>
          <a class="attachment-dialog-download">Download</a>
        </div>`;
      document.body.append(dialog);
      dialog.querySelector(".attachment-dialog-close").addEventListener("click", () => dialog.close());
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog) dialog.close();
      });
    }

    const mimeType = typeof attachment.mime_type === "string" ? attachment.mime_type : "";
    const extension = attachment.name.includes(".")
      ? attachment.name.split(".").pop().toLowerCase()
      : "";
    const name = dialog.querySelector("#attachment-dialog-name");
    const meta = dialog.querySelector("#attachment-dialog-meta");
    const content = dialog.querySelector(".attachment-dialog-content");
    name.textContent = attachment.name;
    meta.textContent = formatFileSize(Number(attachment.size));
    content.replaceChildren();

    if (
      mimeType === "image/jpeg" ||
      mimeType === "image/png" ||
      extension === "jpg" ||
      extension === "jpeg" ||
      extension === "png"
    ) {
      const image = document.createElement("img");
      image.src = url;
      image.alt = attachment.name;
      content.append(image);
    } else if (mimeType === "application/pdf" || extension === "pdf") {
      const frame = document.createElement("iframe");
      frame.src = url;
      frame.title = `Preview of ${attachment.name}`;
      content.append(frame);
    } else {
      const fallback = document.createElement("div");
      fallback.className = "attachment-preview-fallback";
      fallback.innerHTML = "<strong>In-browser preview unavailable</strong><span>Open or download this file to review it.</span>";
      content.append(fallback);
    }

    const open = dialog.querySelector(".attachment-dialog-open");
    open.href = url;
    const download = dialog.querySelector(".attachment-dialog-download");
    download.href = `${url}?download=1`;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else window.open(url, "_blank", "noopener");
  }

  window.EventApp = {
    request,
    session,
    requireRole,
    showFlash,
    bindLogout,
    formatDate,
    createAttachmentLinks
  };
})();
