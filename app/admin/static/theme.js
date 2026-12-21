// Let the browser paint the form and data even on a stalled stylesheet request.
const theme = document.getElementById("admin-theme");
function applyTheme() {
    theme.media = "all";
}
theme.addEventListener("load", applyTheme, { once: true });
if (theme.sheet) applyTheme();
