(function () {
  "use strict";

  // Light / dark theme toggle
  var THEME_STORAGE_KEY = "youros-site-theme";
  var themeButtons = Array.prototype.slice.call(document.querySelectorAll("[data-theme-toggle]"));

  function hasSavedTheme() {
    try {
      var saved = localStorage.getItem(THEME_STORAGE_KEY);
      return saved === "light" || saved === "dark";
    } catch (_) {
      return false;
    }
  }

  function getInitialTheme() {
    var attr = document.documentElement.getAttribute("data-theme");
    if (attr === "light" || attr === "dark") return attr;
    try {
      var saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "light" || saved === "dark") return saved;
    } catch (_) {
      // Ignore storage access failures in private browsing
    }
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) {
      return "light";
    }
    return "dark";
  }

  function applyTheme(theme, persist) {
    var normalized = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", normalized);
    if (persist) {
      try {
        localStorage.setItem(THEME_STORAGE_KEY, normalized);
      } catch (_) {
        // Ignore storage write failures
      }
    }
    var metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) {
      metaTheme.setAttribute("content", normalized === "light" ? "#f8fafc" : "#131a2a");
    }
    var isLight = normalized === "light";
    Array.prototype.slice.call(document.querySelectorAll("source[data-light-media]")).forEach(function (srcEl) {
      srcEl.setAttribute("media", isLight ? "all" : "not all");
    });
    var label = isLight ? "Switch to dark mode" : "Switch to light mode";
    themeButtons.forEach(function (btn) {
      btn.setAttribute("aria-label", label);
      btn.setAttribute("aria-pressed", String(isLight));
    });
  }

  applyTheme(getInitialTheme(), false);

  themeButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var current = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
      document.documentElement.classList.add("is-theme-switching");
      applyTheme(current === "light" ? "dark" : "light", true);
      void document.documentElement.offsetHeight;
      document.documentElement.classList.remove("is-theme-switching");
    });
  });

  if (window.matchMedia) {
    var colorSchemeQuery = window.matchMedia("(prefers-color-scheme: light)");
    if (typeof colorSchemeQuery.addEventListener === "function") {
      colorSchemeQuery.addEventListener("change", function (e) {
        if (!hasSavedTheme()) {
          applyTheme(e.matches ? "light" : "dark", false);
        }
      });
    }
  }

  // Mobile navigation toggle
  var menuBtn = document.querySelector("[data-menu-toggle]");
  var mobileNav = document.querySelector("[data-mobile-nav]");
  if (menuBtn && mobileNav) {
    var siteHeader = menuBtn.closest(".site-header") || mobileNav.closest(".site-header");

    function closeMobileMenu(restoreFocus) {
      if (!mobileNav.classList.contains("is-open")) return;
      mobileNav.classList.remove("is-open");
      menuBtn.setAttribute("aria-expanded", "false");
      if (restoreFocus && typeof menuBtn.focus === "function") {
        menuBtn.focus();
      }
    }

    menuBtn.addEventListener("click", function () {
      var open = mobileNav.classList.toggle("is-open");
      menuBtn.setAttribute("aria-expanded", String(open));
    });

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && mobileNav.classList.contains("is-open")) {
        closeMobileMenu(true);
      }
    });

    document.addEventListener("click", function (e) {
      if (!mobileNav.classList.contains("is-open")) return;
      if (siteHeader && !siteHeader.contains(e.target)) {
        closeMobileMenu(false);
      } else if (!siteHeader && !mobileNav.contains(e.target) && !menuBtn.contains(e.target)) {
        closeMobileMenu(false);
      }
    });

    mobileNav.addEventListener("click", function (e) {
      if (e.target && typeof e.target.closest === "function" && e.target.closest("a")) {
        closeMobileMenu(false);
      }
    });

    if (window.matchMedia) {
      var desktopViewportQuery = window.matchMedia("(min-width: 901px)");
      if (typeof desktopViewportQuery.addEventListener === "function") {
        desktopViewportQuery.addEventListener("change", function (e) {
          if (e.matches) closeMobileMenu(false);
        });
      }
    }
  }

  // Platform detection for OS-aware install picker and homepage quick-start
  function detectVisitorPlatform() {
    try {
      if (window.location && window.location.search && typeof URLSearchParams === "function") {
        var params = new URLSearchParams(window.location.search);
        var override = (params.get("os") || "").trim().toLowerCase();
        if (override === "windows" || override === "linux" || override === "iphone" || override === "mac") {
          return override;
        }
      }
    } catch (_) {
      // Ignore URLSearchParams errors on older browsers
    }

    var nav = typeof navigator !== "undefined" && navigator ? navigator : {};
    var ua = typeof nav.userAgent === "string" ? nav.userAgent : "";
    var platform = typeof nav.platform === "string" ? nav.platform : "";
    var uaDataPlatform =
      nav.userAgentData && typeof nav.userAgentData.platform === "string"
        ? nav.userAgentData.platform
        : "";
    var maxTouchPoints = typeof nav.maxTouchPoints === "number" ? nav.maxTouchPoints : 0;

    // iOS and iPadOS (including iPadOS desktop mode reporting MacIntel with touch)
    if (
      /iPhone|iPad|iPod/i.test(ua) ||
      /iPhone|iPad|iPod/i.test(platform) ||
      uaDataPlatform === "iOS" ||
      (platform === "MacIntel" && maxTouchPoints > 1)
    ) {
      return "iphone";
    }

    // Windows
    if (uaDataPlatform === "Windows" || /Win/i.test(platform) || /Windows/i.test(ua)) {
      return "windows";
    }

    // Linux (exclude Android, whose platform and userAgent often contain Linux)
    var isAndroid = uaDataPlatform === "Android" || /Android/i.test(ua);
    if (!isAndroid && (uaDataPlatform === "Linux" || /Linux/i.test(platform) || /Linux/i.test(ua))) {
      return "linux";
    }

    return "mac";
  }

  function normalizeHashId(rawHash) {
    if (!rawHash) return "";
    var stripped = rawHash.charAt(0) === "#" ? rawHash.slice(1) : rawHash;
    try {
      return decodeURIComponent(stripped).trim();
    } catch (_) {
      return stripped.trim();
    }
  }

  function openAncestorDetails(el) {
    if (!el) return;
    if (el.tagName === "DETAILS") {
      el.open = true;
    }
    if (typeof el.closest === "function") {
      var closestDetails = el.closest("details");
      if (closestDetails) {
        closestDetails.open = true;
      }
    }
    if (el.nextElementSibling && el.nextElementSibling.tagName === "DETAILS") {
      el.nextElementSibling.open = true;
    }
    var cursor = el;
    while (cursor && cursor !== document.body) {
      if (cursor.tagName === "DETAILS") {
        cursor.open = true;
      }
      cursor = cursor.parentElement;
    }
  }

  function scrollIntoViewRespectingMotion(el, preferSmooth, block) {
    if (!el || typeof el.scrollIntoView !== "function") return;
    var prefersReducedMotion =
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var behavior = preferSmooth && !prefersReducedMotion ? "smooth" : "auto";
    try {
      el.scrollIntoView({
        behavior: behavior,
        inline: "nearest",
        block: block || "start"
      });
    } catch (_) {
      try {
        el.scrollIntoView();
      } catch (_2) {
        // Ignore scroll errors on unsupported browsers
      }
    }
  }

  function findInstallPickerElement() {
    var direct =
      document.querySelector("[data-install-picker][data-tabs]") ||
      document.querySelector(".install-platform-picker[data-tabs]");
    if (direct) return direct;
    var wrapper =
      document.querySelector("[data-install-picker]") ||
      document.querySelector(".install-platform-picker");
    if (wrapper) {
      var inner = wrapper.querySelector("[data-tabs]");
      if (inner) return inner;
    }
    return document.querySelector(".install-os-tabs[data-tabs]");
  }

  var INSTALL_HASH_TO_TAB = {
    "mac": "tab-mac",
    "mac-app": "tab-mac",
    "intel-mac": "tab-mac",
    "panel-mac": "tab-mac",
    "panel-mac-linux": "tab-mac",
    "#panel-mac-linux": "tab-mac",
    "tab-mac": "tab-mac",
    "windows": "tab-windows",
    "panel-windows": "tab-windows",
    "tab-windows": "tab-windows",
    "linux": "tab-linux",
    "panel-linux": "tab-linux",
    "tab-linux": "tab-linux",
    "iphone": "tab-iphone",
    "panel-iphone": "tab-iphone",
    "tab-iphone": "tab-iphone"
  };

  var INSTALL_TAB_TO_SLUG = {
    "tab-mac": "mac",
    "tab-windows": "windows",
    "tab-linux": "linux",
    "tab-iphone": "iphone"
  };

  var INSTALL_LEGACY_HASHES = {
    "first-steps": true,
    "requirements": true,
    "install-steps": true,
    "first-run": true,
    "daily-commands": true,
    "ai-capabilities": true
  };

  var TAB_HASH_ALIASES = {
    "chat-workspace": ["demo-tab-home"],
    "plans": ["demo-tab-specs"],
    "specs": ["demo-tab-specs"],
    "agents": ["demo-tab-agents"],
    "tasks": ["demo-tab-tasks"],
    "dashboard": ["demo-tab-dashboard"],
    "safety": ["demo-tab-safety"],
    "review-gate": ["demo-tab-safety", "tab-usage-safety"],
    "accounts": ["demo-tab-accounts"],
    "usage-plans": ["tab-usage-plans"],
    "usage-overview": ["tab-usage-overview"],
    "usage-history": ["tab-usage-history"],
    "usage-safety": ["tab-usage-safety"]
  };

  var installPickerEl = findInstallPickerElement();
  var installHasManualSelection = false;
  var tabGroups = [];
  var installGroup = null;

  // Accessible tab groups (app preview and OS install switcher)
  document.querySelectorAll("[data-tabs]").forEach(function (group) {
    var tabs = Array.prototype.slice.call(group.querySelectorAll('[role="tab"]'));
    var panels = Array.prototype.slice.call(group.querySelectorAll('[role="tabpanel"]'));
    var isInstallGroup = group === installPickerEl;

    function activate(tab, options) {
      var opts = options || {};
      var targetId = tab.getAttribute("aria-controls");
      tabs.forEach(function (t) {
        var selected = t === tab;
        t.setAttribute("aria-selected", String(selected));
        t.setAttribute("tabindex", selected ? "0" : "-1");
      });
      panels.forEach(function (p) {
        p.hidden = p.id !== targetId;
      });
      if (opts.scrollTab !== false && typeof tab.scrollIntoView === "function") {
        var prefersReducedMotion =
          window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        try {
          tab.scrollIntoView({
            behavior: prefersReducedMotion ? "auto" : "smooth",
            inline: "center",
            block: "nearest"
          });
        } catch (_) {
          // Ignore scrollIntoView option errors on older browsers
        }
      }
      if (isInstallGroup && opts.isUserAction) {
        installHasManualSelection = true;
        var slug = INSTALL_TAB_TO_SLUG[tab.id] || tab.getAttribute("data-platform");
        if (slug && window.history && typeof window.history.replaceState === "function") {
          try {
            window.history.replaceState(null, "", "#" + slug);
          } catch (_) {
            // Ignore replaceState errors in restricted origins
          }
        }
      }
    }

    tabs.forEach(function (tab, idx) {
      tab.addEventListener("click", function () {
        activate(tab, { scrollTab: true, isUserAction: true });
      });
      tab.addEventListener("keydown", function (e) {
        var nextIdx = null;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          activate(tabs[nextIdx], { scrollTab: true, isUserAction: true });
          tabs[nextIdx].focus();
        }
      });
    });

    var entry = { group: group, tabs: tabs, panels: panels, activate: activate };
    tabGroups.push(entry);
    if (isInstallGroup) {
      installGroup = entry;
    }
  });

  function findTabForPanel(entry, panelId) {
    for (var i = 0; i < entry.tabs.length; i += 1) {
      if (entry.tabs[i].getAttribute("aria-controls") === panelId) {
        return entry.tabs[i];
      }
    }
    return null;
  }

  function applyInstallHash(rawHash, options) {
    var hashId = normalizeHashId(rawHash);
    if (!hashId) return "none";
    var isInitial = Boolean(options && options.isInitial);

    if (INSTALL_HASH_TO_TAB[hashId] || INSTALL_HASH_TO_TAB["#" + hashId]) {
      var mappedTabId = INSTALL_HASH_TO_TAB[hashId] || INSTALL_HASH_TO_TAB["#" + hashId];
      var targetTab = document.getElementById(mappedTabId);
      if (targetTab && installGroup && installGroup.group.contains(targetTab)) {
        installGroup.activate(targetTab, { scrollTab: false, isUserAction: false });
      }
      if (hashId === "intel-mac" || hashId === "mac-app") {
        var anchorEl = document.getElementById(hashId);
        if (anchorEl) {
          openAncestorDetails(anchorEl);
          scrollIntoViewRespectingMotion(anchorEl, !isInitial, "start");
        }
      } else if (hashId.indexOf("panel-") === 0) {
        var panelEl =
          document.getElementById(hashId) ||
          (targetTab ? document.getElementById(targetTab.getAttribute("aria-controls")) : null);
        if (panelEl) {
          scrollIntoViewRespectingMotion(panelEl, !isInitial, "nearest");
        }
      } else if (!isInitial && installGroup) {
        scrollIntoViewRespectingMotion(installGroup.group, true, "nearest");
      }
      return "platform";
    }

    if (INSTALL_LEGACY_HASHES[hashId]) {
      var sectionEl = document.getElementById(hashId);
      if (sectionEl) {
        openAncestorDetails(sectionEl);
        scrollIntoViewRespectingMotion(sectionEl, !isInitial, "start");
      }
      return "legacy";
    }

    var genericEl = document.getElementById(hashId);
    if (genericEl) {
      var revealed = false;
      if (installGroup) {
        for (var i = 0; i < installGroup.panels.length; i += 1) {
          var panel = installGroup.panels[i];
          if (panel === genericEl || panel.contains(genericEl)) {
            var tab = findTabForPanel(installGroup, panel.id);
            if (tab) {
              revealed = panel.hidden;
              installGroup.activate(tab, { scrollTab: false, isUserAction: false });
            }
            break;
          }
        }
      }
      var wasClosedDetails = Boolean(
        genericEl.tagName === "DETAILS"
          ? !genericEl.open
          : (typeof genericEl.closest === "function" && genericEl.closest("details:not([open])")) ||
            (genericEl.nextElementSibling &&
              genericEl.nextElementSibling.tagName === "DETAILS" &&
              !genericEl.nextElementSibling.open)
      );
      openAncestorDetails(genericEl);
      if (revealed || wasClosedDetails || !isInitial) {
        scrollIntoViewRespectingMotion(genericEl, !isInitial, "start");
      }
      return "other";
    }

    return "none";
  }

  function centerTabInTabList(tab) {
    if (!tab || !tab.parentElement) return;
    var list = tab.parentElement;
    if (list.scrollWidth <= list.clientWidth) return;
    var targetLeft = tab.offsetLeft - (list.clientWidth - tab.offsetWidth) / 2;
    if (targetLeft < 0) targetLeft = 0;
    list.scrollLeft = targetLeft;
  }

  function applyTabGroupDeepLink(rawHash, options) {
    var hashId = normalizeHashId(rawHash);
    if (!hashId) return false;
    var isInitial = Boolean(options && options.isInitial);
    var lookupKey = hashId.toLowerCase();
    var aliasTabIds = TAB_HASH_ALIASES[lookupKey] || [];

    for (var i = 0; i < tabGroups.length; i += 1) {
      var entry = tabGroups[i];
      if (installGroup && entry === installGroup) continue;
      var matchedTab = null;
      for (var t = 0; t < entry.tabs.length; t += 1) {
        var tab = entry.tabs[t];
        if (
          tab.id === hashId ||
          (tab.id && tab.id.toLowerCase() === lookupKey) ||
          aliasTabIds.indexOf(tab.id) !== -1
        ) {
          matchedTab = tab;
          break;
        }
      }
      if (!matchedTab) {
        for (var p = 0; p < entry.panels.length; p += 1) {
          var panel = entry.panels[p];
          if (panel.id === hashId || (panel.id && panel.id.toLowerCase() === lookupKey)) {
            matchedTab = findTabForPanel(entry, panel.id);
            break;
          }
        }
      }
      if (matchedTab) {
        entry.activate(matchedTab, { scrollTab: false, isUserAction: false });
        centerTabInTabList(matchedTab);
        var showcase =
          (entry.group.closest && entry.group.closest(".showcase")) || entry.group;
        scrollIntoViewRespectingMotion(showcase, !isInitial, "start");
        return true;
      }
    }
    return false;
  }

  if (installGroup) {
    var initialInstallOutcome = applyInstallHash(window.location.hash, { isInitial: true });
    if (initialInstallOutcome === "none" && !installHasManualSelection) {
      var detectedPlatform = detectVisitorPlatform();
      var detectedTab = document.getElementById("tab-" + detectedPlatform);
      if (detectedTab && installGroup.group.contains(detectedTab)) {
        installGroup.activate(detectedTab, { scrollTab: false, isUserAction: false });
      } else {
        var fallbackMacTab = document.getElementById("tab-mac");
        if (fallbackMacTab && installGroup.group.contains(fallbackMacTab)) {
          installGroup.activate(fallbackMacTab, { scrollTab: false, isUserAction: false });
        }
      }
    }
  }

  applyTabGroupDeepLink(window.location.hash, { isInitial: true });

  window.addEventListener("hashchange", function () {
    if (installGroup) {
      applyInstallHash(window.location.hash, { isInitial: false });
    }
    applyTabGroupDeepLink(window.location.hash, { isInitial: false });
  });

  // Tap-to-zoom full-screen screenshot viewer (desktop + mobile)
  function initImageLightbox() {
    var zoomTriggers = document.querySelectorAll("[data-zoom-src]");
    if (zoomTriggers.length === 0) return;

    var lightbox = document.createElement("div");
    lightbox.className = "image-lightbox";
    lightbox.setAttribute("role", "dialog");
    lightbox.setAttribute("aria-modal", "true");
    lightbox.setAttribute("aria-label", "Enlarged screenshot");
    lightbox.hidden = true;
    lightbox.innerHTML =
      '<div class="image-lightbox-bar">' +
      '<span class="image-lightbox-tip">Pinch or scroll to inspect</span>' +
      '<button type="button" class="image-lightbox-close" aria-label="Close zoomed screenshot">Close</button>' +
      "</div>" +
      '<div class="image-lightbox-stage"><img alt=""></div>';
    document.body.appendChild(lightbox);

    var lightboxImg = lightbox.querySelector("img");
    var lightboxStage = lightbox.querySelector(".image-lightbox-stage");
    var lightboxClose = lightbox.querySelector(".image-lightbox-close");
    var lastTrigger = null;

    function getZoomImageInfo(btn) {
      var isLight = document.documentElement.getAttribute("data-theme") === "light";
      var lightAttrSrc = btn.getAttribute("data-zoom-light-src");
      var darkAttrSrc = btn.getAttribute("data-zoom-src");
      var lightImg = btn.querySelector("img.shot-light, .shot-light img");
      var darkImg = btn.querySelector("img.shot-dark, .shot-dark img");
      var fallbackImg = btn.querySelector("img");
      var pickedImg = (isLight ? lightImg || darkImg : darkImg || lightImg) || fallbackImg;
      var src = isLight
        ? lightAttrSrc ||
          (lightImg && (lightImg.getAttribute("src") || lightImg.currentSrc)) ||
          darkAttrSrc ||
          (pickedImg && (pickedImg.currentSrc || pickedImg.src))
        : darkAttrSrc ||
          (darkImg && (darkImg.getAttribute("src") || darkImg.currentSrc)) ||
          (pickedImg && (pickedImg.currentSrc || pickedImg.src));
      return {
        src: src,
        alt: (pickedImg && pickedImg.alt) || "Enlarged screenshot"
      };
    }

    function getFocusableControls() {
      var candidates = Array.prototype.slice.call(
        lightbox.querySelectorAll(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )
      );
      return candidates.filter(function (el) {
        if (el.hidden || el.closest("[hidden]")) return false;
        var cs = window.getComputedStyle(el);
        return cs.display !== "none" && cs.visibility !== "hidden";
      });
    }

    function closeLightbox() {
      if (lightbox.hidden) return;
      lightbox.hidden = true;
      document.body.style.overflow = "";
      if (lastTrigger && typeof lastTrigger.focus === "function") {
        lastTrigger.focus();
      }
      lastTrigger = null;
    }

    Array.prototype.slice.call(zoomTriggers).forEach(function (btn) {
      btn.addEventListener("click", function () {
        var info = getZoomImageInfo(btn);
        if (!info.src) return;
        lightboxImg.src = info.src;
        lightboxImg.alt = info.alt;
        lightbox.hidden = false;
        lightboxStage.scrollLeft = 0;
        lightboxStage.scrollTop = 0;
        document.body.style.overflow = "hidden";
        lastTrigger = btn;
        lightboxClose.focus();
      });
    });

    lightboxClose.addEventListener("click", closeLightbox);
    lightbox.addEventListener("click", function (e) {
      if (e.target === lightbox || e.target === lightboxStage) {
        closeLightbox();
      }
    });

    document.addEventListener("keydown", function (e) {
      if (lightbox.hidden) return;
      if (e.key === "Escape") {
        e.preventDefault();
        closeLightbox();
        return;
      }
      if (e.key === "Tab") {
        var focusables = getFocusableControls();
        if (focusables.length === 0) {
          e.preventDefault();
          return;
        }
        var first = focusables[0];
        var last = focusables[focusables.length - 1];
        if (e.shiftKey) {
          if (document.activeElement === first || !lightbox.contains(document.activeElement)) {
            e.preventDefault();
            last.focus();
          }
        } else {
          if (document.activeElement === last || !lightbox.contains(document.activeElement)) {
            e.preventDefault();
            first.focus();
          }
        }
      }
    });
  }

  initImageLightbox();

  // Homepage quick-start OS switcher (macOS/Linux vs Windows PowerShell)
  var visitorPlatform = detectVisitorPlatform();
  document.querySelectorAll("[data-os-switch]").forEach(function (box) {
    var buttons = Array.prototype.slice.call(box.querySelectorAll("[data-os-btn]"));
    var panels = Array.prototype.slice.call(box.querySelectorAll("[data-os-panel]"));
    var copyBtn = box.querySelector("[data-os-copy]");

    function activateOsSwitch(btn) {
      var key = btn.getAttribute("data-os-btn");
      var target = btn.getAttribute("data-os-target");
      buttons.forEach(function (b) {
        var active = b === btn;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-pressed", String(active));
      });
      panels.forEach(function (p) {
        p.hidden = p.getAttribute("data-os-panel") !== key;
      });
      if (copyBtn && target) {
        copyBtn.setAttribute("data-copy-target", target);
      }
    }

    buttons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        activateOsSwitch(btn);
      });
    });

    if (visitorPlatform === "windows") {
      var winBtn = box.querySelector('[data-os-btn="windows"]');
      if (winBtn) {
        activateOsSwitch(winBtn);
      }
    }
  });

  // Copy buttons for terminal commands
  var copyButtons = Array.prototype.slice.call(document.querySelectorAll("[data-copy-target]"));
  var copyLiveRegion = null;
  if (copyButtons.length > 0) {
    copyLiveRegion = document.createElement("div");
    copyLiveRegion.className = "sr-only";
    copyLiveRegion.setAttribute("aria-live", "polite");
    copyLiveRegion.setAttribute("aria-atomic", "true");
    document.body.appendChild(copyLiveRegion);
    var liveStyles = window.getComputedStyle(copyLiveRegion);
    if (liveStyles.overflow !== "hidden" && liveStyles.position !== "absolute") {
      copyLiveRegion.style.position = "absolute";
      copyLiveRegion.style.width = "1px";
      copyLiveRegion.style.height = "1px";
      copyLiveRegion.style.padding = "0";
      copyLiveRegion.style.margin = "-1px";
      copyLiveRegion.style.overflow = "hidden";
      copyLiveRegion.style.clip = "rect(0, 0, 0, 0)";
      copyLiveRegion.style.whiteSpace = "nowrap";
      copyLiveRegion.style.border = "0";
    }
  }

  function announceCopySuccess() {
    if (!copyLiveRegion) return;
    copyLiveRegion.textContent = "";
    window.setTimeout(function () {
      if (copyLiveRegion) {
        copyLiveRegion.textContent = "Copied to clipboard";
      }
    }, 20);
  }

  copyButtons.forEach(function (btn) {
    var defaultLabel = btn.textContent.trim();
    btn.addEventListener("click", function () {
      var selector = btn.getAttribute("data-copy-target");
      var el = selector ? document.querySelector(selector) : null;
      if (!el) return;
      var text = el.textContent.trim();

      function markCopied() {
        if (btn._copyTimer) {
          window.clearTimeout(btn._copyTimer);
        }
        btn.textContent = "Copied";
        btn.classList.add("is-copied");
        announceCopySuccess();
        btn._copyTimer = window.setTimeout(function () {
          btn.textContent = defaultLabel;
          btn.classList.remove("is-copied");
          btn._copyTimer = null;
        }, 1800);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(markCopied).catch(function () {
          fallbackCopy(text, markCopied);
        });
      } else {
        fallbackCopy(text, markCopied);
      }
    });
  });

  function fallbackCopy(text, done) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    if (typeof ta.setSelectionRange === "function") {
      ta.setSelectionRange(0, 999999);
    }
    var ok = false;
    try {
      ok = Boolean(document.execCommand("copy"));
    } catch (_) {
      // Ignore clipboard failures in restricted environments
      ok = false;
    }
    document.body.removeChild(ta);
    if (ok) {
      done();
    }
  }

  // Interactive 5-tab iPhone Companion Demo
  function createPinnedTabSvg(pinKey) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("width", "18");
    svg.setAttribute("height", "18");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");

    if (pinKey === "usage") {
      [["18", "20", "18", "10"], ["12", "20", "12", "4"], ["6", "20", "6", "14"]].forEach(function (coords) {
        var line = document.createElementNS(ns, "line");
        line.setAttribute("x1", coords[0]);
        line.setAttribute("y1", coords[1]);
        line.setAttribute("x2", coords[2]);
        line.setAttribute("y2", coords[3]);
        svg.appendChild(line);
      });
    } else if (pinKey === "workflows") {
      [[6, 6], [18, 6], [18, 18]].forEach(function (pt) {
        var c = document.createElementNS(ns, "circle");
        c.setAttribute("cx", String(pt[0]));
        c.setAttribute("cy", String(pt[1]));
        c.setAttribute("r", "3");
        svg.appendChild(c);
      });
      var path = document.createElementNS(ns, "path");
      path.setAttribute("d", "M8.6 8.6L15.4 15.4");
      svg.appendChild(path);
    } else {
      var docPath = document.createElementNS(ns, "path");
      docPath.setAttribute("d", "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z");
      svg.appendChild(docPath);
      var fold = document.createElementNS(ns, "polyline");
      fold.setAttribute("points", "14 2 14 8 20 8");
      svg.appendChild(fold);
      [["8", "13", "16", "13"], ["8", "17", "13", "17"]].forEach(function (coords) {
        var l = document.createElementNS(ns, "line");
        l.setAttribute("x1", coords[0]);
        l.setAttribute("y1", coords[1]);
        l.setAttribute("x2", coords[2]);
        l.setAttribute("y2", coords[3]);
        svg.appendChild(l);
      });
    }
    return svg;
  }

  function initPhoneDemo(root) {
    var tabbar = root.querySelector(".iphone-tabbar");
    var builtinTabs = Array.prototype.slice.call(root.querySelectorAll("[data-phone-tab]"));
    var phonePanels = Array.prototype.slice.call(root.querySelectorAll("[data-phone-panel]"));

    var chatTab = root.querySelector('[data-phone-tab="chat"]');
    var agentsTab = root.querySelector('[data-phone-tab="agents"]');
    var tasksTab = root.querySelector('[data-phone-tab="tasks"]');
    var settingsTab = root.querySelector('[data-phone-tab="settings"]');
    var moreTab = root.querySelector('[data-phone-tab="more"]');

    function getAllTabButtons() {
      if (!tabbar) return builtinTabs;
      return Array.prototype.slice.call(tabbar.querySelectorAll('[role="tab"]'));
    }

    function getVisibleTabButtons() {
      if (!tabbar) {
        return builtinTabs.filter(function (t) {
          return !t.hidden && !t.hasAttribute("hidden");
        });
      }
      return Array.prototype.slice
        .call(tabbar.querySelectorAll(".iphone-tab"))
        .filter(function (t) {
          return !t.hidden && !t.hasAttribute("hidden");
        });
    }

    function activatePhonePanel(panelKey, selectedTabEl) {
      getAllTabButtons().forEach(function (t) {
        var selected = t === selectedTabEl;
        t.setAttribute("aria-selected", String(selected));
        t.setAttribute("tabindex", selected ? "0" : "-1");
      });
      phonePanels.forEach(function (p) {
        p.hidden = p.getAttribute("data-phone-panel") !== panelKey;
      });
    }

    function activatePhoneTab(tab) {
      var pinnedTarget = tab.getAttribute("data-phone-tab-pinned");
      if (pinnedTarget) {
        var targetKey = pinnedTarget;
        var matchingTile =
          root.querySelector('[data-phone-more-tile="' + targetKey + '"]') ||
          (targetKey === "plans" ? root.querySelector('[data-phone-more-tile="specs"]') : null) ||
          (targetKey === "specs" ? root.querySelector('[data-phone-more-tile="plans"]') : null);
        state.selectedMoreKey = matchingTile
          ? matchingTile.getAttribute("data-phone-more-tile")
          : targetKey;
        renderMorePreview();
        activatePhonePanel("more", tab);
        return;
      }
      var key = tab.getAttribute("data-phone-tab");
      if (!key) return;
      activatePhonePanel(key, tab);
    }

    function bindTabEvents(tab) {
      tab.addEventListener("click", function () {
        activatePhoneTab(tab);
      });
      tab.addEventListener("keydown", function (e) {
        var visibleTabs = getVisibleTabButtons();
        var idx = visibleTabs.indexOf(tab);
        if (idx === -1 || visibleTabs.length === 0) return;
        var nextIdx = null;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % visibleTabs.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + visibleTabs.length) % visibleTabs.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = visibleTabs.length - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          activatePhoneTab(visibleTabs[nextIdx]);
          visibleTabs[nextIdx].focus();
        }
      });
    }

    builtinTabs.forEach(bindTabEvents);

    // Simulated iOS push notification toast
    var toastEl = root.querySelector("[data-phone-toast]");
    var toastTextEl = root.querySelector("[data-phone-toast-text]");
    var toastCloseBtn = root.querySelector("[data-phone-toast-close]");
    var toastTimer = null;

    function showToast(message) {
      if (!toastEl || !toastTextEl) return;
      toastTextEl.textContent = message;
      toastEl.hidden = false;
      if (toastTimer) window.clearTimeout(toastTimer);
      toastTimer = window.setTimeout(function () {
        toastEl.hidden = true;
      }, 4200);
    }

    if (toastCloseBtn && toastEl) {
      toastCloseBtn.addEventListener("click", function () {
        toastEl.hidden = true;
        if (toastTimer) window.clearTimeout(toastTimer);
      });
    }

    // Elements across all 5 tabs
    var modelBadge = root.querySelector("[data-phone-active-model]");
    var modelButtons = Array.prototype.slice.call(root.querySelectorAll("[data-phone-model]"));
    var chatLog = root.querySelector("[data-phone-chat-log]");
    var initialChatHtml = chatLog ? chatLog.innerHTML : "";

    var approvalCard = root.querySelector("[data-phone-approval]");
    var approvalStatus = root.querySelector("[data-phone-approval-status]");
    var approvalActions = root.querySelector("[data-phone-approval-actions]");
    var approveBtn = root.querySelector("[data-phone-approve]");
    var declineBtn = root.querySelector("[data-phone-decline]");
    var resetBtn = root.querySelector("[data-phone-reset]");

    var diffToggle = root.querySelector("[data-phone-diff-toggle]");
    var diffView = root.querySelector("[data-phone-diff-view]");
    var reviewBadge = root.querySelector("[data-phone-review-badge]");
    var reviewCard = root.querySelector("[data-phone-review-gate]");
    var initialReviewBadge = reviewBadge ? reviewBadge.textContent : "";

    var taskList = root.querySelector("[data-phone-task-list]");
    var taskCounter = root.querySelector("[data-phone-task-counter]");
    var addTaskBtn = root.querySelector("[data-phone-add-task]");
    var initialTaskListHtml = taskList ? taskList.innerHTML : "";
    var sampleTasks = [
      { title: "Test plate engraving across all 4 keycap colorways", pri: "P1" },
      { title: "Confirm 44px swatch tap targets on 390px phone", pri: "P2" },
      { title: "Run 48-combination KeyCraft pricing test suite", pri: "P2" }
    ];
    var sampleIdx = 0;

    var pushToggle = root.querySelector("[data-phone-push-toggle]");
    var pushText = root.querySelector("[data-phone-push-text]");
    var initialPushEnabled = pushToggle ? pushToggle.getAttribute("aria-checked") === "true" : true;

    var pinButtons = Array.prototype.slice.call(root.querySelectorAll("[data-phone-pin]"));
    var pinNote = root.querySelector("[data-phone-pin-note]") || root.querySelector("[data-phone-pinned-list]");
    var initialPinStates = pinButtons.map(function (b) {
      return b.getAttribute("aria-pressed") === "true";
    });
    var initialPinnedNames = pinButtons
      .filter(function (b) {
        return b.getAttribute("aria-pressed") === "true";
      })
      .map(function (b) {
        return b.getAttribute("data-phone-pin");
      });

    var moreTiles = Array.prototype.slice.call(root.querySelectorAll("[data-phone-more-tile]"));
    var morePreview = root.querySelector("[data-phone-more-preview]");
    var dashboardSummaryEl = root.querySelector("[data-phone-dashboard-summary]");

    var MAX_PINNED_PRIMARY_TABS = 3;
    var MIN_PINNED_PRIMARY_TABS = 1;
    var defaultPrimaryPins = (initialPinnedNames.length
      ? initialPinnedNames
      : ["Chat", "Agents", "Tasks"]
    ).slice(0, MAX_PINNED_PRIMARY_TABS);

    // Unified state for the entire iPhone Companion demo
    var state = {
      activeModel: "claude",
      approvalState: "pending",
      pushEnabled: initialPushEnabled,
      selectedMoreKey: "dashboard",
      pinnedExtras: defaultPrimaryPins.slice(),
      openTasksCount: 2,
      doneTasksCount: 1,
      totalTasksCount: 3
    };

    var MODEL_NAMES = { claude: "Claude", codex: "Codex", gemini: "Gemini" };
    var MODEL_NOTES = {
      claude: "Switched to Claude with your KeyCraft 65 keyboard studio context attached.",
      codex: "Continued in Codex (ChatGPT plan) with your Claude Code conversation attached.",
      gemini: "Switched to Gemini with your KeyCraft 65 keyboard studio context attached."
    };

    function getMoreItem(key) {
      var normalized = key === "plans" ? "specs" : key;
      var openCount = state.openTasksCount;
      var taskWord = openCount === 1 ? "task" : "tasks";

      if (normalized === "dashboard") {
        var approvalDetail =
          state.approvalState === "approved"
            ? "0 waiting approvals (colorway pricing fix approved)"
            : state.approvalState === "declined"
            ? "0 waiting approvals (commit declined)"
            : "1 commit waiting for approval";
        return {
          title: "Dashboard",
          body:
            "Morning summary: KeyCraft 65 has 2 active agents, " +
            openCount +
            " open " +
            taskWord +
            ", and " +
            approvalDetail +
            "."
        };
      }
      if (normalized === "specs") {
        return {
          title: "Plans",
          body: "keycraft-65-studio-plan.md: 4 of 5 acceptance checks complete. Shared across Claude, Codex, and Gemini."
        };
      }
      if (normalized === "recall") {
        return {
          title: "Older chats",
          body: "Search older chats, decisions, and commit notes across Claude, Gemini, and Codex."
        };
      }
      if (normalized === "usage") {
        return {
          title: "Usage",
          body: "yourOS itself is free and uses the AI subscriptions or API keys you configure. Sensitive changes require owner verification on your computer."
        };
      }
      if (normalized === "memory") {
        return {
          title: "Memory",
          body: "Inspect saved workspace rules and preferences carried into every chat."
        };
      }
      if (normalized === "workflows") {
        return {
          title: "Workflows",
          body: "Track repeatable multi-AI handoffs and checklists saved for this workspace. Sensitive changes require owner verification on your computer."
        };
      }
      if (normalized === "pairing") {
        return {
          title: "Pairing",
          body: "Connected over private HTTPS. Sensitive changes require owner verification on your computer."
        };
      }
      if (normalized === "disconnect") {
        return {
          title: "Disconnect this device",
          body: "Clears the local iPhone Keychain session token, local message cache, and push registration immediately without touching files on your computer."
        };
      }
      return null;
    }

    function renderModelSelection() {
      var label = MODEL_NAMES[state.activeModel] || "Claude";
      if (modelBadge) modelBadge.textContent = label;
      modelButtons.forEach(function (b) {
        var isCurrent = b.getAttribute("data-phone-model") === state.activeModel;
        b.classList.toggle("is-active", isCurrent);
        b.setAttribute("aria-pressed", String(isCurrent));
      });
    }

    function renderApprovalAndReview() {
      if (approvalCard && approvalStatus && approvalActions) {
        approvalCard.classList.toggle("is-approved", state.approvalState === "approved");
        approvalCard.classList.toggle("is-declined", state.approvalState === "declined");
        if (state.approvalState === "approved") {
          approvalStatus.textContent = "Approved · Commit recorded";
          approvalActions.hidden = true;
        } else if (state.approvalState === "declined") {
          approvalStatus.textContent = "Declined · Waiting for instructions";
          approvalActions.hidden = true;
        } else {
          approvalStatus.textContent = "Approval required";
          approvalActions.hidden = false;
        }
      }
      if (reviewCard && reviewBadge) {
        if (state.approvalState === "approved") {
          reviewCard.classList.add("is-confirmed");
          reviewCard.classList.remove("is-merged");
          reviewBadge.textContent = "Gemini review ready · 48/48 configurator tests pass";
        } else if (state.approvalState === "declined") {
          reviewCard.classList.remove("is-confirmed", "is-merged");
          reviewBadge.textContent = "Commit declined · Review waiting";
        } else {
          reviewCard.classList.remove("is-confirmed", "is-merged");
          reviewBadge.textContent = initialReviewBadge;
        }
      }
    }

    function renderMorePreview() {
      var dashInfo = getMoreItem("dashboard");
      if (dashboardSummaryEl && dashInfo) {
        dashboardSummaryEl.textContent = dashInfo.body;
      }

      var activeKey = state.selectedMoreKey;
      moreTiles.forEach(function (t) {
        var tileKey = t.getAttribute("data-phone-more-tile");
        var isSelected =
          tileKey === activeKey ||
          (activeKey === "plans" && tileKey === "specs") ||
          (activeKey === "specs" && tileKey === "plans");
        t.classList.toggle("is-selected", isSelected);
        t.setAttribute("aria-pressed", String(isSelected));
      });

      var info = getMoreItem(activeKey);
      if (info && morePreview) {
        morePreview.innerHTML = "<strong></strong><p></p>";
        morePreview.querySelector("strong").textContent = info.title;
        morePreview.querySelector("p").textContent = info.body;
      }
    }

    function recomputeTasks() {
      if (!taskList) return;
      var items = Array.prototype.slice.call(taskList.querySelectorAll("[data-phone-task-item]"));
      var done = items.filter(function (el) {
        return el.getAttribute("aria-checked") === "true";
      }).length;
      state.totalTasksCount = items.length;
      state.doneTasksCount = done;
      state.openTasksCount = items.length - done;
      if (taskCounter) {
        taskCounter.textContent = state.openTasksCount + " open · " + state.doneTasksCount + " done";
      }
      renderMorePreview();
    }

    function renderPushToggle() {
      if (!pushToggle || !pushText) return;
      pushToggle.setAttribute("aria-checked", String(state.pushEnabled));
      pushToggle.classList.toggle("is-on", state.pushEnabled);
      pushText.textContent = state.pushEnabled
        ? '"An agent needs your approval"'
        : "Push alerts paused on this device";
      if (!state.pushEnabled && toastEl) {
        toastEl.hidden = true;
        if (toastTimer) window.clearTimeout(toastTimer);
      }
    }

    function renderPinnedTabs() {
      var lowerPinned = state.pinnedExtras.map(function (name) {
        return String(name).toLowerCase();
      });

      pinButtons.forEach(function (b) {
        var pinLabel = b.getAttribute("data-phone-pin") || "";
        var isPinned = lowerPinned.indexOf(String(pinLabel).toLowerCase()) !== -1;
        b.setAttribute("aria-pressed", String(isPinned));
        b.classList.toggle("is-pinned", isPinned);
      });

      if (pinNote) {
        pinNote.textContent = state.pinnedExtras.length
          ? "Pinned: " + state.pinnedExtras.join(", ")
          : "Tap any tab above to pin it to your bottom bar";
      }

      if (!tabbar) return;

      if (chatTab) chatTab.hidden = lowerPinned.indexOf("chat") === -1;
      if (agentsTab) agentsTab.hidden = lowerPinned.indexOf("agents") === -1;
      if (tasksTab) tasksTab.hidden = lowerPinned.indexOf("tasks") === -1;

      Array.prototype.slice.call(tabbar.querySelectorAll("[data-phone-tab-pinned]")).forEach(function (el) {
        el.remove();
      });

      var builtInMap = { chat: true, agents: true, tasks: true, settings: true, more: true };
      state.pinnedExtras.forEach(function (label) {
        var slug = String(label).toLowerCase();
        if (builtInMap[slug]) return;
        var extraBtn = document.createElement("button");
        extraBtn.type = "button";
        extraBtn.className = "iphone-tab";
        extraBtn.setAttribute("role", "tab");
        extraBtn.setAttribute("data-phone-tab-pinned", slug === "plans" ? "specs" : slug);
        extraBtn.setAttribute("aria-selected", "false");
        extraBtn.setAttribute("aria-controls", "phone-panel-more");
        extraBtn.setAttribute("tabindex", "-1");
        extraBtn.appendChild(createPinnedTabSvg(slug));
        var span = document.createElement("span");
        span.textContent = slug === "specs" ? "Plans" : label;
        extraBtn.appendChild(span);
        bindTabEvents(extraBtn);
        if (settingsTab && settingsTab.parentNode === tabbar) {
          tabbar.insertBefore(extraBtn, settingsTab);
        } else {
          tabbar.appendChild(extraBtn);
        }
      });

      var visibleTabs = getVisibleTabButtons();
      var visibleCount = visibleTabs.length;
      tabbar.style.gridTemplateColumns =
        visibleCount > 0 ? "repeat(" + visibleCount + ", minmax(0, 1fr))" : "";
    }

    function appendMessage(role, label, text) {
      if (!chatLog) return;
      var bubble = document.createElement("div");
      var classes = ["phone-bubble", role === "user" ? "phone-bubble-user" : "phone-bubble-ai"];
      if (role !== "user" && label) {
        var providerKey = String(label).toLowerCase();
        if (providerKey === "claude" || providerKey === "codex" || providerKey === "gemini") {
          classes.push("phone-bubble-" + providerKey);
        }
      }
      bubble.className = classes.join(" ");
      if (role !== "user" && label) {
        var meta = document.createElement("span");
        meta.className = "phone-bubble-meta";
        meta.textContent = label;
        bubble.appendChild(meta);
      }
      bubble.appendChild(document.createTextNode(text));
      chatLog.appendChild(bubble);
      chatLog.scrollTop = chatLog.scrollHeight;
    }

    // 1. Chat tab: model pills, quick prompts, approval card, reset
    modelButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = btn.getAttribute("data-phone-model");
        if (!key || !MODEL_NAMES[key]) return;
        state.activeModel = key;
        renderModelSelection();
        appendMessage("ai", MODEL_NAMES[key], MODEL_NOTES[key]);
      });
    });

    root.querySelectorAll("[data-phone-prompt]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        var promptKind = chip.getAttribute("data-phone-prompt");
        var currentModelName = MODEL_NAMES[state.activeModel] || "Claude";
        if (promptKind === "status") {
          var reviewLine =
            state.approvalState === "approved"
              ? "Gemini Review Gate is ready on your computer."
              : state.approvalState === "declined"
              ? "Commit was declined; waiting for your next instruction."
              : "Review Gate is waiting for commit approval.";
          appendMessage("user", null, "Check agent status");
          appendMessage(
            "ai",
            currentModelName,
            "2 KeyCraft 65 agents active in isolated copies: keyboard-preview-ui (Claude Code, KeyboardPreview.tsx lock) and pricing-contrast-guard (Codex handoff, 48/48 combination tests pass). " +
              state.openTasksCount +
              " open " +
              (state.openTasksCount === 1 ? "task" : "tasks") +
              ". " +
              reviewLine
          );
        } else if (promptKind === "codex") {
          appendMessage("user", null, "Have Codex & Gemini review together");
          appendMessage(
            "ai",
            "Codex",
            "Updated applyColorway() in src/keyboard/configurator.ts to preserve plateLabel and compute totals with calculateTotal(next) across all 48 case, keycap, and switch builds."
          );
          appendMessage(
            "ai",
            "Gemini",
            "Verified 48/48 pricing combinations, 10.9:1 WCAG key-legend contrast, and 44px phone swatch targets. Inspect the diff in Agents, then finish review on your computer."
          );
        }
      });
    });

    if (approveBtn) {
      approveBtn.addEventListener("click", function () {
        state.approvalState = "approved";
        renderApprovalAndReview();
        renderMorePreview();
        if (state.pushEnabled) {
          showToast("An agent finished its work");
        }
      });
    }

    if (declineBtn) {
      declineBtn.addEventListener("click", function () {
        state.approvalState = "declined";
        renderApprovalAndReview();
        renderMorePreview();
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        state.activeModel = "claude";
        state.approvalState = "pending";
        state.pushEnabled = initialPushEnabled;
        state.selectedMoreKey = "dashboard";
        state.pinnedExtras = defaultPrimaryPins.slice();

        if (chatLog) {
          chatLog.innerHTML = initialChatHtml;
          chatLog.scrollTop = 0;
        }
        if (taskList) {
          taskList.innerHTML = initialTaskListHtml;
          sampleIdx = 0;
        }
        if (diffView && diffToggle) {
          diffView.hidden = true;
          diffToggle.setAttribute("aria-expanded", "false");
          diffToggle.textContent = "Inspect diff";
        }
        if (toastEl) toastEl.hidden = true;
        if (toastTimer) window.clearTimeout(toastTimer);

        renderModelSelection();
        renderApprovalAndReview();
        recomputeTasks();
        renderPushToggle();
        renderPinnedTabs();
        renderMorePreview();
      });
    }

    // 2. Agents tab: Review Gate diff viewer (final review decisions stay on desktop)
    if (diffToggle && diffView) {
      diffToggle.addEventListener("click", function () {
        var willOpen = diffView.hidden;
        diffView.hidden = !willOpen;
        diffToggle.setAttribute("aria-expanded", String(willOpen));
        diffToggle.textContent = willOpen ? "Hide diff" : "Inspect diff";
      });
    }

    // 3. Tasks tab: interactive checkboxes + add sample task (event delegation survives Reset)
    if (taskList) {
      taskList.addEventListener("click", function (e) {
        var item = e.target && typeof e.target.closest === "function"
          ? e.target.closest("[data-phone-task-item]")
          : null;
        if (!item || !taskList.contains(item)) return;
        var nextChecked = item.getAttribute("aria-checked") !== "true";
        item.setAttribute("aria-checked", String(nextChecked));
        item.classList.toggle("is-done", nextChecked);
        recomputeTasks();
      });
    }

    if (addTaskBtn && taskList) {
      addTaskBtn.addEventListener("click", function () {
        var next = sampleTasks[sampleIdx % sampleTasks.length];
        sampleIdx += 1;
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "phone-task-item";
        btn.setAttribute("role", "checkbox");
        btn.setAttribute("aria-checked", "false");
        btn.setAttribute("data-phone-task-item", "");
        btn.innerHTML =
          '<span class="phone-check" aria-hidden="true"></span>' +
          '<span class="phone-task-text"></span>' +
          '<span class="phone-task-pri"></span>';
        btn.querySelector(".phone-task-text").textContent = next.title;
        btn.querySelector(".phone-task-pri").textContent = next.pri;
        taskList.appendChild(btn);
        recomputeTasks();
      });
    }

    // 4. Settings tab: push toggle + pinned bottom tabs
    if (pushToggle && pushText) {
      pushToggle.addEventListener("click", function () {
        state.pushEnabled = !state.pushEnabled;
        renderPushToggle();
      });
    }

    pinButtons.forEach(function (pinBtn) {
      pinBtn.addEventListener("click", function () {
        var tabName = pinBtn.getAttribute("data-phone-pin");
        if (!tabName) return;
        var lowerTarget = String(tabName).toLowerCase();
        var existingIdx = -1;
        for (var i = 0; i < state.pinnedExtras.length; i += 1) {
          if (String(state.pinnedExtras[i]).toLowerCase() === lowerTarget) {
            existingIdx = i;
            break;
          }
        }
        if (existingIdx !== -1) {
          if (state.pinnedExtras.length <= MIN_PINNED_PRIMARY_TABS) {
            renderPinnedTabs();
            return;
          }
          state.pinnedExtras.splice(existingIdx, 1);
        } else {
          if (state.pinnedExtras.length >= MAX_PINNED_PRIMARY_TABS) {
            var dropIdx = 0;
            for (var j = 0; j < state.pinnedExtras.length; j += 1) {
              if (String(state.pinnedExtras[j]).toLowerCase() !== "chat") {
                dropIdx = j;
                break;
              }
            }
            state.pinnedExtras.splice(dropIdx, 1);
          }
          state.pinnedExtras.push(tabName);
        }
        renderPinnedTabs();
      });
    });

    // 5. More tab: tile grid preview
    moreTiles.forEach(function (tile) {
      tile.addEventListener("click", function () {
        var key = tile.getAttribute("data-phone-more-tile");
        if (!key || !getMoreItem(key)) return;
        state.selectedMoreKey = key;
        renderMorePreview();
      });
    });

    // Initial sync across all tabs
    renderModelSelection();
    renderApprovalAndReview();
    recomputeTasks();
    renderPushToggle();
    renderPinnedTabs();
    renderMorePreview();
  }

  document.querySelectorAll("[data-phone-demo]").forEach(initPhoneDemo);

  // Common questions: one button opens or closes every answer
  Array.prototype.slice.call(document.querySelectorAll("[data-faq]")).forEach(function (faq) {
    var button = faq.querySelector("[data-faq-toggle]");
    var answers = Array.prototype.slice.call(faq.querySelectorAll("details"));
    if (!button || !answers.length) return;

    function allOpen() {
      return answers.every(function (item) { return item.open; });
    }
    function updateLabel() {
      var open = allOpen();
      button.textContent = open ? "Collapse all" : "Expand all";
      button.setAttribute("aria-expanded", String(open));
    }

    button.addEventListener("click", function () {
      var open = !allOpen();
      answers.forEach(function (item) { item.open = open; });
      updateLabel();
    });
    answers.forEach(function (item) { item.addEventListener("toggle", updateLabel); });
    updateLabel();
    button.hidden = false;
  });

  // Interactive 6-step Guided Desktop Simulation
  function initDesktopSim(root) {
    var stepButtons = Array.prototype.slice.call(root.querySelectorAll("[data-sim-step]"));
    var panels = Array.prototype.slice.call(root.querySelectorAll("[data-sim-panel]"));
    if (!stepButtons.length && !panels.length) return;

    var prevBtn = root.querySelector("[data-sim-prev]");
    var nextBtn = root.querySelector("[data-sim-next]");
    var gotoButtons = Array.prototype.slice.call(root.querySelectorAll("[data-sim-goto]"));
    var progressEl = root.querySelector("[data-sim-progress]");
    var progressFillEl = root.querySelector("[data-sim-progress-fill]");
    var resetBtn = root.querySelector("[data-sim-reset]");

    // Step 01 controls
    var promptButtons = Array.prototype.slice.call(root.querySelectorAll("[data-sim-prompt]"));
    var promptReplyEl = root.querySelector("[data-sim-prompt-reply]");

    // Step 02 controls
    var planFocusRows = Array.prototype.slice.call(root.querySelectorAll("[data-sim-plan-focus]"));
    var planCheckInputs = Array.prototype.slice.call(root.querySelectorAll("[data-sim-plan-check]"));
    var initialPlanChecks = planCheckInputs.map(function (cb) {
      return Boolean(cb.checked);
    });
    var planBadgeEl = root.querySelector("[data-sim-plan-badge]");
    var approvePlanBtn = root.querySelector("[data-sim-approve-plan]");
    var initialApprovePlanText = approvePlanBtn
      ? approvePlanBtn.textContent.trim()
      : "Approve plan & queue tasks";

    // Step 03 controls
    var agentButtons = Array.prototype.slice.call(root.querySelectorAll("[data-sim-agent]"));
    var agentDetailEl = root.querySelector("[data-sim-agent-detail]");
    var queueStatusEl = root.querySelector("[data-sim-queue-status]");

    // Step 04 controls
    var flagToggleBtn = root.querySelector("[data-sim-flag-toggle]");
    var flagDetailEl = root.querySelector("[data-sim-flag-detail]");

    // Step 05 controls
    var approveBtn = root.querySelector("[data-sim-approve]");
    var reviewBadges = Array.prototype.slice.call(root.querySelectorAll("[data-sim-review-badge]"));
    var initialApproveText = approveBtn ? approveBtn.textContent.trim() : "Approve & merge fix";
    var initialBadges = reviewBadges.map(function (el) {
      return el.textContent.trim();
    });

    // Step 06 controls
    var presetButtons = Array.prototype.slice.call(root.querySelectorAll("[data-sim-preset]"));
    var presetSummaryEl = root.querySelector("[data-sim-preset-summary]");
    var shipStatusEl = root.querySelector("[data-sim-ship-status]");
    var finalStatusEl = root.querySelector("[data-sim-final-status]");
    var approveNowBtn = root.querySelector("[data-sim-approve-now]");
    var openAppLink = root.querySelector("[data-sim-open-app]");

    // Per-panel stateful status pills
    function getPanelStateEl(panelKey) {
      var panel = root.querySelector('[data-sim-panel="' + panelKey + '"]');
      return panel ? panel.querySelector("[data-sim-step-state]") : null;
    }

    var selectedPrompt = "engraving";
    var planApproved = false;
    var selectedAgent = "claude";
    var flagExpanded = false;
    var approved = false;
    var selectedPreset = "tokyo";

    var PROMPT_REPLIES = {
      engraving:
        "Claude drafted plans/keycraft-65-studio-plan.md with 68-key layout, live brass plate engraving, and 48-build pricing.",
      contrast:
        "Claude added >= 10.9:1 WCAG key-legend contrast checks across all 4 PBT keycap colorways to plans/keycraft-65-studio-plan.md."
    };

    var AGENT_DETAILS = {
      claude:
        "Branch worktree/keyboard-preview-ui \u00b7 KeyboardPreview.tsx file lock \u00b7 68-key layout & plate UI.",
      codex:
        "Branch worktree/pricing-contrast-guard \u00b7 Codex Keep context on src/keyboard/configurator.ts \u00b7 48/48 tests."
    };

    var PRESET_DATA = {
      tokyo: {
        shortLabel: "Tokyo Night ($189)",
        summary: 'KEYCRAFT // 01 plate preserved \u00b7 Tokyo Night PBT \u00b7 $189 total.'
      },
      matcha: {
        shortLabel: "Matcha ($199)",
        summary: 'KEYCRAFT // 01 plate preserved \u00b7 Matcha Cream (+$10) \u00b7 $199 total.'
      },
      "silver-silent": {
        shortLabel: "Silver + Silent ($229)",
        summary:
          'KEYCRAFT // 01 plate preserved \u00b7 Silver (+$20) + Matcha (+$10) + Silent (+$10) \u00b7 $229 total.'
      }
    };

    function getStepKey(btn, idx) {
      if (!btn) return String(idx);
      var raw = btn.getAttribute("data-sim-step");
      return raw !== null && raw !== "" ? raw : String(idx);
    }

    function getStepIndexByKey(key) {
      var target = String(key);
      for (var i = 0; i < stepButtons.length; i += 1) {
        if (getStepKey(stepButtons[i], i) === target) {
          return i;
        }
      }
      return 0;
    }

    var activeIndex = 0;
    for (var i = 0; i < stepButtons.length; i += 1) {
      if (
        stepButtons[i].getAttribute("aria-selected") === "true" ||
        stepButtons[i].classList.contains("is-active")
      ) {
        activeIndex = i;
        break;
      }
    }

    function renderSimState() {
      var lastIndex = stepButtons.length - 1;
      var isLast = stepButtons.length > 0 && activeIndex >= lastIndex;

      if (progressFillEl && stepButtons.length > 0) {
        var fillPct = ((activeIndex + 1) / stepButtons.length) * 100;
        progressFillEl.style.width = fillPct.toFixed(3) + "%";
      }

      // Step 01: starter prompt picker
      promptButtons.forEach(function (btn) {
        var key = btn.getAttribute("data-sim-prompt");
        var isCurrent = key === selectedPrompt;
        btn.classList.toggle("is-active", isCurrent);
        btn.setAttribute("aria-pressed", String(isCurrent));
      });
      if (promptReplyEl && PROMPT_REPLIES[selectedPrompt]) {
        promptReplyEl.textContent = PROMPT_REPLIES[selectedPrompt];
      }
      var step0StateEl = getPanelStateEl("0");
      if (step0StateEl) {
        step0StateEl.textContent =
          selectedPrompt === "contrast"
            ? "Focus: >= 10.9:1 WCAG key-legend contrast across 48 builds"
            : "Focus: 65% staggered layout + custom brass plate engraving";
      }

      // Step 02: shared plan focus, interactive checkboxes, and plan approval
      planFocusRows.forEach(function (row) {
        var rowKey = row.getAttribute("data-sim-plan-focus");
        var focused = rowKey === selectedPrompt;
        row.classList.toggle("is-highlighted", focused);
        row.classList.toggle("is-focused", focused);
        row.setAttribute("data-highlighted", String(focused));
      });

      var checkedCount = 0;
      planCheckInputs.forEach(function (cb) {
        if (cb.checked) checkedCount += 1;
        var parentRow =
          typeof cb.closest === "function"
            ? cb.closest(".sim-plan-check, .sim-check-item")
            : cb.parentElement;
        if (parentRow) {
          parentRow.classList.toggle("is-done", Boolean(cb.checked));
        }
      });

      if (planBadgeEl) {
        planBadgeEl.textContent = planApproved ? "Approved \u00b7 2 agents queued" : "Draft";
        planBadgeEl.classList.toggle("is-approved", planApproved);
      }
      if (approvePlanBtn) {
        approvePlanBtn.classList.toggle("is-approved", planApproved);
        approvePlanBtn.setAttribute("aria-pressed", String(planApproved));
        approvePlanBtn.textContent = planApproved
          ? "Approved \u00b7 2 tasks queued"
          : initialApprovePlanText;
      }
      var step1StateEl = getPanelStateEl("1");
      if (step1StateEl) {
        var totalChecks = planCheckInputs.length || 3;
        step1StateEl.textContent = planApproved
          ? "Approved \u00b7 2 isolated agents queued (" + checkedCount + " of " + totalChecks + " checks)"
          : "Plan draft \u00b7 " + checkedCount + " of " + totalChecks + " checks marked";
      }

      // Step 03: parallel agents & Codex handoff
      agentButtons.forEach(function (btn) {
        var key = btn.getAttribute("data-sim-agent");
        var isCurrent = key === selectedAgent;
        btn.classList.toggle("is-active", isCurrent);
        btn.setAttribute("aria-pressed", String(isCurrent));
      });
      if (agentDetailEl && AGENT_DETAILS[selectedAgent]) {
        agentDetailEl.textContent = AGENT_DETAILS[selectedAgent];
      }
      if (queueStatusEl) {
        queueStatusEl.textContent = planApproved
          ? "Approved \u00b7 2 agents queued"
          : "Draft plan \u00b7 2 agents previewed";
        queueStatusEl.classList.toggle("is-approved", planApproved);
      }
      var step2StateEl = getPanelStateEl("2");
      if (step2StateEl) {
        var queuePrefix = planApproved ? "Plan approved \u00b7 " : "Previewing queue \u00b7 ";
        step2StateEl.textContent =
          queuePrefix +
          (selectedAgent === "codex"
            ? "Viewing pricing-contrast-guard (Codex handoff \u00b7 48/48 tests)"
            : "Viewing keyboard-preview-ui (Claude \u00b7 KeyboardPreview.tsx lock)");
      }

      // Step 04: Gemini Review Gate flagged line toggle
      if (flagToggleBtn) {
        flagToggleBtn.setAttribute("aria-expanded", String(flagExpanded));
        flagToggleBtn.classList.toggle("is-active", flagExpanded);
        flagToggleBtn.textContent = flagExpanded ? "Hide flagged line" : "Inspect flagged line";
      }
      if (flagDetailEl) {
        flagDetailEl.hidden = !flagExpanded;
      }
      var step3StateEl = getPanelStateEl("3");
      if (step3StateEl) {
        step3StateEl.textContent = approved
          ? "Resolved \u00b7 Step 05 calculateTotal() fix approved and merged"
          : flagExpanded
          ? "Inspecting applyColorway() state overwrite in configurator.ts"
          : "1 merge blocker caught by Gemini Review Gate";
      }

      // Step 05: diff approval
      if (approveBtn) {
        approveBtn.classList.toggle("is-approved", approved);
        approveBtn.setAttribute("aria-pressed", String(approved));
        approveBtn.textContent = approved ? "Approved & merged" : initialApproveText;
      }
      reviewBadges.forEach(function (badge, idx) {
        badge.classList.toggle("is-approved", approved);
        badge.textContent = approved
          ? "Approved & merged to main"
          : initialBadges[idx] || "Waiting for your approval";
      });
      if (nextBtn) {
        nextBtn.classList.toggle("is-highlighted", approved && !isLast);
      }
      if (lastIndex >= 0 && stepButtons[lastIndex]) {
        stepButtons[lastIndex].classList.toggle("is-ready", approved && !isLast);
      }
      var step4StateEl = getPanelStateEl("4");
      if (step4StateEl) {
        step4StateEl.textContent = approved
          ? "Approved & merged to main \u00b7 48/48 configurator tests green"
          : "Waiting for your approval \u00b7 48/48 configurator tests passing";
      }

      // Step 06: preset switcher, merge status, inline approve, and always-unlocked app CTA
      var activePresetInfo = PRESET_DATA[selectedPreset] || PRESET_DATA.tokyo;
      presetButtons.forEach(function (btn) {
        var key = btn.getAttribute("data-sim-preset");
        var isCurrent = key === selectedPreset;
        btn.classList.toggle("is-active", isCurrent);
        btn.setAttribute("aria-pressed", String(isCurrent));
      });
      if (presetSummaryEl) {
        presetSummaryEl.textContent = activePresetInfo.summary;
      }
      var shipText = approved
        ? "Merged to main \u00b7 48/48 builds verified"
        : "Preview ready \u00b7 Waiting for Step 05";
      if (shipStatusEl) {
        shipStatusEl.textContent = shipText;
        shipStatusEl.classList.toggle("is-approved", approved);
        shipStatusEl.classList.toggle("is-pending", !approved);
      }
      if (finalStatusEl && finalStatusEl !== shipStatusEl) {
        finalStatusEl.textContent = shipText;
        finalStatusEl.classList.toggle("is-approved", approved);
        finalStatusEl.classList.toggle("is-pending", !approved);
      }
      if (approveNowBtn) {
        approveNowBtn.hidden = approved;
        approveNowBtn.setAttribute("aria-pressed", String(approved));
        approveNowBtn.classList.toggle("is-approved", approved);
      }
      if (openAppLink) {
        openAppLink.hidden = false;
        openAppLink.removeAttribute("disabled");
        openAppLink.removeAttribute("aria-disabled");
      }
      var step5StateEl = getPanelStateEl("5");
      if (step5StateEl) {
        step5StateEl.textContent = approved
          ? "Merged to main \u00b7 " + activePresetInfo.shortLabel + " keeps KEYCRAFT // 01 engraving"
          : "Preview ready (Step 05 unmerged) \u00b7 " + activePresetInfo.shortLabel;
      }
    }

    function activateStep(targetIndex, shouldFocus) {
      if (stepButtons.length > 0) {
        if (targetIndex < 0) targetIndex = 0;
        if (targetIndex >= stepButtons.length) targetIndex = stepButtons.length - 1;
      } else {
        targetIndex = 0;
      }

      activeIndex = targetIndex;
      var activeKey = stepButtons.length
        ? getStepKey(stepButtons[activeIndex], activeIndex)
        : String(activeIndex);
      var isLast = stepButtons.length > 0 && activeIndex >= stepButtons.length - 1;

      stepButtons.forEach(function (btn, idx) {
        var selected = idx === activeIndex;
        btn.setAttribute("aria-selected", String(selected));
        btn.setAttribute("tabindex", selected ? "0" : "-1");
        btn.classList.toggle("is-active", selected);
      });

      panels.forEach(function (panel) {
        var match = panel.getAttribute("data-sim-panel") === activeKey;
        panel.hidden = !match;
        panel.classList.toggle("is-active", match);
      });

      if (prevBtn) {
        prevBtn.disabled = activeIndex <= 0;
      }

      if (nextBtn) {
        nextBtn.disabled = isLast;
        nextBtn.hidden = isLast;
        if (!isLast) {
          nextBtn.textContent = "Next step \u2192";
        }
      }

      if (progressEl && stepButtons.length > 0) {
        progressEl.textContent = "Step " + (activeIndex + 1) + " of " + stepButtons.length;
      }

      renderSimState();

      if (shouldFocus && stepButtons[activeIndex] && typeof stepButtons[activeIndex].focus === "function") {
        stepButtons[activeIndex].focus();
      }
    }

    stepButtons.forEach(function (btn, idx) {
      btn.addEventListener("click", function () {
        activateStep(idx, false);
      });
      btn.addEventListener("keydown", function (e) {
        var len = stepButtons.length;
        if (len === 0) return;
        var nextIdx = null;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % len;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + len) % len;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = len - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          activateStep(nextIdx, true);
        }
      });
    });

    gotoButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (btn.disabled) return;
        var targetKey = btn.getAttribute("data-sim-goto");
        if (targetKey !== null && targetKey !== "") {
          activateStep(getStepIndexByKey(targetKey), false);
        }
      });
    });

    if (prevBtn) {
      prevBtn.addEventListener("click", function () {
        if (activeIndex > 0) {
          activateStep(activeIndex - 1, false);
        }
      });
    }

    if (nextBtn) {
      nextBtn.addEventListener("click", function () {
        if (activeIndex < stepButtons.length - 1) {
          activateStep(activeIndex + 1, false);
        }
      });
    }

    promptButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = btn.getAttribute("data-sim-prompt");
        if (!key || !PROMPT_REPLIES[key]) return;
        selectedPrompt = key;
        renderSimState();
      });
    });

    planCheckInputs.forEach(function (cb) {
      cb.addEventListener("change", function () {
        renderSimState();
      });
    });

    if (approvePlanBtn) {
      approvePlanBtn.addEventListener("click", function () {
        planApproved = true;
        renderSimState();
      });
    }

    agentButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = btn.getAttribute("data-sim-agent");
        if (!key || !AGENT_DETAILS[key]) return;
        selectedAgent = key;
        renderSimState();
      });
    });

    if (flagToggleBtn) {
      flagToggleBtn.addEventListener("click", function () {
        flagExpanded = !flagExpanded;
        renderSimState();
      });
    }

    function applyApprovalTransition() {
      approved = true;
      if (nextBtn && activeIndex < stepButtons.length - 1) {
        nextBtn.disabled = false;
        nextBtn.hidden = false;
      }
      renderSimState();
    }

    if (approveBtn) {
      approveBtn.addEventListener("click", applyApprovalTransition);
    }

    if (approveNowBtn) {
      approveNowBtn.addEventListener("click", applyApprovalTransition);
    }

    presetButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = btn.getAttribute("data-sim-preset");
        if (!key || !PRESET_DATA[key]) return;
        selectedPreset = key;
        renderSimState();
      });
    });

    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        selectedPrompt = "engraving";
        planApproved = false;
        planCheckInputs.forEach(function (cb, idx) {
          cb.checked = Boolean(initialPlanChecks[idx]);
        });
        selectedAgent = "claude";
        flagExpanded = false;
        approved = false;
        selectedPreset = "tokyo";
        activateStep(getStepIndexByKey("0"), false);
      });
    }

    var SIM_HASH_STEPS = {
      "chat-workspace": "0",
      "desktop-tour": "0",
      "dashboard": "0",
      "accounts": "0",
      "plans": "1",
      "specs": "1",
      "tasks": "1",
      "agents": "2",
      "safety": "3",
      "review-gate": "3"
    };

    function applySimHash(shouldScroll) {
      var h = normalizeHashId(window.location.hash);
      if (!h) return;
      var stepKey = SIM_HASH_STEPS[h.toLowerCase()];
      if (stepKey !== undefined) {
        activateStep(getStepIndexByKey(stepKey), false);
        if (shouldScroll) {
          var targetSection = root.closest("section") || root;
          if (typeof targetSection.scrollIntoView === "function") {
            targetSection.scrollIntoView({ behavior: "auto", block: "start" });
          }
        }
      }
    }

    activateStep(activeIndex, false);
    applySimHash(false);
    window.addEventListener("hashchange", function () {
      applySimHash(true);
    });
  }

  document.querySelectorAll("[data-desktop-sim]").forEach(initDesktopSim);

  // Mobile Comparison Table Filter
  function initCompareFilters() {
    var containers = Array.prototype.slice.call(document.querySelectorAll("[data-compare-filter]"));
    if (!containers.length) return;

    var groups = [];
    var looseButtons = [];

    containers.forEach(function (el) {
      if (el.hasAttribute("data-compare-col")) {
        looseButtons.push(el);
      } else {
        var btns = Array.prototype.slice.call(el.querySelectorAll("[data-compare-col]"));
        if (btns.length) {
          groups.push({ root: el, buttons: btns });
        }
      }
    });

    if (looseButtons.length) {
      groups.push({
        root: looseButtons[0].parentElement || document,
        buttons: looseButtons
      });
    }

    groups.forEach(function (group) {
      var targetSel = group.root.getAttribute ? group.root.getAttribute("data-compare-target") : null;
      var scope =
        (group.root.closest ? group.root.closest("section") : null) ||
        group.root.parentElement ||
        document;
      var table =
        (targetSel ? document.querySelector(targetSel) : null) ||
        scope.querySelector(".compare-table") ||
        document.querySelector(".compare-table");

      function applyFilter(activeBtn) {
        var col = activeBtn.getAttribute("data-compare-col") || "all";
        group.buttons.forEach(function (btn) {
          var isActive = btn === activeBtn;
          btn.setAttribute("aria-pressed", String(isActive));
          btn.classList.toggle("is-active", isActive);
        });
        if (table) {
          table.setAttribute("data-active-col", col);
          var wrap = table.closest ? table.closest(".data-table-wrap") : null;
          if (wrap) {
            wrap.scrollLeft = 0;
          }
        }
      }

      group.buttons.forEach(function (btn) {
        btn.addEventListener("click", function () {
          applyFilter(btn);
        });
      });

      var initialBtn =
        group.buttons.filter(function (btn) {
          return (
            btn.getAttribute("aria-pressed") === "true" ||
            btn.classList.contains("is-active")
          );
        })[0] || group.buttons[0];

      if (initialBtn) {
        applyFilter(initialBtn);
      }
    });
  }

  initCompareFilters();
})();
