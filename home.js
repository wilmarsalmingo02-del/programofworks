const signInStatus = document.querySelector("#sign-in-status");
const createStatus = document.querySelector("#create-status");
const forgotStatus = document.querySelector("#forgot-status");
const resetStatus = document.querySelector("#reset-status");
const adminEmailStatus = document.querySelector("#admin-email-status");
const adminProgramStatus = document.querySelector("#admin-program-status");
const dataStatus = document.querySelector("#data-status");
const passwordInput = document.querySelector("#password");
const toggleButton = document.querySelector(".toggle-password");
const card = document.querySelector(".card");
const portalShell = document.querySelector("#portal-shell");
const programForm = document.querySelector("#program-form");
const programAttachmentsInput = document.querySelector("#program-attachments");
const selectedAttachmentsList = document.querySelector("#selected-attachments");
const noAttachmentsMessage = document.querySelector("#attachments-empty");
let resetToken = "";
let selectedProgramFiles = [];
let programSubmissionInProgress = false;

function formatSelectedFileSize(size) {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function renderSelectedAttachments() {
  selectedAttachmentsList.replaceChildren();
  noAttachmentsMessage.hidden = selectedProgramFiles.length > 0;
  selectedAttachmentsList.hidden = selectedProgramFiles.length === 0;
  selectedProgramFiles.forEach((file, index) => {
    const item = document.createElement("li");
    item.className = "selected-attachment";
    const name = document.createElement("span");
    name.className = "selected-attachment-name";
    name.textContent = `${file.name} (${formatSelectedFileSize(file.size)})`;
    const removeButton = document.createElement("button");
    removeButton.className = "remove-attachment";
    removeButton.type = "button";
    removeButton.textContent = "Remove";
    removeButton.setAttribute("aria-label", `Remove ${file.name}`);
    removeButton.disabled = programSubmissionInProgress;
    removeButton.addEventListener("click", () => {
      selectedProgramFiles.splice(index, 1);
      renderSelectedAttachments();
    });
    item.append(name, removeButton);
    selectedAttachmentsList.append(item);
  });
  programAttachmentsInput.disabled = programSubmissionInProgress;
}

programAttachmentsInput.addEventListener("change", () => {
  selectedProgramFiles.push(...Array.from(programAttachmentsInput.files || []));
  programAttachmentsInput.value = "";
  renderSelectedAttachments();
});

function showView(viewId, animate = false) {
  const activeView = document.getElementById(viewId);
  const shouldAnimate =
    animate || viewId === "sign-in-view" || viewId === "create-view";
  document.querySelectorAll(".view").forEach((view) => {
    view.classList.remove("view-enter");
    view.hidden = view.id !== viewId;
  });
  card.classList.toggle("dashboard-open", viewId === "dashboard-view");
  portalShell.classList.toggle("dashboard-mode", viewId === "dashboard-view");
  portalShell.hidden = false;
  if (shouldAnimate && viewId !== "dashboard-view" && activeView) {
    requestAnimationFrame(() => {
      if (!activeView.hidden) activeView.classList.add("view-enter");
    });
  }
}

document.querySelectorAll("[data-view]").forEach((control) => {
  control.addEventListener("click", (event) => {
    event.preventDefault();
    showView(control.dataset.view, true);
  });
});

toggleButton.addEventListener("click", () => {
  const showingPassword = passwordInput.type === "password";
  passwordInput.type = showingPassword ? "text" : "password";
  toggleButton.textContent = showingPassword ? "Hide" : "Show";
  toggleButton.setAttribute("aria-pressed", String(showingPassword));
});

function showDashboard(user) {
  if (user.role === "admin") {
    window.location.replace("review.html");
    return;
  }

  const isAdmin = user.role === "admin";
  document.querySelector("#current-department").textContent = user.department || "Administrator";
  document.querySelector("#admin-review-link").hidden = !isAdmin;
  document.querySelector("#reviewed-link").hidden = !isAdmin;
  document.querySelector("#department-status-link").hidden = isAdmin;
  document.querySelector("#calendar-link").hidden = false;
  document.querySelector("#add-program-home-link").hidden = false;
  document.querySelector("#program-form").hidden = isAdmin;
  document.querySelector("#admin-dashboard").hidden = !isAdmin;
  document.querySelector("#admin-email").value = isAdmin ? user.email || "" : "";
  document.querySelector("#logout-button").hidden = false;
  document.querySelector("#logout-button").disabled = false;
  showView("dashboard-view");
  if (isAdmin) loadAdminDepartments();
}

async function loadAdminDepartments() {
  const departmentSelect = document.querySelector("#admin-program-department");
  try {
    const result = await EventApp.request("/api/admin/departments");
    departmentSelect.replaceChildren();
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Select a department";
    placeholder.disabled = true;
    placeholder.selected = true;
    departmentSelect.append(placeholder);
    result.departments.forEach((department) => {
      const option = document.createElement("option");
      option.value = department;
      option.textContent = department;
      departmentSelect.append(option);
    });
  } catch (error) {
    adminProgramStatus.textContent = `Could not load departments: ${error.message}`;
    adminProgramStatus.classList.add("error");
  }
}

document.querySelector("#sign-in-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const values = new FormData(form);
  signInStatus.textContent = "";
  signInStatus.classList.remove("error");
  submitButton.disabled = true;
  try {
    const result = await EventApp.request("/api/login", {
      method: "POST",
      body: JSON.stringify({
        username: values.get("username"),
        password: values.get("password")
      })
    });
    form.reset();
    showDashboard(result.user);
  } catch (error) {
    signInStatus.textContent = error.message;
    signInStatus.classList.add("error");
  } finally {
    submitButton.disabled = false;
  }
});

document.querySelector("#create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const values = new FormData(form);
  createStatus.textContent = "";
  createStatus.classList.remove("error");
  signInStatus.textContent = "";
  signInStatus.classList.remove("error");
  submitButton.disabled = true;
  try {
    const result = await EventApp.request("/api/signup", {
      method: "POST",
      body: JSON.stringify({
        username: values.get("username"),
        department: values.get("department"),
        email: values.get("email"),
        password: values.get("password")
      })
    });
    document.querySelector("#username").value = values.get("username");
    form.reset();
    signInStatus.textContent = result.notification_sent
      ? result.message
      : `${result.message} ${result.notification_warning}`;
    signInStatus.classList.toggle("error", !result.notification_sent);
    showView("sign-in-view");
    document.querySelector("#password").focus();
  } catch (error) {
    createStatus.textContent = error.message;
    createStatus.classList.add("error");
  } finally {
    submitButton.disabled = false;
  }
});

document.querySelector("#forgot-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const values = new FormData(form);
  forgotStatus.textContent = "";
  forgotStatus.classList.remove("error");
  submitButton.disabled = true;
  try {
    const result = await EventApp.request("/api/password-reset/request", {
      method: "POST",
      body: JSON.stringify({ email: values.get("email") })
    });
    forgotStatus.textContent = result.message;
  } catch (error) {
    forgotStatus.textContent = error.message;
    forgotStatus.classList.add("error");
  } finally {
    submitButton.disabled = false;
  }
});

document.querySelector("#reset-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const values = new FormData(form);
  resetStatus.textContent = "";
  resetStatus.classList.remove("error");
  if (values.get("password") !== values.get("confirm-password")) {
    resetStatus.textContent = "The passwords do not match.";
    resetStatus.classList.add("error");
    return;
  }

  submitButton.disabled = true;
  try {
    const result = await EventApp.request("/api/password-reset/confirm", {
      method: "POST",
      body: JSON.stringify({ token: resetToken, password: values.get("password") })
    });
    resetToken = "";
    form.reset();
    signInStatus.textContent = result.notification_warning
      ? `${result.message} ${result.notification_warning}`
      : result.message;
    signInStatus.classList.toggle("error", Boolean(result.notification_warning));
    history.replaceState(null, "", location.pathname + location.search);
    showView("sign-in-view");
    document.querySelector("#password").focus();
  } catch (error) {
    resetStatus.textContent = error.message;
    resetStatus.classList.add("error");
  } finally {
    submitButton.disabled = false;
  }
});

document.querySelector("#admin-email-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const email = new FormData(form).get("email");
  adminEmailStatus.textContent = "";
  adminEmailStatus.classList.remove("error");
  submitButton.disabled = true;
  try {
    const result = await EventApp.request("/api/admin/email", {
      method: "POST",
      body: JSON.stringify({ email })
    });
    adminEmailStatus.textContent = result.message;
  } catch (error) {
    adminEmailStatus.textContent = error.message;
    adminEmailStatus.classList.add("error");
  } finally {
    submitButton.disabled = false;
  }
});

document.querySelector("#admin-program-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const values = new FormData(form);
  adminProgramStatus.textContent = "";
  adminProgramStatus.classList.remove("error");
  submitButton.disabled = true;
  try {
    const result = await EventApp.request("/api/submissions", {
      method: "POST",
      body: JSON.stringify({
        department: values.get("department"),
        type: values.get("type"),
        name: values.get("name"),
        date: values.get("date")
      })
    });
    form.reset();
    adminProgramStatus.textContent =
      `${result.submission.type} submitted for ${result.submission.department} and added to the pending review queue.`;
  } catch (error) {
    adminProgramStatus.textContent = error.message;
    adminProgramStatus.classList.add("error");
  } finally {
    submitButton.disabled = false;
  }
});

programForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const values = new FormData(form);
  values.delete("attachments");
  selectedProgramFiles.forEach((file) => {
    values.append("attachments", file, file.name);
  });
  dataStatus.textContent = "";
  submitButton.disabled = true;
  programSubmissionInProgress = true;
  renderSelectedAttachments();
  try {
    const result = await EventApp.request("/api/submissions", {
      method: "POST",
      body: values
    });
    selectedProgramFiles = [];
    renderSelectedAttachments();
    sessionStorage.setItem(
      "portal-message",
      result.notification_warning
        ? `Submission saved. ${result.notification_warning}`
        : "Submission saved and the Admin has been notified."
    );
    window.location.assign("submissions.html");
  } catch (error) {
    dataStatus.textContent = error.message;
  } finally {
    programSubmissionInProgress = false;
    renderSelectedAttachments();
    submitButton.disabled = false;
  }
});

document.querySelector("#logout-button").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await EventApp.request("/api/logout", { method: "POST", body: "{}" });
    showView("sign-in-view");
    signInStatus.textContent = "You have been signed out.";
    document.querySelector("#logout-button").hidden = true;
  } catch (error) {
    dataStatus.textContent = error.message;
    button.disabled = false;
  }
});

EventApp.showFlash(dataStatus);
const resetHash = location.hash.match(/^#reset=([^&]+)$/);
if (resetHash) {
  resetToken = resetHash[1];
  history.replaceState(null, "", location.pathname + location.search);
  showView("reset-view");
} else if (location.hash === "#dashboard") {
  EventApp.session()
    .then((user) => {
      if (user) showDashboard(user);
      else showView("sign-in-view");
    })
    .catch((error) => {
      signInStatus.textContent = `Unable to check your sign-in: ${error.message}`;
      showView("sign-in-view");
    });
} else {
  showView("sign-in-view");
}
