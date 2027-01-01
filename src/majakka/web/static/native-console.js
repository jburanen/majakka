// On the way to a console in the web interface of its host: native_console.html. The page of Majakka
// that opened this window asks when to go on after a sign-in, as nothing here can see that: dashboard.js.
const { then, name, where } = document.body.dataset;
const open = document.getElementById("console-open");
const signIn = document.getElementById("console-sign-in");
const from = window.opener;
window.opener = null; // the web interface of the host gets no hold of Majakka's page

const goSignIn = () => {
  from?.postMessage({ console: "sign-in", name, where, open: open.href }, location.origin);
  location.replace(signIn.href);
};
signIn?.addEventListener("click", (e) => {
  if (!from) return; // a tab of its own: the user opens the console again
  e.preventDefault();
  goSignIn();
});
if (then === "open") location.replace(open.href);
else if (then === "sign-in" && from) goSignIn();
