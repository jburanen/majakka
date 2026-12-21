// The page to edit a Links panel: add, move and remove links. See icons.js for their icons.
(() => {
  const rows = document.getElementById("link-rows");
  const list = document.getElementById("icon-list");
  const add = () => {
    rows.append(document.getElementById("link-row").content.cloneNode(true));
    rows.lastElementChild.querySelector("input").focus();
  };
  // majakka.js runs after this file.
  document.addEventListener("DOMContentLoaded", () => window.majakka.sortable(rows, "[data-move-link]"));
  document.getElementById("add-link").addEventListener("click", add);
  rows.addEventListener("click", (e) => {
    const row = e.target.closest(".link-row");
    if (!e.target.closest("[data-remove]")) return;
    const next = row.nextElementSibling ?? row.previousElementSibling;
    if (row.contains(list)) rows.after(list);
    row.remove();
    if (next) next.querySelector("input").focus();
    else add();
  });
})();
