const pendingList = document.querySelector("#pending-list");
const approvedList = document.querySelector("#approved-list");
const declinedList = document.querySelector("#declined-list");
const departmentStatus = document.querySelector("#department-status");
let editFieldId = 0;

EventApp.bindLogout(departmentStatus);

document.querySelectorAll(".department-status-tabs .status-heading-button").forEach((button) => {
  button.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const tabs = Array.from(document.querySelectorAll(".department-status-tabs .status-heading-button"));
    const currentIndex = tabs.indexOf(button);
    let nextIndex = currentIndex;
    if (event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % tabs.length;
    if (event.key === "Home") nextIndex = 0;
    if (event.key === "End") nextIndex = tabs.length - 1;
    tabs[nextIndex].focus();
    tabs[nextIndex].click();
  });

  button.addEventListener("click", () => {
    document.querySelectorAll(".department-status-tabs .status-heading-button").forEach((otherButton) => {
      otherButton.setAttribute("aria-selected", "false");
      otherButton.classList.remove("is-active");
    });
    document.querySelectorAll(".department-status-grid > .status-section").forEach((section) => {
      section.classList.remove("is-selected");
    });

    button.setAttribute("aria-selected", "true");
    button.classList.add("is-active");
    document.querySelectorAll(".department-status-tabs .status-heading-button").forEach((tab) => {
      tab.tabIndex = tab === button ? 0 : -1;
    });
    const list = document.getElementById(button.dataset.statusSection);
    const section = list ? list.closest(".status-section") : null;
    document.querySelectorAll(".department-status-grid > .status-section").forEach((otherSection) => {
      otherSection.hidden = otherSection !== section;
      otherSection.classList.remove("is-selected");
    });
    if (section) section.classList.add("is-selected");
  });
});

function createField(labelText, control) {
  const wrapper = document.createElement("div");
  const label = document.createElement("label");
  const id = `edit-field-${editFieldId++}`;
  label.htmlFor = id;
  label.textContent = labelText;
  control.id = id;
  wrapper.append(label, control);
  return wrapper;
}

function formatFileSize(size) {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function createEditForm(submission) {
  const form = document.createElement("form");
  form.className = "entry-edit-form";

  const typeSelect = document.createElement("select");
  typeSelect.name = "type";
  typeSelect.required = true;
  const types = ["Program", "Meeting", "Benchmarking"];
  const hasLegacyType = !types.includes(submission.type);
  if (hasLegacyType) {
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Select a type";
    placeholder.disabled = true;
    placeholder.selected = true;
    typeSelect.append(placeholder);
  }
  types.forEach((type) => {
    const option = document.createElement("option");
    option.value = type;
    option.textContent = type;
    option.selected = !hasLegacyType && submission.type === type;
    typeSelect.append(option);
  });

  const nameInput = document.createElement("input");
  nameInput.name = "name";
  nameInput.type = "text";
  nameInput.maxLength = 200;
  nameInput.value = submission.name;
  nameInput.required = true;

  const dateInput = document.createElement("input");
  dateInput.name = "date";
  dateInput.type = "date";
  dateInput.value = submission.date;
  dateInput.required = true;

  const attachmentInput = document.createElement("input");
  attachmentInput.name = "attachments";
  attachmentInput.type = "file";
  attachmentInput.multiple = true;
  attachmentInput.accept =
    ".pdf,.doc,.docx,.jpg,.jpeg,.png,application/pdf,application/msword," +
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document,image/jpeg,image/png";
  const attachmentField = createField("Add attachments (optional)", attachmentInput);
  const attachmentHint = document.createElement("p");
  attachmentHint.className = "correction-attachment-hint";
  attachmentHint.textContent =
    "Remove existing attachments instantly, or add replacement files in batches.";
  const attachmentList = document.createElement("ul");
  attachmentList.className = "correction-attachment-list";
  attachmentList.setAttribute("aria-label", "New attachments");
  attachmentList.setAttribute("aria-live", "polite");
  const noAttachmentsMessage = document.createElement("p");
  noAttachmentsMessage.className = "correction-attachment-empty";
  noAttachmentsMessage.textContent = "No new files added.";
  attachmentField.append(attachmentHint, noAttachmentsMessage, attachmentList);
  let selectedFiles = [];
  let isSaving = false;

  const existingAttachmentField = document.createElement("div");
  existingAttachmentField.className = "existing-attachment-field";
  const existingLabel = document.createElement("strong");
  existingLabel.textContent = "Existing attachments";
  const existingList = document.createElement("ul");
  existingList.className = "correction-existing-attachment-list";
  existingList.setAttribute("aria-live", "polite");
  existingAttachmentField.append(existingLabel, existingList);

  function renderExistingAttachments() {
    existingList.replaceChildren();
    const availableAttachments = submission.attachments || [];
    if (availableAttachments.length === 0) {
      const empty = document.createElement("li");
      empty.className = "correction-attachment-empty";
      empty.textContent = "All existing attachments removed.";
      existingList.append(empty);
      return;
    }
    availableAttachments.forEach((attachment) => {
      const item = document.createElement("li");
      item.className = "correction-attachment-item";
      const name = document.createElement("span");
      name.className = "correction-attachment-name";
      name.textContent = `${attachment.name} (${formatFileSize(Number(attachment.size))})`;
      const removeButton = document.createElement("button");
      removeButton.className = "correction-attachment-remove";
      removeButton.type = "button";
      removeButton.textContent = "Remove";
      removeButton.setAttribute("aria-label", `Remove existing file ${attachment.name}`);
      removeButton.disabled = isSaving;
      removeButton.addEventListener("click", async () => {
        if (isSaving) return;
        const attachmentIndex = (submission.attachments || []).findIndex(
          (item) => Number(item.id) === Number(attachment.id)
        );
        if (attachmentIndex === -1) return;
        const [removedAttachment] = submission.attachments.splice(attachmentIndex, 1);
        renderExistingAttachments();
        removeButton.disabled = true;
        departmentStatus.textContent = `Removing ${attachment.name}...`;
        try {
          await EventApp.request(`/api/attachments/${Number(attachment.id)}`, {
            method: "DELETE"
          });
          departmentStatus.textContent = `${attachment.name} was removed.`;
        } catch (error) {
          departmentStatus.textContent = error.message;
          if (
            !submission.attachments.some(
              (item) => Number(item.id) === Number(removedAttachment.id)
            )
          ) {
            submission.attachments.splice(attachmentIndex, 0, removedAttachment);
          }
          renderExistingAttachments();
        }
      });
      item.append(name, removeButton);
      existingList.append(item);
    });
  }
  renderExistingAttachments();

  function renderSelectedFiles() {
    attachmentList.replaceChildren();
    noAttachmentsMessage.hidden = selectedFiles.length > 0;
    selectedFiles.forEach((file, index) => {
      const item = document.createElement("li");
      item.className = "correction-attachment-item";
      const name = document.createElement("span");
      name.className = "correction-attachment-name";
      name.textContent = `${file.name} (${formatFileSize(file.size)})`;
      const removeButton = document.createElement("button");
      removeButton.className = "correction-attachment-remove";
      removeButton.type = "button";
      removeButton.textContent = "Remove";
      removeButton.setAttribute("aria-label", `Remove ${file.name}`);
      removeButton.disabled = isSaving;
      removeButton.addEventListener("click", () => {
        selectedFiles.splice(index, 1);
        renderSelectedFiles();
      });
      item.append(name, removeButton);
      attachmentList.append(item);
    });
    attachmentInput.disabled = isSaving;
  }

  attachmentInput.addEventListener("change", () => {
    selectedFiles.push(...Array.from(attachmentInput.files || []));
    attachmentInput.value = "";
    renderSelectedFiles();
  });

  const saveButton = document.createElement("button");
  saveButton.className = "save-comment";
  saveButton.type = "submit";
  saveButton.textContent = "Resubmit for review";

  form.append(
    createField("Program", typeSelect),
    createField("Name", nameInput),
    createField("Date", dateInput),
    existingAttachmentField,
    attachmentField,
    saveButton
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    saveButton.disabled = true;
    departmentStatus.textContent = "";
    const values = new FormData(form);
    values.delete("attachments");
    selectedFiles.forEach((file) => {
      values.append("attachments", file, file.name);
    });
    isSaving = true;
    renderSelectedFiles();
    try {
      await EventApp.request(`/api/submissions/${submission.id}/correction`, {
        method: "POST",
        body: values
      });
      selectedFiles = [];
      renderSelectedFiles();
      departmentStatus.textContent = "Correction saved and sent back to the admin review queue.";
      await loadDepartmentSubmissions();
    } catch (error) {
      departmentStatus.textContent = error.message;
      saveButton.disabled = false;
    } finally {
      isSaving = false;
      renderSelectedFiles();
      renderExistingAttachments();
    }
  });
  return form;
}

function createSubmissionCard(submission) {
  const item = document.createElement("li");
  item.className = "entry";
  const kind = document.createElement("span");
  kind.className = "entry-kind";
  kind.textContent = submission.type;

  const details = document.createElement("div");
  const name = document.createElement("div");
  name.className = "entry-name";
  name.textContent = submission.name;
  const date = document.createElement("div");
  date.className = "entry-department";
  date.textContent = `Date: ${EventApp.formatDate(submission.date)}`;
  const status = document.createElement("span");
  status.className = "status-badge";
  if (submission.status === "Approved") status.classList.add("approved");
  if (submission.status === "Declined") status.classList.add("declined");
  status.textContent = submission.status;
  details.append(name, date, status);
  item.append(kind, details);
  const attachments = EventApp.createAttachmentLinks(submission.attachments);
  if (attachments) item.append(attachments);

  if (submission.comment) {
    const comment = document.createElement("div");
    comment.className = "review-comment";
    comment.textContent = `Admin feedback: ${submission.comment}`;
    item.append(comment);
  }
  if (submission.status === "Declined") {
    const editButton = document.createElement("button");
    editButton.className = "secondary-button";
    editButton.type = "button";
    editButton.textContent = "Edit and correct";
    editButton.setAttribute("aria-expanded", "false");
    item.append(editButton);
    editButton.addEventListener("click", () => {
      const existingForm = item.querySelector(".entry-edit-form");
      if (existingForm) {
        existingForm.remove();
        editButton.setAttribute("aria-expanded", "false");
        return;
      }
      item.append(createEditForm(submission));
      editButton.setAttribute("aria-expanded", "true");
    });
  }
  return item;
}

function renderDepartmentList(list, submissions, emptyMessage) {
  list.replaceChildren();
  if (submissions.length === 0) {
    const empty = document.createElement("li");
    empty.className = "entry-department";
    empty.textContent = emptyMessage;
    list.append(empty);
    return;
  }
  submissions.forEach((submission) => {
    list.append(createSubmissionCard(submission));
  });
}

async function loadDepartmentSubmissions() {
  const result = await EventApp.request("/api/submissions");
  const pending = result.submissions.filter((submission) => submission.status === "Pending");
  const approved = result.submissions.filter((submission) => submission.status === "Approved");
  const declined = result.submissions.filter((submission) => submission.status === "Declined");
  renderDepartmentList(pendingList, pending, "No pending submissions.");
  renderDepartmentList(approvedList, approved, "No approved submissions.");
  renderDepartmentList(declinedList, declined, "No declined submissions.");
  document.querySelector("#pending-tab-count").textContent = String(pending.length);
  document.querySelector("#approved-tab-count").textContent = String(approved.length);
  document.querySelector("#declined-tab-count").textContent = String(declined.length);
}

EventApp.requireRole("department")
  .then((user) => {
    if (!user) return;
    document.querySelector("#current-department").textContent = user.department;
    loadDepartmentSubmissions();
    window.setInterval(() => {
      if (document.querySelector(".entry-edit-form")) return;
      loadDepartmentSubmissions();
    }, 5000);
  })
  .catch((error) => {
    departmentStatus.textContent = `Could not load department submissions: ${error.message}`;
  });
