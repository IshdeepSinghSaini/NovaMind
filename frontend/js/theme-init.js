/*
 * theme-init.js - Runs FIRST, in the <head> of every page, before anything is drawn.
 * If the person has chosen a theme with the theme button, put it on the page right away so the screen
 * never flashes the wrong colours. The choice is kept in a small cookie ("novamind_theme": light or dark).
 * It holds no personal data and is not used for login. With no choice, the computer's setting decides.
 */
(function () {
  var match = document.cookie.match(/(?:^|; )novamind_theme=(light|dark)/);
  if (match) document.documentElement.setAttribute("data-theme", match[1]);
})();
