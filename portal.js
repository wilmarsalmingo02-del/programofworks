const dataStatus = document.querySelector("#data-status");
const calendarLink = document.querySelector("#calendar-link");
EventApp.showFlash(dataStatus);
EventApp.bindLogout(dataStatus);

EventApp.session()
  .then((user) => {
    if (!user) {
      window.location.replace("index.html");
      return;
    }

    const isAdmin = user.role === "admin";
    document.querySelector("#admin-review-link").hidden = !isAdmin;
    document.querySelector("#reviewed-link").hidden = !isAdmin;
    document.querySelector("#department-status-link").hidden = isAdmin;
    document.querySelector("#add-program-link").hidden = isAdmin;
    if (calendarLink) calendarLink.hidden = false;
  })
  .catch((error) => {
    dataStatus.textContent = `Unable to check your sign-in: ${error.message}`;
  });
