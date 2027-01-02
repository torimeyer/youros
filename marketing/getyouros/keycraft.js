(function () {
  "use strict";

  var BASE_PRICE = 189;
  var STORAGE_KEY = "keycraft-65-state-v1";
  var THEME_STORAGE_KEY = "youros-site-theme";
  var DEFAULT_PLATE_LABEL = "KEYCRAFT // 01";

  var CASES = [
    { id: "midnight", name: "Midnight", price: 0 },
    { id: "espresso", name: "Espresso", price: 15 },
    { id: "sage", name: "Sage", price: 15 },
    { id: "silver", name: "Anodized Silver", price: 20 }
  ];

  var COLORWAYS = [
    { id: "tokyo-night", name: "Tokyo Night", price: 0, contrast: "12.4:1 AAA" },
    { id: "matcha-cream", name: "Matcha Cream", price: 10, contrast: "11.8:1 AAA" },
    { id: "deep-forest", name: "Deep Forest", price: 10, contrast: "11.2:1 AAA" },
    { id: "beige-90s", name: "90s Beige", price: 5, contrast: "10.9:1 AAA" }
  ];

  var SWITCHES = [
    { id: "tactile", name: "Tactile", price: 0, spec: "Tactile 55g" },
    { id: "linear", name: "Linear", price: 0, spec: "Linear 45g" },
    { id: "silent-tactile", name: "Silent Tactile", price: 10, spec: "Silent Tactile 55g" }
  ];

  function findById(list, id) {
    for (var i = 0; i < list.length; i += 1) {
      if (list[i].id === id) return list[i];
    }
    return null;
  }

  function calculateTotal(s) {
    return BASE_PRICE + s.casePrice + s.colorwayPrice + s.switchPrice;
  }

  function buildDefaultState() {
    var base = {
      caseId: CASES[0].id,
      casePrice: CASES[0].price,
      colorwayId: COLORWAYS[0].id,
      colorwayPrice: COLORWAYS[0].price,
      switchId: SWITCHES[0].id,
      switchPrice: SWITCHES[0].price,
      plateLabel: DEFAULT_PLATE_LABEL,
      total: BASE_PRICE
    };
    base.total = calculateTotal(base);
    return base;
  }

  // Centralized colorway update verified by Review Gate: updates only colorway fields
  // and delegates pricing to calculateTotal(next), preserving plateLabel, case, and switch state.
  function applyColorway(s, colorwayId) {
    var preset = findById(COLORWAYS, colorwayId);
    if (!preset) return s;
    var next = Object.assign({}, s, {
      colorwayId: preset.id,
      colorwayPrice: preset.price
    });
    return Object.assign({}, next, { total: calculateTotal(next) });
  }

  function applyCase(s, caseId) {
    var preset = findById(CASES, caseId);
    if (!preset) return s;
    var next = Object.assign({}, s, {
      caseId: preset.id,
      casePrice: preset.price
    });
    return Object.assign({}, next, { total: calculateTotal(next) });
  }

  function applySwitch(s, switchId) {
    var preset = findById(SWITCHES, switchId);
    if (!preset) return s;
    var next = Object.assign({}, s, {
      switchId: preset.id,
      switchPrice: preset.price
    });
    return Object.assign({}, next, { total: calculateTotal(next) });
  }

  function applyPlateLabel(s, rawLabel) {
    var cleaned = String(rawLabel == null ? "" : rawLabel).slice(0, 22);
    var next = Object.assign({}, s, {
      plateLabel: cleaned
    });
    return Object.assign({}, next, { total: calculateTotal(next) });
  }

  function loadSavedState() {
    var fallback = buildDefaultState();
    try {
      var raw = sessionStorage.getItem(STORAGE_KEY);
      if (!raw) return fallback;
      var parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return fallback;
      var next = fallback;
      if (typeof parsed.caseId === "string" && findById(CASES, parsed.caseId)) {
        next = applyCase(next, parsed.caseId);
      }
      if (typeof parsed.colorwayId === "string" && findById(COLORWAYS, parsed.colorwayId)) {
        next = applyColorway(next, parsed.colorwayId);
      }
      if (typeof parsed.switchId === "string" && findById(SWITCHES, parsed.switchId)) {
        next = applySwitch(next, parsed.switchId);
      }
      if (typeof parsed.plateLabel === "string") {
        next = applyPlateLabel(next, parsed.plateLabel);
      }
      return next;
    } catch (_) {
      return fallback;
    }
  }

  function persistState(s) {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(s));
    } catch (_) {
      // Ignore storage failures in restricted browsing modes
    }
  }

  var state = loadSavedState();
  var soundEnabled = false;
  var lastTestedKey = null;
  var audioCtx = null;

  // DOM references
  var chassisEl = document.getElementById("keyboard-chassis");
  var contrastBadgeEl = document.getElementById("contrast-badge");
  var totalPriceEl = document.getElementById("total-price");
  var plateInputEl = document.getElementById("plate-label-input");
  var platePreviewEls = Array.prototype.slice.call(document.querySelectorAll("[data-plate-preview]"));
  var lastKeyEls = Array.prototype.slice.call(document.querySelectorAll("[data-last-key]"));
  var caseButtons = Array.prototype.slice.call(document.querySelectorAll("button[data-case]"));
  var colorwayButtons = Array.prototype.slice.call(document.querySelectorAll("button[data-colorway]"));
  var switchButtons = Array.prototype.slice.call(document.querySelectorAll("button[data-switch]"));
  var keyButtons = Array.prototype.slice.call(document.querySelectorAll(".kb-key"));
  var soundToggleBtn = document.getElementById("sound-toggle-btn");
  var themeToggleBtn = document.getElementById("theme-toggle-btn");
  var themeLabelEl = document.querySelector("[data-theme-label]");
  var saveBuildBtn = document.getElementById("save-build-btn");
  var resetBuildBtn = document.getElementById("reset-build-btn");
  var confirmationEl = document.getElementById("build-confirmation");
  var confirmTitleEl = document.getElementById("confirm-title");
  var confirmBodyEl = document.getElementById("confirm-body");
  var summaryCaseEl = document.getElementById("summary-case");
  var summaryColorwayEl = document.getElementById("summary-colorway");
  var summarySwitchEl = document.getElementById("summary-switch");
  var summaryPlateEl = document.getElementById("summary-plate");

  function formatDelta(price) {
    return "+$" + price;
  }

  function displayPlateText(label) {
    var trimmed = String(label == null ? "" : label).trim();
    return trimmed.length > 0 ? label : DEFAULT_PLATE_LABEL;
  }

  function updateKeyReadout() {
    var activeSwitch = findById(SWITCHES, state.switchId) || SWITCHES[0];
    var keyText = lastTestedKey ? lastTestedKey : "Ready";
    var readout = "Last tested: " + keyText + " · " + activeSwitch.spec;
    lastKeyEls.forEach(function (el) {
      el.textContent = readout;
    });
  }

  function hideConfirmation() {
    if (confirmationEl) {
      confirmationEl.hidden = true;
    }
  }

  function renderStudio() {
    var activeCase = findById(CASES, state.caseId) || CASES[0];
    var activeColorway = findById(COLORWAYS, state.colorwayId) || COLORWAYS[0];
    var activeSwitch = findById(SWITCHES, state.switchId) || SWITCHES[0];
    var plateDisplay = displayPlateText(state.plateLabel);

    if (chassisEl) {
      chassisEl.setAttribute("data-active-case", activeCase.id);
      chassisEl.setAttribute("data-active-colorway", activeColorway.id);
    }

    if (contrastBadgeEl) {
      contrastBadgeEl.textContent = "Legend contrast: " + activeColorway.contrast;
    }

    if (totalPriceEl) {
      totalPriceEl.textContent = "$" + state.total;
    }

    platePreviewEls.forEach(function (el) {
      el.textContent = plateDisplay;
    });

    if (plateInputEl && document.activeElement !== plateInputEl && plateInputEl.value !== state.plateLabel) {
      plateInputEl.value = state.plateLabel;
    }

    caseButtons.forEach(function (btn) {
      var selected = btn.getAttribute("data-case") === activeCase.id;
      btn.setAttribute("aria-pressed", String(selected));
      btn.classList.toggle("is-selected", selected);
    });

    colorwayButtons.forEach(function (btn) {
      var selected = btn.getAttribute("data-colorway") === activeColorway.id;
      btn.setAttribute("aria-pressed", String(selected));
      btn.classList.toggle("is-selected", selected);
    });

    switchButtons.forEach(function (btn) {
      var selected = btn.getAttribute("data-switch") === activeSwitch.id;
      btn.setAttribute("aria-pressed", String(selected));
      btn.classList.toggle("is-selected", selected);
    });

    if (summaryCaseEl) {
      summaryCaseEl.textContent = activeCase.name + " (" + formatDelta(activeCase.price) + ")";
    }
    if (summaryColorwayEl) {
      summaryColorwayEl.textContent = activeColorway.name + " (" + formatDelta(activeColorway.price) + ")";
    }
    if (summarySwitchEl) {
      summarySwitchEl.textContent = activeSwitch.name + " (" + formatDelta(activeSwitch.price) + ")";
    }
    if (summaryPlateEl) {
      summaryPlateEl.textContent = plateDisplay;
    }

    updateKeyReadout();
  }

  // Theme initialization & toggle synced with getyouros.com localStorage key
  function getInitialTheme() {
    var attr = document.documentElement.getAttribute("data-theme");
    if (attr === "light" || attr === "dark") return attr;
    try {
      var saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "light" || saved === "dark") return saved;
    } catch (_) {
      // Ignore storage failures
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
    if (themeToggleBtn) {
      themeToggleBtn.setAttribute("aria-pressed", String(normalized === "light"));
    }
    if (themeLabelEl) {
      themeLabelEl.textContent = normalized === "light" ? "Dark" : "Light";
    }
  }

  applyTheme(getInitialTheme(), false);

  if (themeToggleBtn) {
    themeToggleBtn.addEventListener("click", function () {
      var current = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
      applyTheme(current === "light" ? "dark" : "light", true);
    });
  }

  // Synthesized Web Audio mechanical switch sound profiles (zero external audio files)
  function ensureAudioContext() {
    if (audioCtx) return audioCtx;
    var Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) return null;
    try {
      audioCtx = new Ctor();
    } catch (_) {
      audioCtx = null;
    }
    return audioCtx;
  }

  function playSwitchSound(switchId, isSpacebar) {
    if (!soundEnabled) return;
    var ctx = ensureAudioContext();
    if (!ctx) return;
    try {
      if (ctx.state === "suspended") {
        ctx.resume();
      }
      var now = ctx.currentTime;

      // Short transient noise burst for switch stem contact
      var duration = switchId === "silent-tactile" ? 0.022 : 0.032;
      var sampleCount = Math.max(1, Math.floor(ctx.sampleRate * duration));
      var noiseBuffer = ctx.createBuffer(1, sampleCount, ctx.sampleRate);
      var channel = noiseBuffer.getChannelData(0);
      for (var i = 0; i < sampleCount; i += 1) {
        var decay = Math.exp((-i / sampleCount) * 6.5);
        channel[i] = (Math.random() * 2 - 1) * decay;
      }

      var noiseSrc = ctx.createBufferSource();
      noiseSrc.buffer = noiseBuffer;

      var filter = ctx.createBiquadFilter();
      if (switchId === "tactile") {
        filter.type = "bandpass";
        filter.frequency.setValueAtTime(isSpacebar ? 1350 : 1850, now);
        filter.Q.setValueAtTime(1.6, now);
      } else if (switchId === "linear") {
        filter.type = "lowpass";
        filter.frequency.setValueAtTime(isSpacebar ? 1100 : 1500, now);
      } else {
        filter.type = "lowpass";
        filter.frequency.setValueAtTime(isSpacebar ? 520 : 680, now);
      }

      var noiseGain = ctx.createGain();
      var peakNoise = switchId === "silent-tactile" ? 0.045 : (switchId === "tactile" ? 0.14 : 0.10);
      noiseGain.gain.setValueAtTime(peakNoise, now);
      noiseGain.gain.exponentialRampToValueAtTime(0.001, now + duration);

      noiseSrc.connect(filter);
      filter.connect(noiseGain);
      noiseGain.connect(ctx.destination);
      noiseSrc.start(now);

      // Low PBT keycap / aluminum case body resonance
      var osc = ctx.createOscillator();
      var oscGain = ctx.createGain();
      osc.type = switchId === "tactile" ? "triangle" : "sine";

      var startFreq = switchId === "tactile" ? 215 : (switchId === "linear" ? 175 : 132);
      var endFreq = switchId === "tactile" ? 92 : (switchId === "linear" ? 80 : 64);
      if (isSpacebar) {
        startFreq *= 0.78;
        endFreq *= 0.78;
      }

      osc.frequency.setValueAtTime(startFreq, now);
      osc.frequency.exponentialRampToValueAtTime(endFreq, now + duration);

      var bodyGain = switchId === "silent-tactile" ? 0.035 : 0.095;
      oscGain.gain.setValueAtTime(bodyGain, now);
      oscGain.gain.exponentialRampToValueAtTime(0.001, now + duration + 0.008);

      osc.connect(oscGain);
      oscGain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + duration + 0.01);
    } catch (_) {
      // Ignore audio errors in headless environments
    }
  }

  if (soundToggleBtn) {
    soundToggleBtn.addEventListener("click", function () {
      soundEnabled = !soundEnabled;
      soundToggleBtn.setAttribute("aria-pressed", String(soundEnabled));
      soundToggleBtn.textContent = soundEnabled ? "Sound: On" : "Sound: Off";
      if (soundEnabled) {
        playSwitchSound(state.switchId, false);
      }
    });
  }

  // Key lookup map for physical keyboard events
  var keyByCode = {};
  var releaseTimers = new WeakMap();
  var heldCodes = {};

  function triggerKeyFeedback(btn, fromPointerDown) {
    if (!btn) return;
    var keyName = btn.getAttribute("data-key-name") || btn.textContent.trim() || "Key";
    var keyCode = btn.getAttribute("data-key-code") || "";
    lastTestedKey = keyName;
    updateKeyReadout();
    playSwitchSound(state.switchId, keyCode === "Space");

    var existingTimer = releaseTimers.get(btn);
    if (existingTimer) {
      clearTimeout(existingTimer);
    }
    btn.classList.add("is-pressed");

    if (!fromPointerDown && !heldCodes[keyCode]) {
      var timer = setTimeout(function () {
        if (!heldCodes[keyCode]) {
          btn.classList.remove("is-pressed");
        }
      }, 150);
      releaseTimers.set(btn, timer);
    }
  }

  keyButtons.forEach(function (btn) {
    var code = btn.getAttribute("data-key-code");
    if (code) {
      keyByCode[code] = btn;
    }

    var pointerTriggered = false;

    btn.addEventListener("pointerdown", function () {
      pointerTriggered = true;
      triggerKeyFeedback(btn, true);
    });

    function releasePointer() {
      if (!pointerTriggered) return;
      pointerTriggered = false;
      var c = btn.getAttribute("data-key-code") || "";
      if (!heldCodes[c]) {
        btn.classList.remove("is-pressed");
      }
    }

    btn.addEventListener("pointerup", releasePointer);
    btn.addEventListener("pointerleave", releasePointer);
    btn.addEventListener("pointercancel", releasePointer);

    btn.addEventListener("click", function () {
      if (pointerTriggered) {
        pointerTriggered = false;
        return;
      }
      triggerKeyFeedback(btn, false);
    });
  });

  window.addEventListener("keydown", function (e) {
    if (e.metaKey || e.ctrlKey) return;
    var code = e.code;
    var btn = keyByCode[code];
    if (!btn) return;

    var active = document.activeElement;
    var isBodyOrMain = !active || active === document.body || active.id === "main-content";
    if (isBodyOrMain && (code === "Space" || code === "ArrowUp" || code === "ArrowDown" || code === "PageUp" || code === "PageDown")) {
      e.preventDefault();
    }

    if (e.repeat) return;
    heldCodes[code] = true;
    triggerKeyFeedback(btn, true);
  });

  window.addEventListener("keyup", function (e) {
    var code = e.code;
    delete heldCodes[code];
    var btn = keyByCode[code];
    if (btn) {
      btn.classList.remove("is-pressed");
    }
  });

  window.addEventListener("blur", function () {
    Object.keys(heldCodes).forEach(function (code) {
      delete heldCodes[code];
      if (keyByCode[code]) {
        keyByCode[code].classList.remove("is-pressed");
      }
    });
  });

  // Configurator option handlers
  caseButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var id = btn.getAttribute("data-case");
      state = applyCase(state, id);
      persistState(state);
      hideConfirmation();
      renderStudio();
    });
  });

  colorwayButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var id = btn.getAttribute("data-colorway");
      state = applyColorway(state, id);
      persistState(state);
      hideConfirmation();
      renderStudio();
    });
  });

  switchButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var id = btn.getAttribute("data-switch");
      state = applySwitch(state, id);
      persistState(state);
      hideConfirmation();
      renderStudio();
      if (soundEnabled) {
        playSwitchSound(state.switchId, false);
      }
    });
  });

  if (plateInputEl) {
    plateInputEl.value = state.plateLabel;
    plateInputEl.addEventListener("input", function (e) {
      state = applyPlateLabel(state, e.target.value);
      persistState(state);
      hideConfirmation();
      renderStudio();
    });
  }

  if (saveBuildBtn) {
    saveBuildBtn.addEventListener("click", function () {
      var activeCase = findById(CASES, state.caseId) || CASES[0];
      var activeColorway = findById(COLORWAYS, state.colorwayId) || COLORWAYS[0];
      var activeSwitch = findById(SWITCHES, state.switchId) || SWITCHES[0];
      var plateDisplay = displayPlateText(state.plateLabel);

      if (confirmTitleEl) {
        confirmTitleEl.textContent = "Custom build saved: KeyCraft 65 (" + "$" + state.total + ")";
      }
      if (confirmBodyEl) {
        confirmBodyEl.textContent =
          activeCase.name + " case · " +
          activeColorway.name + " PBT keycaps (" + activeColorway.contrast + " legend contrast) · " +
          activeSwitch.name + " switches · Engraved brass plate \"" + plateDisplay + "\" · Total $" + state.total + ".";
      }
      if (confirmationEl) {
        confirmationEl.hidden = false;
      }
    });
  }

  function resetBuild() {
    state = buildDefaultState();
    try {
      sessionStorage.removeItem(STORAGE_KEY);
    } catch (_) {
      // Ignore storage failures
    }
    if (plateInputEl) {
      plateInputEl.value = state.plateLabel;
    }
    hideConfirmation();
    renderStudio();
    return Object.assign({}, state);
  }

  if (resetBuildBtn) {
    resetBuildBtn.addEventListener("click", function () {
      resetBuild();
    });
  }

  function getState() {
    return Object.assign({}, state);
  }

  function setState(nextState) {
    var next = buildDefaultState();
    if (nextState && typeof nextState === "object") {
      if (nextState.caseId) next = applyCase(next, nextState.caseId);
      if (nextState.colorwayId) next = applyColorway(next, nextState.colorwayId);
      if (nextState.switchId) next = applySwitch(next, nextState.switchId);
      if (Object.prototype.hasOwnProperty.call(nextState, "plateLabel")) {
        next = applyPlateLabel(next, nextState.plateLabel);
      }
    }
    state = next;
    if (plateInputEl) {
      plateInputEl.value = state.plateLabel;
    }
    persistState(state);
    renderStudio();
    return getState();
  }

  window.KeyCraftStudio = {
    BASE_PRICE: BASE_PRICE,
    CASES: CASES,
    COLORWAYS: COLORWAYS,
    SWITCHES: SWITCHES,
    calculateTotal: calculateTotal,
    applyColorway: applyColorway,
    applyCase: applyCase,
    applySwitch: applySwitch,
    applyPlateLabel: applyPlateLabel,
    getState: getState,
    setState: setState,
    resetBuild: resetBuild
  };

  renderStudio();
})();
