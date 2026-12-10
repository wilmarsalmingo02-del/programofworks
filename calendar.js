const monthLabel = document.querySelector("#calendar-month");
const calendarDays = document.querySelector("#calendar-days");
const calendarAgenda = document.querySelector("#calendar-agenda");
const calendarStatus = document.querySelector("#data-status");
let submissions = [];
let calendarRequestInProgress = false;
let hasLoadedCalendar = false;
const now = new Date();
let visibleMonth = new Date(now.getFullYear(), now.getMonth(), 1);

function dateKey(date) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function createCalendarEvent(submission, compact) {
  const item = document.createElement(compact ? "div" : "li");
  item.className = compact ? "calendar-event" : "calendar-agenda-item";

  if (!compact) {
    const date = document.createElement("time");
    date.className = "calendar-agenda-date";
    date.dateTime = submission.date;
    date.textContent = EventApp.formatDate(submission.date);
    item.append(date);
  }

  const details = document.createElement("span");
  details.className = "calendar-event-details";
  const name = document.createElement("strong");
  name.className = "calendar-event-name";
  name.textContent = submission.name;
  const department = document.createElement("small");
  department.textContent = `${submission.department} · ${submission.type}`;
  details.append(name, department);
  item.append(details);
  return item;
}

function renderCalendar() {
  const year = visibleMonth.getFullYear();
  const month = visibleMonth.getMonth();
  const monthKey = `${year}-${String(month + 1).padStart(2, "0")}`;
  const monthEvents = submissions.filter((submission) => submission.date.startsWith(monthKey));
  const eventsByDate = new Map();
  monthEvents.forEach((submission) => {
    if (!eventsByDate.has(submission.date)) eventsByDate.set(submission.date, []);
    eventsByDate.get(submission.date).push(submission);
  });

  monthLabel.textContent = visibleMonth.toLocaleDateString(undefined, {
    month: "long",
    year: "numeric"
  });
  calendarDays.replaceChildren();

  const firstDayOffset = (new Date(year, month, 1).getDay() + 6) % 7;
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const cellCount = Math.ceil((firstDayOffset + daysInMonth) / 7) * 7;
  const todayKey = dateKey(new Date());

  for (let index = 0; index < cellCount; index += 1) {
    const date = new Date(year, month, index - firstDayOffset + 1);
    const key = dateKey(date);
    const events = eventsByDate.get(key) || [];
    const cell = document.createElement("article");
    cell.className = "calendar-day";
    if (date.getMonth() !== month) cell.classList.add("is-outside-month");
    if (key === todayKey) cell.classList.add("is-today");
    cell.setAttribute(
      "aria-label",
      `${date.toLocaleDateString(undefined, { dateStyle: "full" })}, ${events.length} approved items`
    );

    const dateLabel = document.createElement("time");
    dateLabel.className = "calendar-day-number";
    dateLabel.dateTime = key;
    dateLabel.textContent = String(date.getDate());
    cell.append(dateLabel);
    events.slice(0, 2).forEach((submission) => {
      cell.append(createCalendarEvent(submission, true));
    });
    if (events.length > 2) {
      const more = document.createElement("span");
      more.className = "calendar-more";
      more.textContent = `+${events.length - 2} more`;
      cell.append(more);
    }
    calendarDays.append(cell);
  }

  calendarAgenda.replaceChildren();
  if (monthEvents.length === 0) {
    const empty = document.createElement("li");
    empty.className = "calendar-empty";
    empty.textContent = "No approved programs or events this month.";
    calendarAgenda.append(empty);
    return;
  }
  monthEvents.forEach((submission) => {
    calendarAgenda.append(createCalendarEvent(submission, false));
  });
}

document.querySelector("#previous-month").addEventListener("click", () => {
  visibleMonth = new Date(visibleMonth.getFullYear(), visibleMonth.getMonth() - 1, 1);
  renderCalendar();
});

document.querySelector("#next-month").addEventListener("click", () => {
  visibleMonth = new Date(visibleMonth.getFullYear(), visibleMonth.getMonth() + 1, 1);
  renderCalendar();
});

async function loadCalendar() {
  if (calendarRequestInProgress) return;
  calendarRequestInProgress = true;
  try {
    const result = await EventApp.request("/api/calendar");
    if (!Array.isArray(result.submissions)) {
      throw new Error("The server returned an invalid calendar.");
    }
    const updatedSubmissions = result.submissions.filter((submission) =>
      submission &&
      typeof submission.date === "string" &&
      /^\d{4}-\d{2}-\d{2}$/.test(submission.date) &&
      typeof submission.name === "string" &&
      typeof submission.department === "string"
    );
    const changed = !hasLoadedCalendar ||
      JSON.stringify(updatedSubmissions) !== JSON.stringify(submissions);
    submissions = updatedSubmissions;
    hasLoadedCalendar = true;
    if (changed) renderCalendar();
    calendarStatus.textContent = "";
  } catch (error) {
    calendarStatus.textContent = `Could not load the calendar: ${error.message}`;
  } finally {
    calendarRequestInProgress = false;
  }
}

loadCalendar();
window.setInterval(loadCalendar, 5000);
