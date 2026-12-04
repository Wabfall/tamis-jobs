"use strict";

/* Shared navigation only. Business data stays in each page's API renderer. */
(function () {
  var paths = {
    sieve: '<circle cx="12" cy="12" r="8.5"/><path d="M5 9.5h14M3.8 13h16.4M5.2 16.5h13.6"/><circle cx="12" cy="19" r=".6" fill="currentColor"/>',
    briefcase: '<rect x="4" y="7" width="16" height="13" rx="3"/><path d="M8.5 7V5.5A1.5 1.5 0 0 1 10 4h4a1.5 1.5 0 0 1 1.5 1.5V7M4 12a21 21 0 0 0 16 0M10.5 13h3"/>',
    grid: '<rect x="4" y="4" width="6" height="6" rx="1.5"/><rect x="14" y="4" width="6" height="6" rx="1.5"/><rect x="4" y="14" width="6" height="6" rx="1.5"/><rect x="14" y="14" width="6" height="6" rx="1.5"/>',
    document: '<rect x="4" y="3.5" width="16" height="17" rx="3.5"/><path d="M4 8.5h16M9.5 8.5v12M13 12h3.5M13 16h2.5M7 6h.01"/>',
    calendar: '<rect x="5" y="6" width="14" height="14" rx="2.5"/><path d="M8 3.5v4M16 3.5v4M5 10.5h14M8.5 14h2M13.5 14h2M8.5 17h2M13.5 17h2"/>',
    bookmark: '<path d="M6.5 5a1.5 1.5 0 0 1 1.5-1.5h8A1.5 1.5 0 0 1 17.5 5v15l-5.5-3.5L6.5 20Z"/>',
    users: '<circle cx="9" cy="7.5" r="2.5"/><path d="M4.5 19v-1.5a4.5 4.5 0 0 1 9 0V19M15 5.2a2.5 2.5 0 0 1 0 4.8M16 13.2a4.4 4.4 0 0 1 3.5 4.3V19"/>',
    target: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="4.5"/><circle cx="12" cy="12" r="1"/>',
    sliders: '<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
    shield: '<path d="M12 3.5 19 6v5.5c0 4.2-3 7.4-7 9-4-1.6-7-4.8-7-9V6l7-2.5Z"/>',
    logout: '<path d="M14 4h4a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-4M10 16l-4-4 4-4M6 12h10"/>',
    download: '<path d="M12 4v11m-4-4 4 4 4-4M5 19h14"/>',
    updown: '<path d="m8 10 4-4 4 4M8 14l4 4 4-4"/>',
    mail: '<rect x="4" y="6" width="16" height="12" rx="2.5"/><path d="m4.5 7.5 7.5 5 7.5-5"/>',
    send: '<path d="m20 4-6.5 16-3.5-6-6-3.5L20 4ZM10 14 20 4"/>',
    panel: '<rect x="4" y="4" width="16" height="16" rx="3.5"/><path d="M10 4v16"/>',
    'chevron-right': '<path d="m10 7 5 5-5 5"/>',
    'arrow-right': '<path d="M5 12h14m-5-5 5 5-5 5"/>',
    close: '<path d="m6.5 6.5 11 11M6.5 17.5l11-11"/>',
    search: '<circle cx="10.8" cy="10.8" r="6"/><path d="m15.2 15.2 4 4"/>',
    clock: '<circle cx="12" cy="12" r="8"/><path d="M12 7.5V12l3 2"/>',
    check: '<path d="m5.5 12.5 4 4 9-9"/>',
    plus: '<path d="M12 5.5v13M5.5 12h13"/>',
    building: '<rect x="5.5" y="4" width="13" height="16" rx="2.5"/><path d="M9 8h1m4 0h1m-6 4h1m4 0h1M10 20v-4.5h4V20"/>',
    user: '<circle cx="12" cy="7.5" r="3"/><path d="M6 19v-1a6 6 0 0 1 12 0v1"/>',
    chart: '<path d="M4.5 4v16h15M9 16v-4m5 4V8m5 8V5"/>',
    sparkles: '<path d="m12 4 2.2 5.8L20 12l-5.8 2.2L12 20l-2.2-5.8L4 12l5.8-2.2L12 4ZM5 3v4M3 5h4m12 12v4m-2-2h4"/>',
    'message-circle': '<path d="M20 11.8a8 8 0 0 1-11.8 7L4 20l1.2-4.2A8 8 0 1 1 20 11.8Z"/>'
  };
  function icon(name) {
    return '<svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" focusable="false" aria-hidden="true">' + (paths[name] || paths.grid) + '</svg>';
  }
  // FR · EN in the account menu: the choice goes on the account, so
  // Telegram follows it too.
  function languageSwitch() {
    var names = window.I18N.languages || {};
    return '<div class="language-switch" role="group" aria-label="' + t("Interface language") + '">' +
      Object.keys(names).map(function (code) {
        var current = code === window.I18N.lang;
        return '<button type="button" lang="' + code + '" data-language="' + code + '" aria-pressed="' + current + '" title="' + names[code] + '">' + code.toUpperCase() + '</button>';
      }).join("") + '</div>';
  }
  // Auto, light or dark: stored in this browser, applied by i18n.js before
  // the page paints.
  function currentTheme() {
    try { return window.localStorage.getItem("tj-theme") || "auto"; } catch (e) { return "auto"; }
  }
  function themeSwitch() {
    var now = currentTheme();
    return '<div class="language-switch theme-switch" role="group" aria-label="' + t("Theme") + '">' +
      [["auto", t("theme|Auto")], ["light", t("theme|Light")], ["dark", t("theme|Dark")]].map(function (x) {
        return '<button type="button" data-theme-choice="' + x[0] + '" aria-pressed="' + (now === x[0]) + '">' + x[1] + "</button>";
      }).join("") + "</div>";
  }
  // The installable app (UX phase 4): the worker only serves a page when
  // the network is gone, so registering it changes nothing else.
  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/board/sw.js", { scope: "/board" }).catch(function () { /* the site works without it */ });
  }
  var sidebar = document.getElementById("app-sidebar");
  if (!sidebar) return;
  var page = document.body.getAttribute("data-page");
  var mode = new URLSearchParams(window.location.search).get("mode") === "etabli" ? "etabli" : "tri";
  var nav = [
    [t("Search"), [["offers", t("Offers"), "/board", "document"], ["etabli", t("My workbench"), "/board?mode=etabli", "bookmark"], ["prospection", t("Prospecting"), "/board/prospection", "users"]]],
    // Preparing a meeting lives in each offer's Prepare tab; the full
    // notebook stays at /board/opportunities, reached from there.
    [t("Settings"), [
      ["preferences", t("My expectations"), "/board/preferences", "sliders"]
    ]]
  ];
  // The account pages are reached from the account row, which then shows
  // where you are.
  var accountPage = page === "account" || page === "admin";
  sidebar.innerHTML = '<button class="icon-button menu-close" type="button" data-menu-close aria-label="' + t("Close the navigation") + '">' + icon("close") + '</button>' +
    '<a class="app-brand" href="/board">' + icon("sieve") + '<span>Tamis Jobs</span></a>' +
    '<nav aria-label="' + t("Job board views") + '">' + nav.map(function (section) {
      return '<div class="nav-section"><p class="nav-label">' + section[0] + '</p>' + section[1].map(function (link) {
        return '<a class="nav-item" data-nav="' + link[0] + '" href="' + link[2] + '">' + icon(link[3]) + '<span>' + link[1] + '</span></a>';
      }).join("") + '</div>';
    }).join("") + '</nav>' +
    '<div class="sidebar-account" role="group" aria-label="' + t("Account") + '">' +
    '<div class="account-menu" id="account-menu" role="menu" aria-label="' + t("Account") + '" hidden>' +
    '<div class="account-menu-head" role="none"><strong data-account-name>' + t("My space") + '</strong><small data-account-email></small>' +
    '<a class="budget-line" href="/board/account" data-budget hidden><span><span>' + t("Model this month") + '</span><span class="num" data-budget-figures></span></span>' +
    '<span class="budget-meter"><b data-budget-bar></b></span><small data-budget-near hidden>' + t("Almost reached: refining stops at 100 % until the 1st.") + '</small></a></div>' +
    '<a class="menu-item" role="menuitem" href="/board/account"' + (page === "account" ? ' aria-current="page"' : "") + '>' + icon("user") + t("My account") + '</a>' +
    '<a class="menu-item" role="menuitem" data-admin-link href="/board/admin" hidden' + (page === "admin" ? ' aria-current="page"' : "") + '>' + icon("shield") + t("Administration") + '</a>' +
    '<button class="menu-item" role="menuitem" type="button" data-install hidden>' + icon("download") + t("Install the app") + '</button>' +
    '<hr role="separator">' +
    '<div class="menu-row" role="none"><span>' + t("Language") + '</span>' + languageSwitch() + '</div>' +
    '<div class="menu-row" role="none"><span>' + t("Theme") + '</span>' + themeSwitch() + '</div>' +
    '<hr role="separator">' +
    // A plain form: the browser sends the Origin the CSRF check wants, and
    // follows the redirect to the sign-in page without any script.
    '<form class="sign-out" method="post" action="/board/logout"><button class="menu-item" role="menuitem" type="submit">' + icon("logout") + t("Sign out") + '</button></form>' +
    '</div>' +
    '<button class="account-row" type="button" data-account-toggle aria-haspopup="menu" aria-expanded="false" aria-controls="account-menu"' + (accountPage ? ' aria-current="page"' : "") + '>' +
    '<span class="sidebar-avatar" aria-hidden="true" data-account-initials>TJ</span>' +
    '<span class="account-text"><strong data-account-row-name>' + (page === "admin" ? t("Administration") : t("My account")) + '</strong><small data-account-row-email>' + t("Watch & applications") + '</small></span>' +
    icon("updown") + '</button>' +
    '</div>';
  sidebar.querySelectorAll("[data-language]").forEach(function (button) {
    button.addEventListener("click", function () {
      var code = button.getAttribute("data-language");
      if (code === window.I18N.lang) return;
      button.disabled = true;
      window.I18N.setLanguage(code).catch(function () { button.disabled = false; });
    });
  });

  sidebar.querySelectorAll("[data-theme-choice]").forEach(function (button) {
    button.addEventListener("click", function () {
      var choice = button.getAttribute("data-theme-choice");
      try { window.localStorage.setItem("tj-theme", choice); } catch (e) { /* this page only */ }
      if (choice === "auto") document.documentElement.removeAttribute("data-theme");
      else document.documentElement.setAttribute("data-theme", choice);
      sidebar.querySelectorAll("[data-theme-choice]").forEach(function (b) { b.setAttribute("aria-pressed", String(b === button)); });
    });
  });

  // The account menu: opens above its row, closes on Escape, on a click
  // elsewhere or when focus leaves it; arrows move between its entries.
  var accountToggle = sidebar.querySelector("[data-account-toggle]");
  var accountMenu = sidebar.querySelector("#account-menu");
  function menuEntries() {
    return Array.prototype.filter.call(accountMenu.querySelectorAll(".menu-item, .language-switch button"),
      function (node) { return !node.hidden && node.offsetParent !== null; });
  }
  function setAccountMenu(open, focusFirst) {
    accountMenu.hidden = !open;
    accountToggle.setAttribute("aria-expanded", String(open));
    if (open && focusFirst) { var entries = menuEntries(); if (entries[0]) entries[0].focus(); }
  }
  accountToggle.addEventListener("click", function () {
    setAccountMenu(accountMenu.hidden, false);
  });
  accountToggle.addEventListener("keydown", function (event) {
    if (event.key === "ArrowUp" || event.key === "ArrowDown") { event.preventDefault(); setAccountMenu(true, true); }
    if (event.key === "Escape" && !accountMenu.hidden) { event.preventDefault(); event.stopPropagation(); setAccountMenu(false); }
  });
  accountMenu.addEventListener("keydown", function (event) {
    var entries = menuEntries();
    var index = entries.indexOf(document.activeElement);
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setAccountMenu(false); accountToggle.focus(); }
    else if (event.key === "ArrowDown") { event.preventDefault(); entries[(index + 1) % entries.length].focus(); }
    else if (event.key === "ArrowUp") { event.preventDefault(); entries[(index - 1 + entries.length) % entries.length].focus(); }
  });
  document.addEventListener("click", function (event) {
    if (!accountMenu.hidden && !sidebar.querySelector(".sidebar-account").contains(event.target)) setAccountMenu(false);
  });
  sidebar.querySelector(".sidebar-account").addEventListener("focusout", function (event) {
    if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setAccountMenu(false);
  });

  // Chrome and Edge offer installing once the page qualifies: the offer
  // waits in the account menu instead of a banner over the page. Safari has
  // no such event; its Share › Add to Home Screen uses the same manifest.
  var install = sidebar.querySelector("[data-install]");
  var installPrompt = null;
  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    installPrompt = event;
    install.hidden = false;
  });
  install.addEventListener("click", function () {
    if (!installPrompt) return;
    installPrompt.prompt();
    installPrompt = null;
    install.hidden = true;
  });
  window.addEventListener("appinstalled", function () { install.hidden = true; });
  // Who is signed in. Filled with textContent: a display name is user data.
  function initials(name) {
    var parts = String(name || "").trim().split(/\s+/).filter(Boolean);
    return parts.slice(0, 2).map(function (part) { return part.charAt(0).toUpperCase(); }).join("") || "TJ";
  }
  var observing = false;
  function applyMe(me) {
      if (!me) return;
      // Elements of an extension stay hidden until the instance says it has
      // it, including those a page draws later (a company link in a card).
      var features = me.features || [];
      function markFeatures(root) {
        if (root.nodeType !== 1) return;
        var nodes = root.matches && root.matches("[data-feature]") ? [root] : [];
        root.querySelectorAll("[data-feature]").forEach(function (node) { nodes.push(node); });
        nodes.forEach(function (node) {
          if (features.indexOf(node.getAttribute("data-feature")) !== -1) node.setAttribute("data-feature-on", "");
        });
      }
      markFeatures(document.body);
      if (features.length && window.MutationObserver && !observing) {
        observing = true;
        new MutationObserver(function (changes) {
          changes.forEach(function (change) { change.addedNodes.forEach(markFeatures); });
        }).observe(document.body, { childList: true, subtree: true });
      }
      // The administration is in the account menu, for those who may see it.
      if (me.is_admin) sidebar.querySelector("[data-admin-link]").hidden = false;
      // The month's spending on the model, the reader's own: discreet, orange
      // from 80 % (the warning level), never someone else's.
      var b = me.budget;
      if (b && !b.exempt && b.budget_eur > 0) {
        var share = Math.min(100, Math.round(100 * b.spent_eur / b.budget_eur));
        var euros = function (n) { return window.I18N.number ? window.I18N.number(Math.round(n * 100) / 100) + " €" : n.toFixed(2) + " €"; };
        sidebar.querySelector("[data-budget-figures]").textContent = euros(b.spent_eur) + " / " + euros(b.budget_eur);
        sidebar.querySelector("[data-budget-bar]").style.width = share + "%";
        var line = sidebar.querySelector("[data-budget]");
        line.hidden = false;
        line.classList.toggle("near", b.level !== "ok");
        sidebar.querySelector("[data-budget-near]").hidden = b.level === "ok";
      } else {
        sidebar.querySelector("[data-budget]").hidden = true;
      }
      if (!me.display_name) return;
      sidebar.querySelector("[data-account-name]").textContent = me.display_name;
      sidebar.querySelector("[data-account-email]").textContent = me.email || "";
      if (page !== "admin") sidebar.querySelector("[data-account-row-name]").textContent = me.display_name;
      sidebar.querySelector("[data-account-row-email]").textContent = me.email || "";
      sidebar.querySelector("[data-account-initials]").textContent = initials(me.display_name);
  }
  // The last copy first: the account row, the Pro features and the budget
  // line are there from the first paint; the network's follows.
  if (window.TJCache) {
    window.TJCache.fetchJSON("me", "/board/api/me", applyMe, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .catch(function () { /* the placeholder stays: nothing to repair here */ });
  } else {
    fetch("/board/api/me", { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(applyMe)
      .catch(function () { /* the placeholder stays: nothing to repair here */ });
  }
  document.querySelectorAll("[data-icon]").forEach(function (node) { node.innerHTML = icon(node.getAttribute("data-icon")); });

  function setMode(nextMode) {
    mode = nextMode;
    var current = page === "offers" && mode === "etabli" ? "etabli" : page;
    sidebar.querySelectorAll("[data-nav]").forEach(function (link) {
      if (link.getAttribute("data-nav") === current) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    document.querySelectorAll("[data-tab-nav]").forEach(function (link) {
      if (link.getAttribute("data-tab-nav") === current) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    var crumb = document.querySelector(".breadcrumb strong");
    if (page === "offers" && crumb) crumb.textContent = mode === "etabli" ? t("My workbench") : t("Offers");
  }
  setMode(mode);
  window.JobboardShell = { setMode: setMode };

  // On a phone, the three daily places sit under the thumb; "More" opens
  // the drawer with the rest (settings, account).
  var current = page === "offers" && mode === "etabli" ? "etabli" : page;
  var tabbar = document.createElement("nav");
  tabbar.className = "tabbar";
  tabbar.setAttribute("aria-label", t("Main navigation"));
  tabbar.innerHTML = [["offers", t("Offers"), "/board", "document"], ["etabli", t("Workbench"), "/board?mode=etabli", "bookmark"],
                      ["prospection", t("Prospecting"), "/board/prospection", "users"]].map(function (x) {
    return '<a href="' + x[2] + '" data-tab-nav="' + x[0] + '"' + (current === x[0] ? ' aria-current="page"' : "") + ">" + icon(x[3]) + "<span>" + x[1] + "</span></a>";
  }).join("") + '<button type="button" data-menu-toggle aria-controls="app-sidebar" aria-expanded="false">' + icon("grid") + "<span>" + t("More") + "</span></button>";
  document.body.appendChild(tabbar);
  document.body.classList.add("has-tabbar");

  var toggles = document.querySelectorAll("[data-menu-toggle]");
  var closer = sidebar.querySelector("[data-menu-close]");
  var backdrop = document.createElement("button");
  backdrop.type = "button";
  backdrop.className = "menu-backdrop";
  backdrop.setAttribute("data-menu-backdrop", "");
  backdrop.setAttribute("aria-label", t("Close the navigation"));
  backdrop.tabIndex = -1;
  document.body.appendChild(backdrop);
  var previousFocus = null;
  function closeMenu(restoreFocus) {
    document.body.classList.remove("menu-open");
    setAccountMenu(false);
    toggles.forEach(function (toggle) { toggle.setAttribute("aria-expanded", "false"); });
    if (restoreFocus && previousFocus) previousFocus.focus();
  }
  toggles.forEach(function (toggle) {
    toggle.addEventListener("click", function () {
      if (document.body.classList.contains("menu-open")) { closeMenu(true); return; }
      previousFocus = toggle;
      document.body.classList.add("menu-open");
      toggles.forEach(function (button) { button.setAttribute("aria-expanded", "true"); });
      closer.focus();
    });
  });
  closer.addEventListener("click", function () { closeMenu(true); });
  backdrop.addEventListener("click", function () { closeMenu(true); });
  sidebar.querySelectorAll("a").forEach(function (link) { link.addEventListener("click", function () { closeMenu(false); }); });
  document.addEventListener("keydown", function (event) {
    if (!document.body.classList.contains("menu-open")) return;
    if (event.key === "Escape") { event.preventDefault(); closeMenu(true); }
    if (event.key === "Tab") {
      // Only what can be reached: the account menu's entries while it is shut are not.
      var links = Array.prototype.filter.call(sidebar.querySelectorAll("button, a[href]"),
        function (node) { return node.offsetParent !== null; });
      var first = links[0], last = links[links.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  });
  window.matchMedia("(min-width: 1001px)").addEventListener("change", function (event) { if (event.matches) closeMenu(false); });
})();
