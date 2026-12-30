// The drawers to edit a Links panel, and the dashboards: add, move and remove rows. See icons.js for their icons.
// drawer.js calls this for each drawer that it shows.
window.majakka.setUpLinks = () => {
  const rows = document.getElementById("link-rows");
  if (!rows) return;
  const form = rows.closest("form");
  const list = form.querySelector(".icon-list");
  form.extra = () => JSON.stringify([...rows.querySelectorAll("input[name]")].map((el) => el.value.trim()));
  const add = () => {
    rows.append(document.getElementById("link-row").content.cloneNode(true));
    rows.lastElementChild.querySelector("input:not([type=hidden])").focus();
  };
  window.majakka.sortable(rows, "[data-move-link]");
  document.getElementById("add-link").addEventListener("click", add);
  rows.addEventListener("click", (e) => {
    const row = e.target.closest(".link-row");
    if (!e.target.closest("[data-remove]")) return;
    const next = row.nextElementSibling ?? row.previousElementSibling;
    if (list && row.contains(list)) rows.after(list);
    row.remove();
    if (next) next.querySelector("input:not([type=hidden])").focus();
    else add();
  });
};
