(function () {
  "use strict";

  // Light / dark theme toggle
  var THEME_STORAGE_KEY = "youros-site-theme";
  var themeButtons = Array.prototype.slice.call(document.querySelectorAll("[data-theme-toggle]"));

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
      metaTheme.setAttribute("content", normalized === "light" ? "#f8fafc" : "#020617");
    }
    var isLight = normalized === "light";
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

  // Mobile navigation toggle
  var menuBtn = document.querySelector("[data-menu-toggle]");
  var mobileNav = document.querySelector("[data-mobile-nav]");
  if (menuBtn && mobileNav) {
    menuBtn.addEventListener("click", function () {
      var open = mobileNav.classList.toggle("is-open");
      menuBtn.setAttribute("aria-expanded", String(open));
    });
  }

  // Accessible tab groups (app preview and OS install switcher)
  document.querySelectorAll("[data-tabs]").forEach(function (group) {
    var tabs = Array.prototype.slice.call(group.querySelectorAll('[role="tab"]'));
    var panels = Array.prototype.slice.call(group.querySelectorAll('[role="tabpanel"]'));

    function activate(tab) {
      var targetId = tab.getAttribute("aria-controls");
      tabs.forEach(function (t) {
        var selected = t === tab;
        t.setAttribute("aria-selected", String(selected));
        t.setAttribute("tabindex", selected ? "0" : "-1");
      });
      panels.forEach(function (p) {
        p.hidden = p.id !== targetId;
      });
      if (typeof tab.scrollIntoView === "function") {
        try {
          tab.scrollIntoView({ behavior: "smooth", inline: "center", block: "nearest" });
        } catch (_) {
          // Ignore scrollIntoView option errors on older browsers
        }
      }
    }

    tabs.forEach(function (tab, idx) {
      tab.addEventListener("click", function () {
        activate(tab);
      });
      tab.addEventListener("keydown", function (e) {
        var nextIdx = null;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          activate(tabs[nextIdx]);
          tabs[nextIdx].focus();
        }
      });
    });
  });

  // Tap-to-zoom full-screen screenshot viewer (desktop + mobile)
  var zoomTriggers = document.querySelectorAll("[data-zoom-src]");
  if (zoomTriggers.length > 0) {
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

    function closeLightbox() {
      lightbox.hidden = true;
      document.body.style.overflow = "";
      if (lastTrigger && typeof lastTrigger.focus === "function") {
        lastTrigger.focus();
      }
      lastTrigger = null;
    }

    zoomTriggers.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var src = btn.getAttribute("data-zoom-src");
        if (!src) return;
        var innerImg = btn.querySelector("img");
        lightboxImg.src = src;
        lightboxImg.alt = (innerImg && innerImg.alt) || "Enlarged screenshot";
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
      if (e.target === lightbox) closeLightbox();
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !lightbox.hidden) {
        closeLightbox();
      }
    });
  }

  // Homepage quick-start OS switcher (macOS/Linux vs Windows PowerShell)
  document.querySelectorAll("[data-os-switch]").forEach(function (box) {
    var buttons = Array.prototype.slice.call(box.querySelectorAll("[data-os-btn]"));
    var panels = Array.prototype.slice.call(box.querySelectorAll("[data-os-panel]"));
    var copyBtn = box.querySelector("[data-os-copy]");

    buttons.forEach(function (btn) {
      btn.addEventListener("click", function () {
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
      });
    });
  });

  // Copy buttons for terminal commands
  document.querySelectorAll("[data-copy-target]").forEach(function (btn) {
    var defaultLabel = btn.textContent.trim();
    btn.addEventListener("click", function () {
      var selector = btn.getAttribute("data-copy-target");
      var el = selector ? document.querySelector(selector) : null;
      if (!el) return;
      var text = el.textContent.trim();

      function markCopied() {
        btn.textContent = "Copied";
        btn.classList.add("is-copied");
        window.setTimeout(function () {
          btn.textContent = defaultLabel;
          btn.classList.remove("is-copied");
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
    try {
      document.execCommand("copy");
      done();
    } catch (_) {
      // Ignore clipboard failures in restricted environments
    }
    document.body.removeChild(ta);
  }

  // Interactive 5-tab iPhone Companion Demo
  document.querySelectorAll("[data-phone-demo]").forEach(function (demo) {
    var phoneTabs = Array.prototype.slice.call(demo.querySelectorAll("[data-phone-tab]"));
    var phonePanels = Array.prototype.slice.call(demo.querySelectorAll("[data-phone-panel]"));

    function activatePhoneTab(tab) {
      var key = tab.getAttribute("data-phone-tab");
      phoneTabs.forEach(function (t) {
        var selected = t === tab;
        t.setAttribute("aria-selected", String(selected));
        t.setAttribute("tabindex", selected ? "0" : "-1");
      });
      phonePanels.forEach(function (p) {
        p.hidden = p.getAttribute("data-phone-panel") !== key;
      });
    }

    phoneTabs.forEach(function (tab, idx) {
      tab.addEventListener("click", function () {
        activatePhoneTab(tab);
      });
      tab.addEventListener("keydown", function (e) {
        var nextIdx = null;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % phoneTabs.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + phoneTabs.length) % phoneTabs.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = phoneTabs.length - 1;
        if (nextIdx !== null) {
          e.preventDefault();
          activatePhoneTab(phoneTabs[nextIdx]);
          phoneTabs[nextIdx].focus();
        }
      });
    });

    // Simulated iOS push notification toast
    var toastEl = demo.querySelector("[data-phone-toast]");
    var toastTextEl = demo.querySelector("[data-phone-toast-text]");
    var toastCloseBtn = demo.querySelector("[data-phone-toast-close]");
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

    // 1. Chat tab: model pills, quick prompts, approval card, reset
    var activeModel = "Claude";
    var commitApproved = false;
    var modelBadge = demo.querySelector("[data-phone-active-model]");
    var modelButtons = Array.prototype.slice.call(demo.querySelectorAll("[data-phone-model]"));
    var chatLog = demo.querySelector("[data-phone-chat-log]");
    var initialChatHtml = chatLog ? chatLog.innerHTML : "";
    var approvalCard = demo.querySelector("[data-phone-approval]");
    var approvalStatus = demo.querySelector("[data-phone-approval-status]");
    var approvalActions = demo.querySelector("[data-phone-approval-actions]");
    var approveBtn = demo.querySelector("[data-phone-approve]");
    var declineBtn = demo.querySelector("[data-phone-decline]");
    var resetBtn = demo.querySelector("[data-phone-reset]");
    var diffToggle = demo.querySelector("[data-phone-diff-toggle]");
    var diffView = demo.querySelector("[data-phone-diff-view]");
    var reviewBadge = demo.querySelector("[data-phone-review-badge]");
    var reviewCard = demo.querySelector("[data-phone-review-gate]");
    var initialReviewBadge = reviewBadge ? reviewBadge.textContent : "";

    var MODEL_NAMES = { claude: "Claude", codex: "Codex", gemini: "Gemini" };
    var MODEL_NOTES = {
      claude: "Switched to Claude with your Pine & Peak Cabins booking context attached.",
      codex: "Continued in Codex (ChatGPT plan) with your Claude Code conversation attached.",
      gemini: "Switched to Gemini with your Pine & Peak Cabins booking context attached."
    };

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

    modelButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = btn.getAttribute("data-phone-model");
        if (!key || !MODEL_NAMES[key]) return;
        activeModel = MODEL_NAMES[key];
        modelButtons.forEach(function (b) {
          var isCurrent = b === btn;
          b.classList.toggle("is-active", isCurrent);
          b.setAttribute("aria-pressed", String(isCurrent));
        });
        if (modelBadge) modelBadge.textContent = activeModel;
        appendMessage("ai", activeModel, MODEL_NOTES[key]);
      });
    });

    demo.querySelectorAll("[data-phone-prompt]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        var promptKind = chip.getAttribute("data-phone-prompt");
        if (promptKind === "status") {
          var reviewLine = commitApproved
            ? "Codex Review Gate is ready on your computer."
            : "Review Gate is waiting for commit approval.";
          appendMessage("user", null, "Check agent status");
          appendMessage(
            "ai",
            activeModel,
            "2 Pine & Peak Cabins worktrees active: booking-calendar (Claude Code, 6/6 reservation tests pass) and booking-tests (Claude Code, checking overlap edge cases). " + reviewLine
          );
        } else if (promptKind === "codex") {
          appendMessage("user", null, "Have Codex & Gemini review together");
          appendMessage(
            "ai",
            "Codex",
            "Caught an overlapping-date double-booking bug on Cedar Ridge. Tightened the range check to block partial and full overlaps cleanly while keeping same-day turnover open."
          );
          appendMessage(
            "ai",
            "Gemini",
            "Verified Codex's updated range check against the 390px mobile calendar and unavailable-dates alert. Inspect the diff in Agents, then finish review on your computer."
          );
        }
      });
    });

    if (approveBtn && approvalCard && approvalStatus && approvalActions) {
      approveBtn.addEventListener("click", function () {
        commitApproved = true;
        approvalCard.classList.remove("is-declined");
        approvalCard.classList.add("is-approved");
        approvalStatus.textContent = "Approved · Commit recorded";
        approvalActions.hidden = true;
        if (reviewCard && reviewBadge) {
          reviewCard.classList.add("is-confirmed");
          reviewBadge.textContent = "Codex review ready · 6/6 reservation tests pass";
        }
        showToast("An agent finished its work");
      });
    }

    if (declineBtn && approvalCard && approvalStatus && approvalActions) {
      declineBtn.addEventListener("click", function () {
        commitApproved = false;
        approvalCard.classList.remove("is-approved");
        approvalCard.classList.add("is-declined");
        approvalStatus.textContent = "Declined · Waiting for instructions";
        approvalActions.hidden = true;
        if (reviewCard && reviewBadge) {
          reviewCard.classList.remove("is-confirmed", "is-merged");
          reviewBadge.textContent = "Commit declined · Review waiting";
        }
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        activeModel = "Claude";
        commitApproved = false;
        if (modelBadge) modelBadge.textContent = "Claude";
        modelButtons.forEach(function (b) {
          var isClaude = b.getAttribute("data-phone-model") === "claude";
          b.classList.toggle("is-active", isClaude);
          b.setAttribute("aria-pressed", String(isClaude));
        });
        if (chatLog) {
          chatLog.innerHTML = initialChatHtml;
          chatLog.scrollTop = 0;
        }
        if (approvalCard && approvalStatus && approvalActions) {
          approvalCard.classList.remove("is-approved", "is-declined");
          approvalStatus.textContent = "Approval required";
          approvalActions.hidden = false;
        }
        if (reviewCard && reviewBadge) {
          reviewCard.classList.remove("is-confirmed", "is-merged");
          reviewBadge.textContent = initialReviewBadge;
        }
        if (diffView && diffToggle) {
          diffView.hidden = true;
          diffToggle.setAttribute("aria-expanded", "false");
          diffToggle.textContent = "Inspect diff";
        }
        if (toastEl) toastEl.hidden = true;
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

    // 3. Tasks tab: interactive checkboxes + add sample task
    var taskList = demo.querySelector("[data-phone-task-list]");
    var taskCounter = demo.querySelector("[data-phone-task-counter]");
    var addTaskBtn = demo.querySelector("[data-phone-add-task]");
    var sampleTasks = [
      { title: "Test back-to-back checkout and check-in dates", pri: "P1" },
      { title: "Confirm Cedar Ridge mobile calendar layout", pri: "P2" },
      { title: "Run Pine & Peak booking regression suite", pri: "P2" }
    ];
    var sampleIdx = 0;

    function updateTaskCounter() {
      if (!taskList || !taskCounter) return;
      var items = Array.prototype.slice.call(taskList.querySelectorAll("[data-phone-task-item]"));
      var done = items.filter(function (el) {
        return el.getAttribute("aria-checked") === "true";
      }).length;
      var open = items.length - done;
      taskCounter.textContent = open + " open · " + done + " done";
    }

    function bindTaskItem(item) {
      item.addEventListener("click", function () {
        var nextChecked = item.getAttribute("aria-checked") !== "true";
        item.setAttribute("aria-checked", String(nextChecked));
        item.classList.toggle("is-done", nextChecked);
        updateTaskCounter();
      });
    }

    if (taskList) {
      Array.prototype.slice.call(taskList.querySelectorAll("[data-phone-task-item]")).forEach(bindTaskItem);
      updateTaskCounter();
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
        bindTaskItem(btn);
        taskList.appendChild(btn);
        updateTaskCounter();
      });
    }

    // 4. Settings tab: push toggle + pinned bottom tabs
    var pushToggle = demo.querySelector("[data-phone-push-toggle]");
    var pushText = demo.querySelector("[data-phone-push-text]");
    if (pushToggle && pushText) {
      pushToggle.addEventListener("click", function () {
        var nextOn = pushToggle.getAttribute("aria-checked") !== "true";
        pushToggle.setAttribute("aria-checked", String(nextOn));
        pushToggle.classList.toggle("is-on", nextOn);
        pushText.textContent = nextOn
          ? '"An agent needs your approval"'
          : "Push alerts paused on this device";
      });
    }

    var pinButtons = Array.prototype.slice.call(demo.querySelectorAll("[data-phone-pin]"));
    var pinNote = demo.querySelector("[data-phone-pin-note]");
    function updatePinNote() {
      if (!pinNote) return;
      var pinned = pinButtons
        .filter(function (b) {
          return b.getAttribute("aria-pressed") === "true";
        })
        .map(function (b) {
          return b.getAttribute("data-phone-pin");
        });
      pinNote.textContent = pinned.length
        ? "Pinned: " + pinned.join(", ")
        : "Tap any tab above to pin it to your bottom bar";
    }
    pinButtons.forEach(function (pinBtn) {
      pinBtn.addEventListener("click", function () {
        var nextPinned = pinBtn.getAttribute("aria-pressed") !== "true";
        pinBtn.setAttribute("aria-pressed", String(nextPinned));
        pinBtn.classList.toggle("is-pinned", nextPinned);
        updatePinNote();
      });
    });

    // 5. More tab: tile grid preview
    var moreTiles = Array.prototype.slice.call(demo.querySelectorAll("[data-phone-more-tile]"));
    var morePreview = demo.querySelector("[data-phone-more-preview]");
    var MORE_COPY = {
      dashboard: {
        title: "Dashboard",
        body: "Morning summary: Pine & Peak Cabins has 2 active worktrees, 1 commit waiting for approval, and 2 open P1 tasks."
      },
      specs: {
        title: "Specs",
        body: "Read Pine & Peak Cabins booking plans and checklists synced live from your computer."
      },
      recall: {
        title: "Older chats",
        body: "Search older chats, decisions, and commit notes across Claude, Gemini, and Codex."
      },
      usage: {
        title: "Usage",
        body: "yourOS itself is free and uses the AI subscriptions or API keys you configure."
      },
      memory: {
        title: "Memory",
        body: "Inspect saved workspace rules and preferences carried into every chat."
      },
      disconnect: {
        title: "Disconnect this device",
        body: "Clears the local iOS Keychain session token, local message cache, and push registration immediately without touching files on your Mac."
      }
    };

    moreTiles.forEach(function (tile) {
      tile.addEventListener("click", function () {
        var key = tile.getAttribute("data-phone-more-tile");
        var info = key && MORE_COPY[key];
        if (!info || !morePreview) return;
        moreTiles.forEach(function (t) {
          t.classList.toggle("is-selected", t === tile);
        });
        morePreview.innerHTML = "<strong></strong><p></p>";
        morePreview.querySelector("strong").textContent = info.title;
        morePreview.querySelector("p").textContent = info.body;
      });
    });
  });

  // Common questions: one button opens or closes every answer
  Array.prototype.slice.call(document.querySelectorAll("[data-faq]")).forEach(function (faq) {
    var button = faq.querySelector("[data-faq-toggle]");
    var answers = Array.prototype.slice.call(faq.querySelectorAll("details"));
    if (!button || !answers.length) return;

    function allOpen() {
      return answers.every(function (item) { return item.open; });
    }
    function updateLabel() {
      button.textContent = allOpen() ? "Collapse all" : "Expand all";
    }

    button.addEventListener("click", function () {
      var open = !allOpen();
      answers.forEach(function (item) { item.open = open; });
      updateLabel();
    });
    answers.forEach(function (item) { item.addEventListener("toggle", updateLabel); });
    button.hidden = false;
  });
})();
