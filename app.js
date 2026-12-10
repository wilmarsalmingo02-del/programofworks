const pageType = document.body.dataset.page;
const dataStatus = document.querySelector("#data-status");
const reviewList = document.querySelector("#review-list");
const approvedList = document.querySelector("#approved-list");
const returnPanel = document.querySelector("#return-panel");
const returnForm = document.querySelector("#return-form");
const returnProgramSelect = document.querySelector("#return-submission");
const returnStatus = document.querySelector("#return-status");
const approvedTab = document.querySelector("#approved-tab");
const returnTab = document.querySelector("#return-tab");
let currentSubmissions = [];

EventApp.bindLogout(dataStatus);

function getApprovedSubmissions(submissions) {
  if (!Array.isArray(submissions)) return [];
  return submissions.filter((submission) =>
    submission &&
    submission.status === "Approved" &&
    typeof submission.id === "number"
  );
}

function activateReviewedTab(tab) {
  const isReturnTab = tab === returnTab;
  if (!tab || (isReturnTab && tab.disabled)) return;

  approvedTab.classList.toggle("is-active", !isReturnTab);
  approvedTab.setAttribute("aria-selected", String(!isReturnTab));
  approvedTab.tabIndex = isReturnTab ? -1 : 0;
  returnTab.classList.toggle("is-active", isReturnTab);
  returnTab.setAttribute("aria-selected", String(isReturnTab));
  returnTab.tabIndex = isReturnTab ? 0 : -1;
  document.querySelector("#approved-section").hidden = isReturnTab;
  returnPanel.hidden = !isReturnTab;
}

if (approvedTab && returnTab) {
  [approvedTab, returnTab].forEach((tab) => {
    tab.addEventListener("click", () => activateReviewedTab(tab));
    tab.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      const nextTab = tab === approvedTab ? returnTab : approvedTab;
      if (nextTab.disabled) return;
      nextTab.focus();
      activateReviewedTab(nextTab);
    });
  });
}

function createSubmissionCard(submission, allowReview) {
  const item = document.createElement("li");
  item.className = "entry";

  const kind = document.createElement("span");
  kind.className = "entry-kind";
  kind.textContent = submission.type;

  const details = document.createElement("div");
  const name = document.createElement("div");
  name.className = "entry-name";
  name.textContent = submission.name;
  const department = document.createElement("div");
  department.className = "entry-department";
  department.textContent = `Department: ${submission.department}`;
  const date = document.createElement("div");
  date.className = "entry-department";
  date.textContent = `Date: ${EventApp.formatDate(submission.date)}`;
  const statusBadge = document.createElement("span");
  statusBadge.className = "status-badge";
  if (submission.status === "Approved") statusBadge.classList.add("approved");
  if (submission.status === "Declined") statusBadge.classList.add("declined");
  statusBadge.textContent = submission.status;
  details.append(name, department, date, statusBadge);
  item.append(kind, details);
  const attachments = EventApp.createAttachmentLinks(submission.attachments);
  if (attachments) item.append(attachments);

  if (allowReview) {
    item.append(createReviewControls(submission));
  } else if (submission.comment) {
    const comment = document.createElement("div");
    comment.className = "review-comment";
    comment.textContent = `Admin comment: ${submission.comment}`;
    item.append(comment);
  }
  return item;
}

function createReviewControls(submission) {
  const review = document.createElement("div");
  review.className = "entry-review";
  const actions = document.createElement("div");
  actions.className = "review-actions";
  const message = document.createElement("p");
  message.className = "review-message";
  message.setAttribute("role", "status");

  let decision = "";
  const approveButton = document.createElement("button");
  approveButton.type = "button";
  approveButton.className = "approve-button";
  approveButton.textContent = "Approve";
  const declineButton = document.createElement("button");
  declineButton.type = "button";
  declineButton.className = "decline-button";
  declineButton.textContent = "Decline";

  function chooseDecision(value) {
    decision = value;
    approveButton.classList.toggle("is-selected", value === "Approved");
    approveButton.setAttribute("aria-pressed", String(value === "Approved"));
    declineButton.classList.toggle("is-selected", value === "Declined");
    declineButton.setAttribute("aria-pressed", String(value === "Declined"));
  }

  approveButton.setAttribute("aria-pressed", "false");
  declineButton.setAttribute("aria-pressed", "false");
  approveButton.addEventListener("click", () => chooseDecision("Approved"));
  declineButton.addEventListener("click", () => chooseDecision("Declined"));

  const commentField = document.createElement("div");
  const commentLabel = document.createElement("label");
  commentLabel.textContent = "Comment";
  const commentInput = document.createElement("textarea");
  commentInput.maxLength = 2000;
  commentInput.placeholder = "Enter approval or decline comments";
  commentInput.defaultValue = submission.comment || "";
  commentInput.value = commentInput.defaultValue;
  commentField.append(commentLabel, commentInput);

  const saveButton = document.createElement("button");
  saveButton.type = "button";
  saveButton.className = "save-comment";
  saveButton.textContent = "Save";
  saveButton.addEventListener("click", async () => {
    if (!decision) {
      message.textContent = "Choose Approve or Decline before saving.";
      return;
    }

    saveButton.disabled = true;
    message.textContent = "";
    try {
      const result = await EventApp.request(`/api/submissions/${submission.id}/review`, {
        method: "POST",
        body: JSON.stringify({ status: decision, comment: commentInput.value })
      });
      await loadSubmissions();
      const decisionMessage = decision === "Declined"
        ? `${submission.name} was declined and returned to ${submission.department} for correction.`
        : `${submission.name} was approved.`;
      dataStatus.textContent = result.notification_warning
        ? `${decisionMessage} ${result.notification_warning}`
        : decisionMessage;
    } catch (error) {
      message.textContent = error.message;
      saveButton.disabled = false;
    }
  });

  actions.append(approveButton, declineButton);
  review.append(actions, commentField, saveButton, message);
  return review;
}

function updateReturnOptions(submissions) {
  if (!returnPanel) return;
  const approved = getApprovedSubmissions(submissions);
  const selectedId = returnProgramSelect.value;
  returnProgramSelect.replaceChildren();
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "Select an Approved program of works";
  placeholder.disabled = true;
  placeholder.selected = true;
  returnProgramSelect.append(placeholder);
  approved.forEach((submission) => {
    const option = document.createElement("option");
    option.value = String(submission.id);
    option.textContent =
      `${submission.type} — ${submission.name} (${submission.department}, ${EventApp.formatDate(submission.date)})`;
    returnProgramSelect.append(option);
  });
  if (approved.some((submission) => String(submission.id) === selectedId)) {
    returnProgramSelect.value = selectedId;
  }
  document.querySelector("#approved-count").textContent = String(approved.length);
  document.querySelector("#return-count").textContent = String(approved.length);
  returnTab.disabled = approved.length === 0;
  returnTab.setAttribute("aria-disabled", String(approved.length === 0));
  returnProgramSelect.disabled = approved.length === 0;
  returnForm.querySelector('button[type="submit"]').disabled = approved.length === 0;
  if (approved.length === 0 && returnTab.getAttribute("aria-selected") === "true") {
    activateReviewedTab(approvedTab);
  }
}

if (returnForm) {
  returnForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submission = currentSubmissions.find(
      (item) => item.id === Number(returnProgramSelect.value) && item.status === "Approved"
    );
    if (!submission) {
      returnStatus.textContent = "Choose an approved program or event to return.";
      return;
    }

    const submitButton = returnForm.querySelector('button[type="submit"]');
    const comment = new FormData(returnForm).get("comment");
    submitButton.disabled = true;
    returnStatus.textContent = "";
    dataStatus.textContent = "";
    let response;
    try {
      response = await EventApp.request(`/api/submissions/${submission.id}/return`, {
        method: "POST",
        body: JSON.stringify({ comment })
      });
    } catch (error) {
      returnStatus.textContent = error.message;
      submitButton.disabled = false;
      return;
    }

    returnForm.reset();
    try {
      await loadSubmissions();
      const returnMessage = `${submission.name} was returned to ${submission.department} for correction.`;
      dataStatus.textContent = response.notification_warning
        ? `${returnMessage} ${response.notification_warning}`
        : returnMessage;
    } catch (error) {
      dataStatus.textContent =
        `${submission.name} was returned, but the list could not refresh: ${error.message}`;
    } finally {
      submitButton.disabled = returnTab.disabled;
    }
  });
}

function renderList(list, entries, allowReview, emptyMessage) {
  if (!list) return;
  list.replaceChildren();
  if (entries.length === 0) {
    const empty = document.createElement("li");
    empty.className = "entry-department";
    empty.textContent = emptyMessage;
    list.append(empty);
    return;
  }
  entries.forEach((submission) => {
    list.append(createSubmissionCard(submission, allowReview));
  });
}

async function loadSubmissions() {
  const result = await EventApp.request("/api/submissions");
  const submissions = result.submissions;
  currentSubmissions = submissions;
  if (pageType === "review") {
    const pending = submissions.filter((submission) => submission.status === "Pending");
    document.querySelector("#pending-count").textContent = `${pending.length} pending`;
    renderList(reviewList, pending, true, "No pending programs or events from any department.");
  } else {
    const approved = getApprovedSubmissions(submissions);
    currentSubmissions = approved;
    updateReturnOptions(approved);
    renderList(
      approvedList,
      approved,
      false,
      "No approved programs or events yet."
    );
  }
}

async function refreshSubmissions() {
  if (
    pageType === "review" &&
    (
      reviewList.querySelector(".approve-button.is-selected, .decline-button.is-selected") ||
      Array.from(reviewList.querySelectorAll(".entry-review textarea")).some(
        (commentInput) =>
          commentInput === document.activeElement ||
          commentInput.value !== commentInput.defaultValue
      )
    )
  ) return;

  try {
    await loadSubmissions();
    if (dataStatus.textContent.startsWith("Could not load submissions:")) {
      dataStatus.textContent = "";
    }
  } catch (error) {
    dataStatus.textContent = `Could not load submissions: ${error.message}`;
  }
}

EventApp.requireRole("admin")
  .then((user) => {
    if (!user) return;
    refreshSubmissions();
    if (pageType === "review" || pageType === "reviewed") {
      window.setInterval(refreshSubmissions, 5000);
    }
  })
  .catch((error) => {
    dataStatus.textContent = `Could not load submissions: ${error.message}`;
  });
